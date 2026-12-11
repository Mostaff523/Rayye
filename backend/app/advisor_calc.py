"""Advisory calculations: pure functions, no database, no clock (except where `now` is passed), deterministic.

1. recommend_band(stage, soil): recommended moisture band in VOLUMETRIC terms (m3/m3) from a validated plant stage
   and a validated soil, with every intermediate value so it can be explained:
       AW   = FC - WP                       (available water)
       low  = FC - p * AW                   (p = allowed depletion fraction)
       high = FC - margin * AW              (stay a little below field capacity: no drainage / waterlogging)
2. to_sensor_pct(vwc, calibration): converts volumetric -> the sensor's percent scale with a PLUGGABLE converter.
   No calibration -> None and a "not convertible until calibrated" flag. A calibration is never guessed.
3. compare(mean, low, high, forecast): status in_range | drying | below_low | above_high | no_current_reading.
4. forecast_dry(points, cuts, target, now): time-to-dry from a straight-line fit of the current drying cycle.
5. fertigation_due(guidance, last_run_at, now): schedule-based only (no fertigation sensor exists).

Engineering constants below are statistics / display choices, NOT agronomic data.
"""

# High end of the band: FC minus this fraction of AW. A placeholder engineering default (not crop data): the
# expert can confirm or change it; every response lists it under "assumptions".
HIGH_MARGIN_FRACTION_OF_AW = 0.10
MIN_SENSOR_GAP_PCT = 5          # same as the thresholds route: low/high closer than this would start/stop on noise

# Forecast (statistics choices, documented in ARCHITECTURE.md)
MIN_POINTS = 6                  # zone-mean points (1-minute buckets) in the current drying cycle
MIN_SPAN_S = 30 * 60            # and they must cover at least 30 min
MIN_DRYING_SLOPE_PER_H = 0.05   # % per hour; flatter = "not drying"
RISE_CUT_PCT = 3.0              # an unrecorded step up of >= 3 points that holds (next 3 buckets all above the
RISE_WINDOW = 3                 # previous 3) is treated as a watering
DRYING_HORIZON_H = 24.0         # in range but forecast to reach low within this -> status "drying"
MAX_FORECAST_H = 7 * 24         # do not extrapolate a straight line further than this


# --------------------------------------------------------------------------------- 1. the band

def recommend_band(stage, soil, high_margin=HIGH_MARGIN_FRACTION_OF_AW):
    """stage: needs allowed_depletion; soil: field_capacity_vwc, wilting_point_vwc. -> dict with steps, or a dict
    with `missing` when an input needed for the formula is absent (nothing is filled in)."""
    missing = [k for k, src in (('allowed_depletion', stage), ('field_capacity_vwc', soil), ('wilting_point_vwc', soil))
               if src is None or src.get(k) is None]
    if missing:
        return {'computed': False, 'missing': missing}
    fc, wp, p = soil['field_capacity_vwc'], soil['wilting_point_vwc'], stage['allowed_depletion']
    aw = fc - wp
    depletion = p * aw
    low = fc - depletion
    margin = high_margin * aw
    high = fc - margin
    out = {
        'computed': True, 'unit': 'm3/m3',
        'low': round(low, 4), 'high': round(high, 4),
        'steps': {
            'field_capacity_vwc': fc, 'wilting_point_vwc': wp,
            'available_water_vwc': round(aw, 6), 'available_water_formula': 'FC - WP',
            'allowed_depletion': p, 'depletion_vwc': round(depletion, 6), 'low_formula': 'FC - p * AW',
            'high_margin_fraction_of_aw': high_margin, 'high_margin_vwc': round(margin, 6), 'high_formula': 'FC - margin * AW',
        },
        'checks': [],
    }
    if not low < high:
        out['checks'].append('allowed_depletion <= high margin: low is not below high; check the stage and soil values')
    pref_lo, pref_hi = stage.get('moisture_low_vwc'), stage.get('moisture_high_vwc')
    if pref_lo is not None and pref_hi is not None:
        overlap = min(high, pref_hi) - max(low, pref_lo)
        out['preferred_range_vwc'] = {'low': pref_lo, 'high': pref_hi, 'overlaps_computed_band': overlap > 0}
        if overlap <= 0:
            out['checks'].append('computed band and the stage\'s preferred moisture range do not overlap: ask the expert')
    return out


# ------------------------------------------------------------------------------ 2. conversion

