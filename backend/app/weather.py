"""Weather forecast for the bed's location (contract: docs/ARCHITECTURE.md, "Weather forecast").

Information only: nothing here changes a threshold, queues a command or alters watering.
Source: Open-Meteo (no API key, non-commercial use, data CC BY 4.0).

- Forecast: fetched at most once an hour. If a refresh fails, the last good copy is served as stale.
- Usual maximum: mean daily maximum within 7 days either side of the date over the previous 10 years.
  It cannot change once worked out, so it is kept until its date has passed.
- Outside calls run as asyncio tasks shared by all requests, each with a hard time limit, so a slow
  Open-Meteo never holds up other routes. Both caches are in memory: a restart fetches again.
"""
import asyncio
import logging
import math
import os
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, HTTPException

from app import main as core
from app.control import require_pi

router = APIRouter()
log = logging.getLogger('uvicorn.error')   # shows up in `docker logs`

FORECAST_URL = 'https://api.open-meteo.com/v1/forecast'
ARCHIVE_URL = 'https://archive-api.open-meteo.com/v1/archive'
DEFAULTS = {'name': 'Port Said', 'latitude': '31.265', 'longitude': '32.302', 'timezone': 'Africa/Cairo'}

DAYS = 3
FETCH_DAYS = 7                 # more than we show, so a copy kept past midnight still covers 3 days
FORECAST_TTL_S = 3600
FORECAST_RETRY_S = 60          # after a failure, do not ask again on every request
ARCHIVE_RETRY_S = 600
CALL_TIMEOUT_S = 5             # connect / read / write, per call
FORECAST_LIMIT_S = 6           # whole forecast fetch
ARCHIVE_LIMIT_S = 40           # whole archive fetch (10 small calls), in the background
ARCHIVE_WAIT_S = 3             # longest a request waits for it; usual_max_c is null until it is in

YEARS = 10
WINDOW_DAYS = 7
MIN_ARCHIVE_SHARE = 0.9        # fewer daily values than this = usual value unknown (null)
RAIN_PROBABILITY_PCT = 50
RAIN_MM = 1
HOT_ABOVE_USUAL_C = 3


class Unavailable(Exception):
    """No forecast can be served (HTTP 503)."""


def number(value):
    """A finite JSON number, else None (null, text, true/false)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def daily_rows(body, names):
    """Open-Meteo's daily block as {date: {name: number or None}}. Raises ValueError if there is none."""
    daily = body.get('daily') if isinstance(body, dict) else None
    times = daily.get('time') if isinstance(daily, dict) else None
    if not isinstance(times, list):
        raise ValueError('no daily data in the reply')
    rows = {}
    for i, day in enumerate(times):
        row = {}
        for name in names:
            values = daily.get(name)
            row[name] = number(values[i]) if isinstance(values, list) and i < len(values) else None
        rows[date.fromisoformat(day)] = row
    return rows


def years_before(day, years):
    try:
        return day.replace(year=day.year - years)
    except ValueError:             # 29 February in a year that has none
        return day.replace(year=day.year - years, day=28)


def usual_max(day, history):
    """Mean daily maximum around `day` in the previous 10 years, or None without enough data."""
    wanted = [years_before(day, y) + timedelta(days=d)
              for y in range(1, YEARS + 1) for d in range(-WINDOW_DAYS, WINDOW_DAYS + 1)]
    values = [history[d] for d in wanted if history.get(d) is not None]
    if len(values) < MIN_ARCHIVE_SHARE * len(wanted):
        return None
    return round(sum(values) / len(values), 1)


def day_body(day, row, usual):
    """One day of the reply. An unknown value is null and never makes a flag true."""
    temp = row.get('temperature_2m_max')
    probability = row.get('precipitation_probability_max')
    rain = row.get('precipitation_sum')
    return {
        'date': day.isoformat(),
        'weather_code': row.get('weather_code'),
        'temp_max_c': temp,
        'usual_max_c': usual,
        'rain_probability_pct': probability,
        'rain_mm': rain,
        'rain_expected': (probability is not None and probability >= RAIN_PROBABILITY_PCT)
                         or (rain is not None and rain >= RAIN_MM),
        # Rounded: 21.4 - 18.4 must count as 3.0 despite binary fractions.
        'hot': temp is not None and usual is not None and round(temp - usual, 1) >= HOT_ABOVE_USUAL_C,
    }


def settings(env=os.environ):
    """Location settings. Empty or absent = the contract's default. Raises ValueError if unusable."""
    def get(key):
        return env.get('RAYYE_WEATHER_' + key.upper(), '').strip()
    if bool(get('latitude')) != bool(get('longitude')):
        raise ValueError('set both RAYYE_WEATHER_LATITUDE and RAYYE_WEATHER_LONGITUDE, or neither')
    latitude = float(get('latitude') or DEFAULTS['latitude'])
    longitude = float(get('longitude') or DEFAULTS['longitude'])
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError('RAYYE_WEATHER_LATITUDE / RAYYE_WEATHER_LONGITUDE out of range')
    zone = get('timezone') or DEFAULTS['timezone']
    try:
        ZoneInfo(zone)
    except Exception as error:
        raise ValueError(f'unknown RAYYE_WEATHER_TIMEZONE {zone!r}') from error
    # Another place without a name must not be shown as Port Said.
    name = get('name') or (f'{latitude:g}, {longitude:g}' if get('latitude') else DEFAULTS['name'])
    return {'name': name, 'latitude': latitude, 'longitude': longitude, 'timezone': zone}


