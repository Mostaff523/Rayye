"""Weather forecast (ARCHITECTURE "Weather forecast"). Open-Meteo is always faked: no test uses the network."""
import asyncio
import threading
import time
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest

from app import main as m
from app import weather as w
from test_v040_alpha6 import bearer, issue
from test_v040_control import DEVICE, PI, client, user  # noqa: F401  (client = fixture)

NOON = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc).timestamp()   # 12:00 in Cairo
PLACE = w.settings({})


class FakeOpenMeteo:
    """Stands in for both Open-Meteo hosts. Every day gets the same values unless `days` overrides them."""

    def __init__(self):
        self.now = NOON
        self.values = {'weather_code': 3, 'temperature_2m_max': 20.0,
                       'precipitation_sum': 0.0, 'precipitation_probability_max': 0}
        self.days = {}             # day index -> values that differ
        self.usual = 19.0          # a number, or a function of the date
        self.forecast_down = self.archive_down = False
        self.hang = None           # 'forecast' / 'archive': never answer
        self.requests = []

    def count(self, host):
        return sum(r.url.host == host for r in self.requests)

    @property
    def forecasts(self):
        return self.count('api.open-meteo.com')

    @property
    def archives(self):
        return self.count('archive-api.open-meteo.com')

    async def __call__(self, request):
        self.requests.append(request)
        q = request.url.params
        if request.url.host == 'api.open-meteo.com':
            if self.hang == 'forecast':
                await asyncio.sleep(3600)
            if self.forecast_down:
                raise httpx.ConnectError('down')
            today = datetime.fromtimestamp(self.now, m.TZ).date()
            n = int(q['forecast_days'])
            daily = {'time': [(today + timedelta(days=i)).isoformat() for i in range(n)]}
            for name in q['daily'].split(','):
                daily[name] = [self.days.get(i, {}).get(name, self.values[name]) for i in range(n)]
            return httpx.Response(200, json={'daily': daily})
        assert request.url.host == 'archive-api.open-meteo.com'
        if self.hang == 'archive':
            await asyncio.sleep(3600)
        if self.archive_down:
            return httpx.Response(429, json={'error': True, 'reason': 'limit'})
        start, end = date.fromisoformat(q['start_date']), date.fromisoformat(q['end_date'])
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        usual = self.usual if callable(self.usual) else lambda d: self.usual
        return httpx.Response(200, json={'daily': {'time': [d.isoformat() for d in days],
                                                   'temperature_2m_max': [usual(d) for d in days]}})


@pytest.fixture
def meteo(monkeypatch):
    fake = FakeOpenMeteo()
    service = w.WeatherService(PLACE, transport=httpx.MockTransport(fake), clock=lambda: fake.now)
    monkeypatch.setattr(w, 'SERVICE', service)
    return fake


def get(c):
    r = c.get('/weather', headers=user())
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------------------ body and flags

def test_body_matches_the_contract(client, meteo):
    meteo.days[0] = {'weather_code': 61, 'temperature_2m_max': 21.4,
                     'precipitation_probability_max': 70, 'precipitation_sum': 3.2}
    body = get(client)
    assert list(body) == ['location', 'fetched_at', 'stale', 'days']
    assert (body['location'], body['stale']) == ('Port Said', False)
    assert body['fetched_at'] == '2026-12-25T10:00:00+00:00'
    assert [d['date'] for d in body['days']] == ['2026-12-25', '2026-12-26', '2026-12-27']
    assert body['days'][0] == {'date': '2026-12-25', 'weather_code': 61, 'temp_max_c': 21.4, 'usual_max_c': 19.0,
                               'rain_probability_pct': 70, 'rain_mm': 3.2, 'rain_expected': True, 'hot': False}


def test_request_parameters(client, meteo):
    get(client)
    q = meteo.requests[[r.url.host for r in meteo.requests].index('api.open-meteo.com')].url.params
    assert (q['latitude'], q['longitude'], q['timezone']) == ('31.265', '32.302', 'Africa/Cairo')
    archive = [r.url.params for r in meteo.requests if r.url.host.startswith('archive')]
    assert len(archive) == 10
    assert (archive[0]['start_date'], archive[0]['end_date']) == ('2025-12-18', '2026-01-03')
    assert (archive[9]['start_date'], archive[9]['end_date']) == ('2016-12-18', '2017-01-03')


@pytest.mark.parametrize('probability,mm,expected', [
    (50, 0.0, True), (0, 1.0, True), (49, 0.9, False), (0, 0.0, False),
    (None, 1.0, True), (50, None, True), (None, 0.0, False), (None, None, False),
])
def test_rain_expected(client, meteo, probability, mm, expected):
    meteo.values.update(precipitation_probability_max=probability, precipitation_sum=mm)
    day = get(client)['days'][0]
    assert day['rain_expected'] is expected
    assert (day['rain_probability_pct'], day['rain_mm']) == (probability, mm)


