"""ADVISORY recommendation for one zone (docs/ARCHITECTURE.md, "Cloud API v0.4", "Recommendation (advisory)").

GET /zones/{id}/recommendation - app auth, READ ONLY. It compares the zone's live readings with the validated
knowledge base (app/kb.py) and the thresholds the Pi uses, and returns numbers with their working and sources.
It never changes thresholds, zones, plant stages or commands, never queues anything and never touches the Pi's
rules: the Pi stays the decision-maker. A person decides whether to apply a recommendation through the normal
thresholds route.

Imported by app.main at the end of the module (like app.control).
"""
import json
import time

from fastapi import APIRouter, Depends, HTTPException, Query

from app import advisor_calc as calc
from app import kb
from app import main as core

router = APIRouter()

WINDOW_S = 72 * 3600          # readings looked at for the forecast
MAX_ROWS = 20000
FERT_EVENT = 'Zone {zid}: P1 ON from the fert tank'   # edge/edge/main.py: the edge's own report that P1 pumped from SV2


def _readings(db, zid, now):
    return [(r['received_at'], r['moisture']) for r in db.execute(
        'SELECT received_at, moisture FROM readings WHERE zone_id=? AND received_at>=? AND received_at<=? '
        'ORDER BY received_at LIMIT ?', (zid, now - WINDOW_S, now + 60, MAX_ROWS))]


def _watering_ends(db, zid, now):
    """When a watering of this zone ended: cloud sessions (legacy simulation) and the zone valve reported off by the Pi."""
    cuts = [r['ended_at'] for r in db.execute(
        'SELECT ended_at FROM watering_sessions WHERE zone_id=? AND ended_at IS NOT NULL AND ended_at>=? AND ended_at<=?',
        (zid, now - WINDOW_S, now))]
    valves = [r['id'] for r in db.execute('SELECT id FROM actuators WHERE zone_id=?', (zid,))]
    for valve in valves:
        cuts += [r['at'] for r in db.execute(
            "SELECT at FROM telemetry_records WHERE kind='actuator_state' AND at>=? AND at<=? "
            "AND json_extract(payload,'$.actuator')=? AND json_extract(payload,'$.on')=0", (now - WINDOW_S, now, valve))]
    return sorted(cuts), valves


def _last_fert_run(db, zid, now):
    """Latest recorded fertigation run of this zone (see ARCHITECTURE: how fertigation runs are recorded)."""
    r = db.execute("SELECT MAX(at) t FROM telemetry_records WHERE kind='event' AND at<=? "
                   "AND json_extract(payload,'$.message') LIKE ?", (now, FERT_EVENT.format(zid=zid) + '%')).fetchone()
    s = db.execute("SELECT MAX(started_at) t FROM watering_sessions WHERE zone_id=? AND source='fert' AND started_at<=?",
                   (zid, now)).fetchone()
    times = [x for x in (r['t'], s['t']) if x is not None]
    return max(times) if times else None


def _latest_temperature(db, zid, now):
    r = db.execute('SELECT temperature, received_at FROM readings WHERE zone_id=? AND temperature IS NOT NULL '
                   'AND received_at>=? ORDER BY received_at DESC LIMIT 1', (zid, now - core.FRESH_NORMAL)).fetchone()
    return None if r is None else dict(r)


def _temperature_check(stage, reading):
    if stage is None or stage.get('temp_min_c') is None:
        return {'status': 'no_validated_range'}
    rng = [stage['temp_min_c'], stage['temp_max_c']]
    if reading is None:
        return {'status': 'no_temperature_reading', 'range_c': rng}
    t = reading['temperature']
    status = 'below_range' if t < rng[0] else 'above_range' if t > rng[1] else 'in_range'
    return {'status': status, 'range_c': rng, 'current_c': t, 'at': reading['received_at']}