def _linear(vwc, cal):
    slope = (cal['pct_b'] - cal['pct_a']) / (cal['vwc_b'] - cal['vwc_a'])
    return cal['pct_a'] + slope * (vwc - cal['vwc_a'])


# model name -> f(vwc, calibration row) -> sensor %. Add a model here and in kb.CALIBRATION_MODELS.
CONVERTERS = {'linear': _linear}


def to_sensor_pct(band, calibration):
    """band: output of recommend_band. -> {'convertible': bool, 'low', 'high', 'note', ...}. No calibration = no number."""
    if not band.get('computed'):
        return {'convertible': False, 'low': None, 'high': None, 'note': 'no computed band'}
    if calibration is None:
        return {'convertible': False, 'low': None, 'high': None,
                'note': 'not convertible until calibrated: no validated sensor calibration for this soil; '
                        'the recommendation is in volumetric terms (m3/m3) only'}
    convert = CONVERTERS.get(calibration.get('model'))
    if convert is None:
        return {'convertible': False, 'low': None, 'high': None,
                'note': f"no converter for calibration model {calibration.get('model')!r}"}
    lo, hi = convert(band['low'], calibration), convert(band['high'], calibration)
    lo, hi = min(lo, hi), max(lo, hi)
    out = {'convertible': True, 'low': round(lo, 1), 'high': round(hi, 1), 'model': calibration['model'],
           'note': 'converted with the validated sensor calibration', 'checks': []}
    if not (0 <= lo <= 100 and 0 <= hi <= 100):
        out['checks'].append('converted values outside 0-100 %: the calibration does not cover this range')
    if hi - lo < MIN_SENSOR_GAP_PCT:
        out['checks'].append(f'band narrower than {MIN_SENSOR_GAP_PCT} sensor points: the Pi would not accept it as thresholds')
    return out


# ------------------------------------------------------------------------------ 3. comparison

def compare(mean, low, high, forecast=None):
    """Status of a zone mean against one band (same scale). `drying` = in range but the forecast reaches `low`
    within DRYING_HORIZON_H."""
    if low is None or high is None:
        return {'status': 'no_band', 'low': low, 'high': high, 'current': mean}
    if mean is None:
        return {'status': 'no_current_reading', 'low': low, 'high': high, 'current': None}
    base = {'low': low, 'high': high, 'current': round(mean, 2)}
    if mean < low:
        return {**base, 'status': 'below_low', 'margin_to_low': round(mean - low, 2)}
    if mean > high:
        return {**base, 'status': 'above_high', 'margin_to_high': round(mean - high, 2)}
    eta = (forecast or {}).get('hours_to_target')
    if (forecast or {}).get('status') == 'ok' and eta is not None and eta <= DRYING_HORIZON_H:
        return {**base, 'status': 'drying', 'hours_to_low': eta}
    return {**base, 'status': 'in_range'}


# ------------------------------------------------------------------------------- 4. forecast

