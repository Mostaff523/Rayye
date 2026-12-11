"""Advisory recommendation engine: knowledge base, import tool, calculator, forecast, GET /zones/{id}/recommendation.

All plant / soil values here are SYNTHETIC FIXTURES, made up for arithmetic checks only. They are not agronomic
data, they live only in the per-test temporary database (client fixture -> tmp_path) and are never seeded anywhere.
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from app import advisor_calc as calc
from app import kb
from app import main as m
from test_v040_control import DEVICE, PI, client, user  # noqa: F401  (client = fixture)

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / 'tools'))
import import_knowledge_base as tool  # noqa: E402

FIXTURE_PLANT = 'FIXTURE plant (test only)'
FIXTURE_SOIL = 'FIXTURE soil (test only)'
FIXTURE_STAGE = 'fixture-stage'
FIXTURE_SOURCE = 'FIXTURE: synthetic test values, not agronomic data'
VALIDATED = {'source': FIXTURE_SOURCE, 'validated_by': 'FIXTURE tester', 'validated_at': '2026-12-01'}

# Synthetic numbers chosen for easy arithmetic: AW = 0.40 - 0.10 = 0.30; low = 0.40 - 0.5*0.30 = 0.25;
# high = 0.40 - 0.10*0.30 = 0.37. Calibration 0 m3/m3 -> 0 %, 0.50 -> 100 %: low 50 %, high 74 %.
FIXTURE_STAGE_ROW = {'plant': FIXTURE_PLANT, 'stage': FIXTURE_STAGE, 'allowed_depletion': '0.5', 'crop_coefficient': '1.0',
                     'root_depth_m': '0.3', 'stage_length_days': '20', 'temp_min_c': '10', 'temp_max_c': '30',
                     'waterlogging_sensitivity': 'high'}
FIXTURE_SOIL_ROW = {'soil': FIXTURE_SOIL, 'field_capacity_vwc': '0.40', 'wilting_point_vwc': '0.10'}
FIXTURE_CAL_ROW = {'soil': FIXTURE_SOIL, 'model': 'linear', 'vwc_a': '0', 'pct_a': '0', 'vwc_b': '0.5', 'pct_b': '100'}
FIXTURE_FERT_ROW = {'plant': FIXTURE_PLANT, 'stage': FIXTURE_STAGE, 'nutrient': 'FIXTURE nutrient', 'frequency_days': '7',
                    'strength_value': '1', 'strength_unit': 'g/L', 'ec_min': '1', 'ec_max': '2', 'ph_min': '6', 'ph_max': '7'}


def db():
    c = sqlite3.connect(m.DB)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    return c


def put(kind, row, validated=True):
    clean = kb.validate_row(kind, {**row, **(VALIDATED if validated else {'source': FIXTURE_SOURCE})})
    with db() as c:
        kb.write_rows(c, kind, [clean], imported_from='test')


def ids():
    with db() as c:
        return (c.execute('SELECT id FROM plants WHERE name=?', (FIXTURE_PLANT,)).fetchone()['id'],
                c.execute('SELECT id FROM soils WHERE name=?', (FIXTURE_SOIL,)).fetchone()['id'])


def rec(client, plant=True, soil=True, zid=1, headers=None):
    p, s = ids()
    q = '&'.join(x for x in (f'plant_id={p}&stage={FIXTURE_STAGE}' if plant else '', f'soil_id={s}' if soil else '') if x)
    r = client.get(f'/zones/{zid}/recommendation' + (f'?{q}' if q else ''), headers=headers or user())
    assert r.status_code == 200, r.text
    return r.json()


def send(client, records):
    for i in range(0, len(records), 500):
        r = client.post(f'/devices/{PI}/telemetry/batch', headers=DEVICE, json={'records': records[i:i + 500]})
        assert r.status_code == 200 and not r.json()['rejected'], r.text


_seq = iter(range(10 ** 6))


def drying(now, start_pct, slope_per_h, minutes, zid=1, step_s=60):
    """Two sensors per zone, one reading per minute, ending 30 s ago."""
    out = []
    for k in range(minutes):
        t = now - 30 - (minutes - 1 - k) * step_s
        v = start_pct + slope_per_h * (k * step_s) / 3600
        for sensor in ('SMA', 'SMB'):
            out.append({'id': f'r{next(_seq)}', 'kind': 'soil_moisture', 'at': t, 'zone_id': zid,
                        'node_id': f'esp32-{zid}', 'sensor_id': sensor, 'value': round(v, 3)})
    return out


def snapshot():
    """Every table the endpoint must never change."""
    with db() as c:
        return {t: [tuple(r) for r in c.execute(f'SELECT * FROM {t} ORDER BY 1')]
                for t in ('zones', 'plant_stages', 'commands', 'actuators', 'devices', 'events', 'notifications',
                          'watering_sessions', 'configuration', 'kb_plant_stages', 'kb_soils', 'kb_fertigation',
                          'kb_sensor_calibrations', 'readings', 'telemetry_records')}


# ------------------------------------------------------------------------------- calculator

def test_calculator_values_and_steps():
    band = calc.recommend_band({'allowed_depletion': 0.5}, {'field_capacity_vwc': 0.40, 'wilting_point_vwc': 0.10})
    assert band['computed'] and band['unit'] == 'm3/m3'
    assert band['low'] == pytest.approx(0.25) and band['high'] == pytest.approx(0.37)
    s = band['steps']
    assert s['available_water_vwc'] == pytest.approx(0.30) and s['depletion_vwc'] == pytest.approx(0.15)
    assert s['high_margin_vwc'] == pytest.approx(0.03) and s['low_formula'] == 'FC - p * AW'
    assert band['checks'] == []


def test_calculator_missing_input_invents_nothing():
    band = calc.recommend_band({'allowed_depletion': None}, {'field_capacity_vwc': 0.4, 'wilting_point_vwc': 0.1})
    assert band == {'computed': False, 'missing': ['allowed_depletion']}
    assert calc.to_sensor_pct(band, None)['convertible'] is False


def test_preferred_range_overlap_flag():
    band = calc.recommend_band({'allowed_depletion': 0.5, 'moisture_low_vwc': 0.05, 'moisture_high_vwc': 0.08},
                               {'field_capacity_vwc': 0.40, 'wilting_point_vwc': 0.10})
    assert band['preferred_range_vwc']['overlaps_computed_band'] is False and band['checks']


def test_uncalibrated_sensor_flag():
    band = calc.recommend_band({'allowed_depletion': 0.5}, {'field_capacity_vwc': 0.40, 'wilting_point_vwc': 0.10})
    out = calc.to_sensor_pct(band, None)
    assert out['convertible'] is False and out['low'] is None and out['high'] is None
    assert 'not convertible until calibrated' in out['note']


def test_linear_calibration_conversion():
    band = calc.recommend_band({'allowed_depletion': 0.5}, {'field_capacity_vwc': 0.40, 'wilting_point_vwc': 0.10})
    out = calc.to_sensor_pct(band, {'model': 'linear', 'vwc_a': 0, 'pct_a': 0, 'vwc_b': 0.5, 'pct_b': 100})
    assert out['convertible'] and out['low'] == 50.0 and out['high'] == 74.0 and out['checks'] == []
    # A sensor that reads lower when wetter (inverted) still gives low < high.
    inv = calc.to_sensor_pct(band, {'model': 'linear', 'vwc_a': 0, 'pct_a': 100, 'vwc_b': 0.5, 'pct_b': 0})
    assert inv['low'] == 26.0 and inv['high'] == 50.0
    assert calc.to_sensor_pct(band, {'model': 'cubic'})['convertible'] is False


def test_compare_statuses():
    assert calc.compare(None, 30, 55)['status'] == 'no_current_reading'
    assert calc.compare(25, 30, 55)['status'] == 'below_low'
    assert calc.compare(60, 30, 55)['status'] == 'above_high'
    assert calc.compare(40, 30, 55)['status'] == 'in_range'
    assert calc.compare(40, 30, 55, {'status': 'ok', 'hours_to_target': 5})['status'] == 'drying'
    assert calc.compare(40, 30, 55, {'status': 'ok', 'hours_to_target': 50})['status'] == 'in_range'
    assert calc.compare(40, None, None)['status'] == 'no_band'


# --------------------------------------------------------------------------------- forecast

def line(now, start, slope_per_h, n, step=60):
    return [(now - (n - 1 - k) * step, start + slope_per_h * k * step / 3600) for k in range(n)]


def test_forecast_not_enough_points():
    now = 2_000_000_000.0
    out = calc.forecast_dry(line(now, 50, -2, calc.MIN_POINTS - 1), [], 30, now)
    assert out['status'] == 'not_enough_data' and out['hours_to_target'] is None and out['confidence'] == 'none'


def test_forecast_not_enough_span():
    now = 2_000_000_000.0
    out = calc.forecast_dry(line(now, 50, -2, 20, step=10), [], 30, now)   # 20 points over ~3 min
    assert out['status'] == 'not_enough_data'


def test_forecast_straight_line():
    now = 2_000_000_000.0
    pts = line(now, 50, -2.0, 61)                       # 60 min drying at 2 %/h: 50 -> 48
    out = calc.forecast_dry(pts, [], 30, now)
    assert out['status'] == 'ok' and out['confidence'] == 'high' and out['r2'] == pytest.approx(1.0)
    assert out['slope_pct_per_h'] == pytest.approx(-2.0)
    assert out['hours_to_target'] == pytest.approx(9.0, abs=0.01)  # 48 -> 30 at 2 %/h


def test_forecast_uses_only_the_current_cycle():
    now = 2_000_000_000.0
    pts = line(now - 3600, 40, -2.0, 30) + line(now, 60, -1.0, 40)   # watered (jump to 60) between the two
    out = calc.forecast_dry(pts, [], 30, now)
    assert out['points_used'] == 40 and out['waterings_seen'] == 1 and out['slope_pct_per_h'] == pytest.approx(-1.0)
    cut = calc.forecast_dry(pts, [now - 10 * 60], 30, now)          # recorded valve-off 10 min ago
    assert cut['status'] == 'not_enough_data' and cut['points_used'] == 10


def test_forecast_flat_and_noisy():
    now = 2_000_000_000.0
    assert calc.forecast_dry(line(now, 50, 0, 60), [], 30, now)['status'] == 'not_drying'
    noisy = [(t, v + (8 if k % 2 else -8)) for k, (t, v) in enumerate(line(now, 50, -0.5, 60))]
    assert calc.forecast_dry(noisy, [], 30, now)['status'] in ('poor_fit', 'not_drying')


def test_fertigation_due_is_schedule_based():
    g = [{'id': 1, 'nutrient': 'N', 'frequency_days': 7, 'strength_value': None, 'strength_unit': None,
          'ec_min': None, 'ec_max': None, 'ph_min': None, 'ph_max': None}]
    now = 2_000_000_000.0
    assert calc.fertigation_due([], None, now)['status'] == 'no_validated_guidance'
    assert calc.fertigation_due(g, None, now)['status'] == 'no_run_recorded'
    assert calc.fertigation_due(g, now - 3 * 86400, now)['status'] == 'not_due'
    due = calc.fertigation_due(g, now - 8 * 86400, now)
    assert due['status'] == 'due' and due['items'][0]['days_since_last'] == 8.0
    assert 'schedule only' in due['basis'] and 'nothing here is measured' in due['basis']


# ------------------------------------------------------------------------- validation / import

def test_missing_source_rejected():
    with pytest.raises(kb.RowError, match='source is required'):
        kb.validate_row('soils', dict(FIXTURE_SOIL_ROW))
    with pytest.raises(kb.RowError, match='source is required'):
        kb.validate_row('soils', {**FIXTURE_SOIL_ROW, 'source': '   ', 'validated_by': 'x', 'validated_at': '2026-12-01'})


def test_unit_and_range_checks():
    bad = [({**FIXTURE_SOIL_ROW, 'field_capacity_vwc': '40'}, 'fraction'),
           ({**FIXTURE_SOIL_ROW, 'wilting_point_vwc': '0.5'}, 'less than field_capacity'),
           ({**FIXTURE_SOIL_ROW, 'available_water_vwc': '0.2'}, 'does not match'),
           ({**FIXTURE_SOIL_ROW, 'depth_cm': '3'}, 'unknown column'),
           ({**FIXTURE_SOIL_ROW, 'validated_by': 'x'}, 'without validated_at'),
           ({**FIXTURE_SOIL_ROW, 'source_url': 'ftp://x'}, 'source_url')]
    for row, msg in bad:
        with pytest.raises(kb.RowError, match=msg):
            kb.validate_row('soils', {'source': FIXTURE_SOURCE, **row})
    with pytest.raises(kb.RowError, match='allowed_depletion'):
        kb.validate_row('plant_stages', {**FIXTURE_STAGE_ROW, 'allowed_depletion': '1.5', 'source': FIXTURE_SOURCE})
    with pytest.raises(kb.RowError, match='strength_unit'):
        kb.validate_row('fertigation', {**FIXTURE_FERT_ROW, 'strength_unit': 'spoons', 'source': FIXTURE_SOURCE})


def test_draft_unless_validated_by():
    assert kb.validate_row('soils', {**FIXTURE_SOIL_ROW, 'source': FIXTURE_SOURCE})['status'] == 'draft'
    row = kb.validate_row('soils', {**FIXTURE_SOIL_ROW, **VALIDATED})
    assert row['status'] == 'validated' and row['available_water_vwc'] == pytest.approx(0.30)


@pytest.mark.parametrize('name', ['plant_stages.csv', 'fertigation.csv', 'soils.csv', 'sensor_calibrations.csv',
                                  'plant_stages.json'])
def test_templates_are_refused(name, tmp_path):
    lines = []
    path = BACKEND / 'knowledge_base' / 'templates' / name
    kind = name.split('.')[0]
    assert tool.run(['--file', str(path), '--kind', kind, '--dry-run'], out=lines.append) == 1
    assert any('EXAMPLE' in x for x in lines) and lines[-1].endswith('nothing written.')


def test_import_tool_all_or_nothing_and_drafts(client, tmp_path):
    f = tmp_path / 'soils.csv'
    f.write_text('soil,field_capacity_vwc,wilting_point_vwc,source,validated_by,validated_at\n'
                 f'{FIXTURE_SOIL},0.40,0.10,{FIXTURE_SOURCE},,\n'
                 'FIXTURE other soil,0.40,0.10,,,\n', encoding='utf-8')     # second row: no source
    lines = []
    assert tool.run(['--file', str(f), '--kind', 'soils', '--db', m.DB], out=lines.append) == 1
    assert 'row 2: source is required' in ' '.join(lines)
    with db() as c:
        assert c.execute('SELECT COUNT(*) FROM kb_soils').fetchone()[0] == 0
        assert c.execute('SELECT COUNT(*) FROM soils WHERE name LIKE ?', ('FIXTURE%',)).fetchone()[0] == 0
    f.write_text('soil,field_capacity_vwc,wilting_point_vwc,source\n'
                 f'{FIXTURE_SOIL},0.40,0.10,{FIXTURE_SOURCE}\n', encoding='utf-8')
    lines = []
    assert tool.run(['--file', str(f), '--kind', 'soils', '--db', m.DB], out=lines.append) == 0
    with db() as c:
        assert [tuple(r) for r in c.execute('SELECT status, validated_by FROM kb_soils')] == [('draft', None)]


def test_json_import_validated(client, tmp_path):
    f = tmp_path / 'stages.json'
    f.write_text(json.dumps({'kind': 'plant_stages', 'rows': [{**FIXTURE_STAGE_ROW, **VALIDATED}]}), encoding='utf-8')
    assert tool.run(['--file', str(f), '--db', m.DB], out=lambda *_: None) == 0
    with db() as c:
        r = c.execute('SELECT * FROM kb_plant_stages').fetchone()
    assert r['status'] == 'validated' and r['allowed_depletion'] == 0.5 and r['validated_by'] == 'FIXTURE tester'


# --------------------------------------------------------------------------------- endpoint

def test_no_validated_data(client):
    body = client.get('/zones/1/recommendation', headers=user()).json()
    assert body['validated_data_available'] is False and body['advisory_only'] is True
    assert body['thresholds']['recommended'] is None and body['comparison']['recommended'] is None
    assert body['source_rows'] == [] and body['assumptions'] == []
    assert body['fertigation']['status'] == 'no_validated_guidance'
    assert body['thresholds']['effective'] == {'low': 30, 'high': 55, 'unit': 'sensor %', 'source': 'zone'}
    assert any('no plant' in x for x in body['missing']) and any('no soil' in x for x in body['missing'])
    assert body['forecast']['to_effective_low']['status'] == 'not_enough_data'
    assert body['comparison']['effective']['status'] == 'no_current_reading'


def test_draft_rows_are_ignored(client):
    put('plant_stages', FIXTURE_STAGE_ROW, validated=False)
    put('soils', FIXTURE_SOIL_ROW, validated=False)
    put('sensor_calibrations', FIXTURE_CAL_ROW, validated=False)
    put('fertigation', FIXTURE_FERT_ROW, validated=False)
    body = rec(client)
    assert body['validated_data_available'] is False
    assert body['validated_parts'] == {'plant_stage': False, 'soil': False, 'sensor_calibration': False, 'fertigation': False}
    assert body['thresholds']['recommended'] is None and body['source_rows'] == []
    assert body['fertigation']['status'] == 'no_validated_guidance'


def test_validated_uncalibrated_returns_volumetric_only(client):
    put('plant_stages', FIXTURE_STAGE_ROW)
    put('soils', FIXTURE_SOIL_ROW)
    body = rec(client)
    assert body['validated_data_available'] is True and body['missing'] == []
    vol = body['thresholds']['recommended']['volumetric']
    assert vol['low'] == pytest.approx(0.25) and vol['high'] == pytest.approx(0.37)
    sensor = body['thresholds']['recommended']['sensor_pct']
    assert sensor['convertible'] is False and sensor['low'] is None
    assert 'not convertible until calibrated' in sensor['note']
    assert body['comparison']['recommended']['status'] == 'not_comparable_uncalibrated'
    assert {r['table'] for r in body['source_rows']} == {'kb_plant_stages', 'kb_soils'}
    assert all(r['source'] == FIXTURE_SOURCE and r['status'] == 'validated' for r in body['source_rows'])
    assert body['assumptions'] and body['plant_conditions']['waterlogging_sensitivity'] == 'high'


def test_calibrated_comparison_and_forecast(client):
    for kind, row in (('plant_stages', FIXTURE_STAGE_ROW), ('soils', FIXTURE_SOIL_ROW),
                      ('sensor_calibrations', FIXTURE_CAL_ROW)):
        put(kind, row)
    send(client, drying(time.time(), 70, -3.0, 60))       # 70 -> ~67 % over an hour
    body = rec(client)
    assert body['thresholds']['recommended']['sensor_pct'] == {
        'convertible': True, 'low': 50.0, 'high': 74.0, 'model': 'linear',
        'note': 'converted with the validated sensor calibration', 'checks': []}
    fc = body['forecast']['to_recommended_low']
    assert fc['status'] == 'ok' and fc['slope_pct_per_h'] == pytest.approx(-3.0, abs=0.05)
    assert fc['hours_to_target'] == pytest.approx(17 / 3, abs=0.1)          # ~67 -> 50 at 3 %/h
    assert body['comparison']['recommended']['status'] == 'drying'
    # Effective (Pi) band 30/55: 67 % is above high.
    assert body['comparison']['effective']['status'] == 'above_high'
    assert body['data_used']['current_mean_pct'] == pytest.approx(67.05, abs=0.1)


def test_zone_soil_and_plant_from_the_zone_row(client):
    put('plant_stages', FIXTURE_STAGE_ROW)
    put('soils', FIXTURE_SOIL_ROW)
    p, s = ids()
    with db() as c:   # set directly: PUT /zones would also need the full body
        c.execute('UPDATE zones SET plant_id=?, soil_id=?, growth_stage=? WHERE id=2', (p, s, FIXTURE_STAGE))
    body = client.get('/zones/2/recommendation', headers=user()).json()
    assert body['inputs']['from'] == 'zone' and body['validated_data_available'] is True
    # This zone follows a plant without a plant_stages band: the Pi gets no thresholds; the advisor says so, sets nothing.
    assert body['thresholds']['effective']['low'] is None and body['thresholds']['effective']['source'] == 'plant_stage'


def test_fertigation_from_the_edge_event(client):
    put('plant_stages', FIXTURE_STAGE_ROW)
    put('soils', FIXTURE_SOIL_ROW)
    put('fertigation', FIXTURE_FERT_ROW)
    now = time.time()
    send(client, [{'id': 'f1', 'kind': 'event', 'at': now - 8 * 86400 + 60, 'severity': 'info',
                   'message': 'Zone 1: P1 ON from the fert tank (moisture 30%)'},
                  {'id': 'f2', 'kind': 'event', 'at': now - 3600, 'severity': 'info',
                   'message': 'Zone 2: P1 ON from the fert tank (moisture 30%)'},       # other zone
                  {'id': 'f3', 'kind': 'event', 'at': now - 1800, 'severity': 'info',
                   'message': 'Zone 1: P1 ON from the water tank (moisture 30%)'}])     # water, not fert
    body = rec(client)
    f = body['fertigation']
    assert f['last_run_at'] == pytest.approx(now - 8 * 86400 + 60, abs=1)
    assert f['status'] == 'due' and f['items'][0]['nutrient'] == 'FIXTURE nutrient'
    assert any(r['table'] == 'kb_fertigation' for r in body['source_rows'])


def test_valve_off_starts_a_new_cycle(client):
    now = time.time()
    send(client, drying(now, 60, -2.0, 60))
    send(client, [{'id': 'v1', 'kind': 'actuator_state', 'at': now - 10 * 60, 'actuator': 'SV3', 'on': False}])
    fc = client.get('/zones/1/recommendation', headers=user()).json()['forecast']['to_effective_low']
    assert fc['status'] == 'not_enough_data' and fc['waterings_seen'] == 1 and fc['points_used'] == 10


def test_endpoint_changes_nothing(client):
    for kind, row in (('plant_stages', FIXTURE_STAGE_ROW), ('soils', FIXTURE_SOIL_ROW),
                      ('sensor_calibrations', FIXTURE_CAL_ROW), ('fertigation', FIXTURE_FERT_ROW)):
        put(kind, row)
    send(client, drying(time.time(), 45, -3.0, 40))     # below the recommended low: still nothing may happen
    config_before = client.get(f'/devices/{PI}/config', headers=DEVICE).json()
    with db() as c:
        c.execute('UPDATE devices SET last_seen=1 WHERE id=?', (PI,))     # the config read above sets last_seen
    before = snapshot()
    for zid in (1, 2):
        body = rec(client, zid=zid)
        assert body['comparison']['recommended']['status'] == ('below_low' if zid == 1 else 'no_current_reading')
    client.get('/zones/1/recommendation', headers=user())
    assert snapshot() == before
    after = client.get(f'/devices/{PI}/config', headers=DEVICE).json()
    assert after['version'] == config_before['version'] and after['zones'] == config_before['zones']
    assert client.get('/commands', headers=user()).json() == []
    assert not m.ACTIVE


def test_auth_and_errors(client):
    assert client.get('/zones/1/recommendation').status_code == 401
    with db() as c:
        from app import device_tokens
        token = device_tokens.issue(c, PI)
    assert client.get('/zones/1/recommendation', headers={'Authorization': f'Bearer {token}'}).status_code == 401
    assert client.get('/zones/99/recommendation', headers=user()).status_code == 404
    assert client.get('/zones/1/recommendation?plant_id=9999', headers=user()).status_code == 404
    assert client.get('/zones/1/recommendation?soil_id=9999', headers=user()).status_code == 404
    assert client.get('/zones/1/recommendation', headers=DEVICE).status_code == 200     # shared token = admin


def test_nothing_seeded(client):
    with db() as c:
        for t in ('kb_plant_stages', 'kb_soils', 'kb_fertigation', 'kb_sensor_calibrations'):
            assert c.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM plants WHERE name LIKE 'FIXTURE%'").fetchone()[0] == 0