@pytest.mark.parametrize('temp,usual,hot', [
    (22.0, 19.0, True), (21.9, 19.0, False), (21.4, 18.4, True), (19.3, 16.3, True), (10.0, 19.0, False),
])
def test_hot(client, meteo, temp, usual, hot):
    meteo.values['temperature_2m_max'], meteo.usual = temp, usual
    day = get(client)['days'][0]
    assert day['hot'] is hot and day['usual_max_c'] == pytest.approx(usual)


def test_missing_values_are_null(client, meteo):
    meteo.days[1] = dict.fromkeys(meteo.values)
    days = get(client)['days']
    assert days[1] == {'date': '2026-12-26', 'weather_code': None, 'temp_max_c': None, 'usual_max_c': 19.0,
                       'rain_probability_pct': None, 'rain_mm': None, 'rain_expected': False, 'hot': False}
    assert days[0]['temp_max_c'] == 20.0


def test_usual_value_is_the_window_mean(client, meteo):
    # Only the 15 days around 25 December are warm (30); a wrong window would mix in the 0s.
    def temps(d):
        centre = date(d.year if d.month == 12 else d.year - 1, 12, 25)
        return 30.0 if abs((d - centre).days) <= 7 else 0.0
    meteo.usual = temps
    days = get(client)['days']
    assert [d['usual_max_c'] for d in days] == [30.0, 28.0, 26.0]


def test_usual_value_needs_enough_archive_days(client, meteo):
    meteo.usual = lambda d: None if d.day == 20 else 19.0      # one of 15 days missing: still fine
    assert get(client)['days'][0]['usual_max_c'] == 19.0
    w.SERVICE._usual.clear()
    meteo.usual = lambda d: None if d.year < 2020 else 19.0    # years missing: unknown, not guessed
    assert get(client)['days'][0]['usual_max_c'] is None


def test_29_february():
    assert w.years_before(date(2028, 2, 29), 1) == date(2027, 2, 28)
    assert w.years_before(date(2028, 2, 29), 4) == date(2024, 2, 29)


# ----------------------------------------------------------------------------- cache and failures

def test_forecast_cached_one_hour_and_usual_values_for_days(client, meteo):
    get(client)
    meteo.now += 3599
    assert get(client)['stale'] is False
    assert (meteo.forecasts, meteo.archives) == (1, 10)
    meteo.now += 1
    assert get(client)['fetched_at'] == '2026-12-25T11:00:00+00:00'
    assert (meteo.forecasts, meteo.archives) == (2, 10)
    meteo.now += 86400                                          # next day: only the new date is looked up
    assert get(client)['days'][2]['usual_max_c'] == 19.0
    assert meteo.archives == 20
    last = [r.url.params for r in meteo.requests if r.url.host.startswith('archive')][-1]
    assert (last['start_date'], last['end_date']) == ('2016-12-21', '2017-01-04')


def test_cached_copy_moves_on_at_midnight(client, meteo):
    meteo.now = datetime(2026, 12, 25, 21, 50, tzinfo=timezone.utc).timestamp()   # 23:50 in Cairo
    assert get(client)['days'][0]['date'] == '2026-12-25'
    meteo.now += 1200
    body = get(client)
    assert meteo.forecasts == 1 and body['stale'] is False
    assert [d['date'] for d in body['days']] == ['2026-12-26', '2026-12-27', '2026-12-28']
    assert all(d['temp_max_c'] == 20.0 for d in body['days'])


def test_forecast_down_without_a_copy_is_503(client, meteo):
    meteo.forecast_down = True
    assert client.get('/weather', headers=user()).status_code == 503
    assert client.get('/weather', headers=user()).status_code == 503
    assert meteo.forecasts == 1                                 # not asked again on every request
    meteo.forecast_down = False
    meteo.now += w.FORECAST_RETRY_S
    assert get(client)['stale'] is False


def test_forecast_down_serves_the_last_copy_as_stale(client, meteo):
    first = get(client)
    meteo.forecast_down = True
    meteo.now += 3600
    body = get(client)
    assert body == dict(first, stale=True)
    assert get(client)['stale'] is True and meteo.forecasts == 2
    meteo.forecast_down = False
    meteo.now += w.FORECAST_RETRY_S
    assert get(client)['stale'] is False


def test_stale_copy_that_has_run_out(client, meteo):
    get(client)
    meteo.forecast_down = True
    meteo.now += 6 * 86400                                      # only its last day is still ahead
    body = get(client)
    assert body['stale'] is True and len(body['days']) == 3
    assert [d['temp_max_c'] for d in body['days']] == [20.0, None, None]
    meteo.now += 86400
    assert client.get('/weather', headers=user()).status_code == 503