def bucket_means(rows, bucket_s=60):
    """rows: (t, value) per sensor reading -> sorted [(bucket mid time, mean of all sensors in it)]."""
    buckets = {}
    for t, v in rows:
        if v is None or t is None:
            continue
        buckets.setdefault(int(t // bucket_s), []).append(float(v))
    return [((k + 0.5) * bucket_s, sum(vs) / len(vs)) for k, vs in sorted(buckets.items())]


def current_cycle(points, cuts):
    """Points after the last watering. cuts = times a watering ended (valve off / session end). Also cuts at an
    unrecorded step up >= RISE_CUT_PCT that holds for RISE_WINDOW buckets. -> (points of the current cycle, number of earlier cycles seen, cut time)."""
    cut_at = max((c for c in cuts if c is not None), default=None)
    cycles = sum(1 for c in cuts if c is not None)
    pts = [p for p in points if cut_at is None or p[0] > cut_at]
    for i in range(len(pts) - 1, 0, -1):
        before = [v for _, v in pts[max(0, i - RISE_WINDOW):i]]
        after = [v for _, v in pts[i:i + RISE_WINDOW]]
        if min(after) - max(before) >= RISE_CUT_PCT:     # a step up that holds, not one noisy point
            cut_at, pts, cycles = pts[i][0], pts[i:], cycles + 1
            break
    return pts, cycles, cut_at


def linear_fit(points):
    """Ordinary least squares v = a + b t. -> (a, b, r2). Time in hours from the first point for conditioning."""
    t0 = points[0][0]
    xs = [(t - t0) / 3600 for t, _ in points]
    ys = [v for _, v in points]
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return my, 0.0, 0.0, t0
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    b = sxy / sxx
    a = my - b * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (a + b * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 if ss_tot == 0 else max(0.0, 1 - ss_res / ss_tot)
    return a, b, r2, t0


def confidence(r2, n):
    if r2 >= 0.9 and n >= 2 * MIN_POINTS:
        return 'high'
    if r2 >= 0.7:
        return 'medium'
    if r2 >= 0.4:
        return 'low'
    return 'none'


def forecast_dry(points, cuts, target, now):
    """points: [(t, zone mean %)] sorted; cuts: watering end times; target: the low threshold (same scale).
    -> dict with status ok | not_enough_data | not_drying | poor_fit | no_target, the fit and the inputs used."""
    pts, cycles, cut_at = current_cycle(points, cuts)
    base = {'method': 'least-squares straight line over the current drying cycle (zone mean, 1-min buckets)',
            'points_used': len(pts), 'min_points': MIN_POINTS, 'min_span_min': MIN_SPAN_S / 60,
            'cycle_started_at': cut_at, 'waterings_seen': cycles, 'target': target}
    span = pts[-1][0] - pts[0][0] if pts else 0
    base['span_min'] = round(span / 60, 1)
    if len(pts) < MIN_POINTS or span < MIN_SPAN_S:
        return {**base, 'status': 'not_enough_data', 'hours_to_target': None, 'confidence': 'none'}
    a, b, r2, t0 = linear_fit(pts)
    fitted_now = a + b * (now - t0) / 3600
    base.update({'slope_pct_per_h': round(b, 3), 'r2': round(r2, 3), 'fitted_now': round(fitted_now, 2),
                 'confidence': confidence(r2, len(pts))})
    if b > -MIN_DRYING_SLOPE_PER_H:
        return {**base, 'status': 'not_drying', 'hours_to_target': None}
    if base['confidence'] == 'none':
        return {**base, 'status': 'poor_fit', 'hours_to_target': None}
    if target is None:
        return {**base, 'status': 'no_target', 'hours_to_target': None}
    hours = max(0.0, (target - fitted_now) / b)
    if hours > MAX_FORECAST_H:
        return {**base, 'status': 'beyond_horizon', 'hours_to_target': None, 'max_forecast_h': MAX_FORECAST_H}
    return {**base, 'status': 'ok', 'hours_to_target': round(hours, 2), 'expected_at': round(now + hours * 3600, 0)}


# ---------------------------------------------------------------------------- 5. fertigation

def fertigation_due(guidance, last_run_at, now):
    """guidance: validated kb_fertigation rows for the stage; last_run_at: epoch of the last recorded fert run or None.
    Schedule-based only: there is no fertigation sensor, so EC / pH are guidance for mixing, not measurements."""
    basis = ('schedule only: time since the last recorded fertigation run vs the validated stage frequency. '
             'No fertigation / EC / pH sensor exists, so nothing here is measured.')
    if not guidance:
        return {'status': 'no_validated_guidance', 'basis': basis, 'last_run_at': last_run_at, 'items': []}
    items = []
    for g in guidance:
        item = {'nutrient': g['nutrient'], 'frequency_days': g['frequency_days'],
                'strength': None if g.get('strength_value') is None else {'value': g['strength_value'], 'unit': g['strength_unit']},
                'ec_range_ds_m': None if g.get('ec_min') is None else [g['ec_min'], g['ec_max']],
                'ph_range': None if g.get('ph_min') is None else [g['ph_min'], g['ph_max']],
                'source_id': g['id']}
        if last_run_at is None:
            item.update({'status': 'no_run_recorded', 'due_at': None, 'days_since_last': None})
        else:
            due_at = last_run_at + g['frequency_days'] * 86400
            item.update({'status': 'due' if now >= due_at else 'not_due', 'due_at': round(due_at, 0),
                         'days_since_last': round((now - last_run_at) / 86400, 2),
                         'days_until_due': round((due_at - now) / 86400, 2)})
        items.append(item)
    order = ('due', 'no_run_recorded', 'not_due')
    status = next((s for s in order if any(i['status'] == s for i in items)), 'not_due')
    return {'status': status, 'basis': basis, 'last_run_at': last_run_at, 'items': items}