@router.get('/zones/{zid}/recommendation', dependencies=[Depends(core.app_auth)], tags=['advisory'])
def recommendation(zid: int, plant_id: int | None = Query(default=None, ge=1), stage: str | None = Query(default=None, max_length=40),
                   soil_id: int | None = Query(default=None, ge=1)):
    """Advisory only. `plant_id` / `stage` / `soil_id` override the zone's own for a what-if (nothing is saved)."""
    now = time.time()
    z = core.zone(zid)
    use_plant = plant_id if plant_id is not None else z.get('plant_id')
    use_stage = stage if stage is not None else z.get('growth_stage')
    use_soil = soil_id if soil_id is not None else z.get('soil_id')

    with core.conn() as db:
        plant = db.execute('SELECT id,name FROM plants WHERE id=?', (use_plant,)).fetchone() if use_plant else None
        soil = db.execute('SELECT id,name FROM soils WHERE id=?', (use_soil,)).fetchone() if use_soil else None
        if plant_id is not None and plant is None:
            raise HTTPException(404, 'Plant not found')
        if soil_id is not None and soil is None:
            raise HTTPException(404, 'Soil not found')
        st = kb.validated_stage(db, use_plant, use_stage) if plant else None
        so = kb.validated_soil(db, use_soil) if soil else None
        cal = kb.validated_calibration(db, use_soil) if soil else None
        fert = kb.validated_fertigation(db, use_plant, use_stage) if plant else []
        points = calc.bucket_means(_readings(db, zid, now))
        cuts, valves = _watering_ends(db, zid, now)
        last_fert = _last_fert_run(db, zid, now)
        temp = _latest_temperature(db, zid, now)
    mean = core.moisture(zid, now)
    eff = core.thresholds(z)

    missing = []
    if not use_plant:
        missing.append('zone has no plant (pass ?plant_id= for a what-if)')
    elif plant is None:
        missing.append(f'plant {use_plant} not in the catalog')
    elif st is None:
        missing.append(f'no validated knowledge for plant {plant["name"]!r}, stage {use_stage!r}')
    if not use_soil:
        missing.append('zone has no soil (pass ?soil_id= for a what-if)')
    elif soil is None:
        missing.append(f'soil {use_soil} not in the catalog')
    elif so is None:
        missing.append(f'no validated knowledge for soil {soil["name"]!r}')
    validated = st is not None and so is not None

    # Thresholds the Pi actually uses (sensor %) and the comparison / forecast against them: measured data only.
    eff_low, eff_high = (None, None) if eff is None else eff
    fc_eff = calc.forecast_dry(points, cuts, eff_low, now)
    thresholds = {'effective': {'low': eff_low, 'high': eff_high, 'unit': 'sensor %',
                                'source': 'plant_stage' if z.get('plant_id') else 'zone'},
                  'recommended': None}
    comparison = {'effective': calc.compare(mean, eff_low, eff_high, fc_eff), 'recommended': None}
    forecast = {'to_effective_low': fc_eff, 'to_recommended_low': None}
    source_rows = []

    if validated:
        band = calc.recommend_band(st, so)
        sensor = calc.to_sensor_pct(band, cal)
        thresholds['recommended'] = {'volumetric': band, 'sensor_pct': sensor}
        source_rows += [kb.source_ref('kb_plant_stages', st), kb.source_ref('kb_soils', so)]
        if cal is not None:
            source_rows.append(kb.source_ref('kb_sensor_calibrations', cal))
        if sensor['convertible']:
            fc_rec = calc.forecast_dry(points, cuts, sensor['low'], now)
            forecast['to_recommended_low'] = fc_rec
            comparison['recommended'] = calc.compare(mean, sensor['low'], sensor['high'], fc_rec)
        else:
            comparison['recommended'] = {'status': 'not_comparable_uncalibrated',
                                         'note': 'readings are sensor %, the recommendation is volumetric; '
                                                 'not convertible until calibrated'}
    source_rows += [kb.source_ref('kb_fertigation', g) for g in fert]

    return {
        'zone_id': zid, 'name': z['name'], 'generated_at': now,
        'advisory_only': True,
        'note': 'Advice only. Nothing was changed: thresholds, zones and commands are untouched and the Pi keeps deciding. '
                'Apply a recommendation yourself with PUT /zones/{id}/thresholds if you agree with it.',
        'validated_data_available': validated,
        'validated_parts': {'plant_stage': st is not None, 'soil': so is not None, 'sensor_calibration': cal is not None,
                            'fertigation': bool(fert)},
        'missing': missing,
        'inputs': {'plant_id': use_plant, 'plant': plant['name'] if plant else None, 'stage': use_stage,
                   'soil_id': use_soil, 'soil': soil['name'] if soil else None,
                   'from': 'query' if any(x is not None for x in (plant_id, stage, soil_id)) else 'zone'},
        'thresholds': thresholds,
        'comparison': comparison,
        'forecast': forecast,
        'fertigation': calc.fertigation_due(fert, last_fert, now),
        'plant_conditions': {
            'temperature': _temperature_check(st, temp),
            'waterlogging_sensitivity': st.get('waterlogging_sensitivity') if st else None,
            'stage_length_days': st.get('stage_length_days') if st else None,
            'crop_coefficient': st.get('crop_coefficient') if st else None,
            'root_depth_m': st.get('root_depth_m') if st else None,
        },
        'data_used': {
            'current_mean_pct': None if mean is None else round(mean, 2),
            'current_mean_rule': 'mean of the zone\'s sensors, every sensor fresh (<= 16 min) or null',
            'window_h': WINDOW_S / 3600, 'zone_mean_points': len(points),
            'first_point_at': points[0][0] if points else None, 'last_point_at': points[-1][0] if points else None,
            'watering_ends_seen': len(cuts), 'zone_valves': valves, 'last_fertigation_run_at': last_fert,
        },
        'assumptions': ([f'high = FC - {calc.HIGH_MARGIN_FRACTION_OF_AW:g} x AW is a placeholder engineering margin, '
                         'not crop data: confirm with the expert'] if validated else []),
        'source_rows': source_rows,
    }