def test_empty_reply_does_not_replace_a_good_copy(client, meteo):
    get(client)
    meteo.values = dict.fromkeys(meteo.values)
    meteo.now += 3600
    body = get(client)
    assert body['stale'] is True and body['days'][0]['temp_max_c'] == 20.0


@pytest.mark.parametrize('body', [[], {}, {'daily': None}, {'daily': {'time': None}}, {'daily': {'time': ['x']}},
                                  {'daily': {'time': [5]}}])
def test_malformed_reply_is_503_not_500(client, monkeypatch, body):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    monkeypatch.setattr(w, 'SERVICE', w.WeatherService(PLACE, transport=transport))
    assert client.get('/weather', headers=user()).status_code == 503


def test_archive_down_never_blocks_the_forecast(client, meteo):
    meteo.archive_down = True
    meteo.values['temperature_2m_max'] = 45.0
    body = get(client)
    assert body['stale'] is False
    assert [(d['temp_max_c'], d['usual_max_c'], d['hot']) for d in body['days']] == [(45.0, None, False)] * 3
    get(client)
    assert meteo.archives == 1
    meteo.archive_down = False
    meteo.now += w.ARCHIVE_RETRY_S
    assert get(client)['days'][0]['hot'] is True


def test_slow_archive_does_not_hold_the_reply(client, meteo, monkeypatch):
    monkeypatch.setattr(w, 'ARCHIVE_WAIT_S', 0.1)
    meteo.hang = 'archive'
    start = time.monotonic()
    assert get(client)['days'][0]['usual_max_c'] is None
    assert time.monotonic() - start < 2


def test_slow_forecast_hits_its_limit_and_other_routes_answer(client, meteo, monkeypatch):
    monkeypatch.setattr(w, 'FORECAST_LIMIT_S', 1.5)
    meteo.hang = 'forecast'
    codes = []
    waiting = [threading.Thread(target=lambda: codes.append(client.get('/weather', headers=DEVICE).status_code))
               for _ in range(5)]
    for t in waiting:
        t.start()
    while not meteo.forecasts:
        time.sleep(0.01)
    assert client.get('/health').status_code == 200
    assert client.get('/zones', headers=DEVICE).status_code == 200
    assert codes == []                                          # weather was still waiting meanwhile
    for t in waiting:
        t.join(10)
    assert codes == [503] * 5 and meteo.forecasts == 1          # one shared fetch


# ------------------------------------------------------------------------------- auth and settings

def test_app_route_auth(client, meteo):
    token = issue()
    for headers, code in [({}, 401), (user(uid='stranger'), 403), (bearer(token), 401), (user(), 200)]:
        assert client.get('/weather', headers=headers).status_code == code


def test_device_route_auth_and_same_body(client, meteo):
    assert client.post('/devices', headers=DEVICE,
                       json={'id': 'pi-2', 'kind': 'raspberry-pi', 'transport': 'wifi'}).status_code == 201
    own = bearer(issue())
    for path, headers, code in [(PI, {}, 401), (PI, user(), 401), ('pi-2', own, 403), ('nope', DEVICE, 404),
                                ('esp32-1', DEVICE, 404)]:
        assert client.get(f'/devices/{path}/weather', headers=headers).status_code == code
    assert meteo.requests == []                                 # refused before any outside call
    r = client.get(f'/devices/{PI}/weather', headers=own)
    assert r.status_code == 200 and r.json() == get(client)


def test_location_settings():
    assert w.settings({'RAYYE_WEATHER_NAME': ' '}) == {
        'name': 'Port Said', 'latitude': 31.265, 'longitude': 32.302, 'timezone': 'Africa/Cairo'}
    other = {'RAYYE_WEATHER_LATITUDE': '30.04', 'RAYYE_WEATHER_LONGITUDE': '31.24'}
    assert w.settings(other)['name'] == '30.04, 31.24'          # never labelled Port Said
    assert w.settings({**other, 'RAYYE_WEATHER_NAME': 'Cairo'})['name'] == 'Cairo'


@pytest.mark.parametrize('env', [{'LATITUDE': '30'}, {'LATITUDE': 'x', 'LONGITUDE': '1'},
                                 {'LATITUDE': '91', 'LONGITUDE': '1'}, {'LATITUDE': 'nan', 'LONGITUDE': '1'},
                                 {'TIMEZONE': 'Mars/Base'}])
def test_bad_settings_only_disable_weather(client, monkeypatch, env):
    for key, value in env.items():
        monkeypatch.setenv('RAYYE_WEATHER_' + key, value)
    monkeypatch.setattr(w, 'SERVICE', w.build_service())
    assert w.SERVICE is None
    assert client.get('/weather', headers=user()).status_code == 503
    assert client.get('/health').status_code == 200