class WeatherService:
    """Lives on the event loop only, so it needs no locks."""

    def __init__(self, place, transport=None, clock=time.time):
        self.place = place
        self._transport = transport    # tests pass httpx.MockTransport
        self._clock = clock
        self._forecast = None          # {date: row} of the last good fetch
        self._fetched_at = 0.0
        self._usual = {}               # date -> usual maximum
        self._retry_at = {'forecast': 0.0, 'archive': 0.0}
        self._tasks = {}               # 'forecast' / 'archive' -> running task

    async def get(self):
        now = self._clock()
        today = datetime.fromtimestamp(now, ZoneInfo(self.place['timezone'])).date()
        days = [today + timedelta(days=i) for i in range(DAYS)]
        self._usual = {d: v for d, v in self._usual.items() if d >= today}

        archive = None
        missing = [d for d in days if d not in self._usual]
        if missing:
            archive = self._start('archive', lambda: self._fetch_usual(missing), ARCHIVE_LIMIT_S, ARCHIVE_RETRY_S)
        waited_from = time.monotonic()
        if not self._fresh(now):
            refresh = self._start('forecast', self._fetch_forecast, FORECAST_LIMIT_S, FORECAST_RETRY_S)
            if refresh:
                await asyncio.wait({refresh})        # ends within FORECAST_LIMIT_S
        if not self._forecast or not any(d in self._forecast for d in days):
            raise Unavailable('No weather forecast available right now')
        if archive:
            await asyncio.wait({archive}, timeout=max(0, ARCHIVE_WAIT_S - (time.monotonic() - waited_from)))
        return {
            'location': self.place['name'],
            'fetched_at': datetime.fromtimestamp(self._fetched_at, timezone.utc).isoformat(timespec='seconds'),
            'stale': not self._fresh(now),
            'days': [day_body(d, self._forecast.get(d, {}), self._usual.get(d)) for d in days],
        }

    async def close(self):
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    def _fresh(self, now):
        return self._forecast is not None and now - self._fetched_at < FORECAST_TTL_S

    def _start(self, name, fetch, limit_s, retry_s):
        """The running task for this fetch, a new one, or None while waiting after a failure."""
        if name in self._tasks:
            return self._tasks[name]
        if self._clock() < self._retry_at[name]:
            return None

        async def run():
            try:
                async with asyncio.timeout(limit_s):
                    await fetch()
            except Exception as error:   # network, HTTP status, JSON, unexpected shape, time limit
                self._retry_at[name] = self._clock() + retry_s
                log.warning('Open-Meteo %s fetch failed: %s: %s', name, type(error).__name__, error)
            finally:
                self._tasks.pop(name, None)

        self._tasks[name] = asyncio.create_task(run())
        return self._tasks[name]

    def _client(self):
        return httpx.AsyncClient(timeout=CALL_TIMEOUT_S, transport=self._transport)

    async def _daily(self, client, url, names, **params):
        reply = await client.get(url, params={
            'latitude': self.place['latitude'], 'longitude': self.place['longitude'],
            'timezone': self.place['timezone'], 'daily': ','.join(names), **params})
        reply.raise_for_status()
        return daily_rows(reply.json(), names)

    async def _fetch_forecast(self):
        names = ('weather_code', 'temperature_2m_max', 'precipitation_sum', 'precipitation_probability_max')
        async with self._client() as client:
            rows = await self._daily(client, FORECAST_URL, names, forecast_days=FETCH_DAYS)
        # An empty reply must not replace a good copy.
        if not any(value is not None for row in rows.values() for value in row.values()):
            raise ValueError('no values in the forecast')
        self._forecast, self._fetched_at = rows, self._clock()

    async def _fetch_usual(self, days):
        """One short range per year, one after the other: about 11 of the 10,000 free calls a day,
        where the whole 10 years in one request would count as hundreds."""
        name = 'temperature_2m_max'
        margin = timedelta(days=WINDOW_DAYS)
        history = {}
        async with self._client() as client:
            for years in range(1, YEARS + 1):
                rows = await self._daily(client, ARCHIVE_URL, (name,),
                                         start_date=(years_before(days[0], years) - margin).isoformat(),
                                         end_date=(years_before(days[-1], years) + margin).isoformat())
                history.update({d: row[name] for d, row in rows.items()})
        usual = {d: usual_max(d, history) for d in days}
        self._usual.update({d: v for d, v in usual.items() if v is not None})
        if None in usual.values():
            raise ValueError('too few archive values for the usual maximum')


def build_service():
    """A bad location setting must not stop the API (the Pi needs it): only the weather routes answer 503."""
    try:
        return WeatherService(settings())
    except ValueError as error:
        log.error('Weather disabled: %s', error)
        return None


SERVICE = build_service()


async def current():
    if SERVICE is None:
        raise HTTPException(503, 'Weather location settings are invalid (RAYYE_WEATHER_*)')
    try:
        return await SERVICE.get()
    except Unavailable as error:
        raise HTTPException(503, str(error))


async def close():
    if SERVICE is not None:
        await SERVICE.close()


def registered_pi(device_id: str, who: str = Depends(core.device_auth)):
    with core.conn() as db:
        require_pi(db, device_id)
    return who


@router.get('/weather', dependencies=[Depends(core.app_auth)], tags=['weather'])
async def app_weather():
    """3-day forecast, today first. Information only: it does not change watering."""
    return await current()


@router.get('/devices/{device_id}/weather', dependencies=[Depends(registered_pi)], tags=['pi'])
async def device_weather(device_id: str):
    """The same body as GET /weather, for the Pi."""
    return await current()
