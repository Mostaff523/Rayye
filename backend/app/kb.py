"""Plant / soil knowledge base for the ADVISORY recommendation engine (docs/ARCHITECTURE.md, "Cloud API v0.4",
"Recommendation (advisory)").

Standard library only (no FastAPI import), so backend/tools/import_knowledge_base.py can use it on the SQLite file.

Rules:
- No agronomic number lives in this code. Every value comes from an import file that names its source; an
  agricultural expert validates it (validated_by + validated_at). Nothing is seeded.
- Every row carries provenance: source, source_url, validated_by, validated_at, status ('draft' | 'validated').
  The engine reads only status='validated' rows.
- These tables are separate from plant_stages / zones.low/high (the thresholds the Pi uses). Importing knowledge
  never changes a threshold, a zone or a command.

Units (all volumetric water content as a FRACTION m3/m3, e.g. 0.30, never 30):
  plant_stages  stage_length_days [d], crop_coefficient [-], root_depth_m [m], allowed_depletion [fraction of
                available water], moisture_low_vwc / moisture_high_vwc [m3/m3], temp_min_c / temp_max_c [degC],
                waterlogging_sensitivity low|medium|high
  fertigation   frequency_days [d], strength_value + strength_unit (g/L, mL/L, mg/L, ppm), ec_min / ec_max [dS/m],
                ph_min / ph_max [pH]
  soils         field_capacity_vwc, wilting_point_vwc, available_water_vwc [m3/m3], infiltration_rate_mm_h [mm/h]
  calibrations  linear sensor map for one soil: two points (vwc_a, pct_a), (vwc_b, pct_b); pct = sensor percent 0-100
"""
import math
import time
from datetime import datetime, timezone

STATUSES = ('draft', 'validated')
PROVENANCE = ('source', 'source_url', 'validated_by', 'validated_at')
AW_TOLERANCE = 0.005          # m3/m3: a given available_water must match FC - WP within this (rounding)

# Provenance columns shared by every knowledge-base table.
_PROV_SQL = ("source TEXT NOT NULL CHECK(length(trim(source))>0), source_url TEXT, validated_by TEXT, validated_at REAL, "
             "status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','validated')), "
             "imported_at REAL NOT NULL, imported_from TEXT, "
             "CHECK(status='draft' OR (validated_by IS NOT NULL AND validated_at IS NOT NULL))")


def init_tables(db):
    """Additive only (CREATE IF NOT EXISTS). Nothing is inserted."""
    db.executescript(f'''
    CREATE TABLE IF NOT EXISTS kb_plant_stages(id INTEGER PRIMARY KEY, plant_id INTEGER NOT NULL REFERENCES plants(id),
        stage TEXT NOT NULL, stage_order INTEGER, stage_length_days REAL, crop_coefficient REAL, root_depth_m REAL,
        allowed_depletion REAL, moisture_low_vwc REAL, moisture_high_vwc REAL, temp_min_c REAL, temp_max_c REAL,
        waterlogging_sensitivity TEXT, notes TEXT NOT NULL DEFAULT '', {_PROV_SQL}, UNIQUE(plant_id,stage,status));
    CREATE TABLE IF NOT EXISTS kb_fertigation(id INTEGER PRIMARY KEY, plant_id INTEGER NOT NULL REFERENCES plants(id),
        stage TEXT NOT NULL, nutrient TEXT NOT NULL, frequency_days REAL NOT NULL, strength_value REAL, strength_unit TEXT,
        ec_min REAL, ec_max REAL, ph_min REAL, ph_max REAL, notes TEXT NOT NULL DEFAULT '', {_PROV_SQL},
        UNIQUE(plant_id,stage,nutrient,status));
    CREATE TABLE IF NOT EXISTS kb_soils(id INTEGER PRIMARY KEY, soil_id INTEGER NOT NULL REFERENCES soils(id),
        field_capacity_vwc REAL NOT NULL, wilting_point_vwc REAL NOT NULL, available_water_vwc REAL NOT NULL,
        infiltration_rate_mm_h REAL, drainage_notes TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '', {_PROV_SQL},
        UNIQUE(soil_id,status));
    CREATE TABLE IF NOT EXISTS kb_sensor_calibrations(id INTEGER PRIMARY KEY, soil_id INTEGER NOT NULL REFERENCES soils(id),
        model TEXT NOT NULL, vwc_a REAL NOT NULL, pct_a REAL NOT NULL, vwc_b REAL NOT NULL, pct_b REAL NOT NULL,
        notes TEXT NOT NULL DEFAULT '', {_PROV_SQL}, UNIQUE(soil_id,status));
    ''')


# ---------------------------------------------------------------------------------- validation

class RowError(ValueError):
    pass


def _text(row, key, required=False, max_len=500):
    v = row.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise RowError(f'{key} is required')
        return None
    if not isinstance(v, str):
        v = str(v)
    v = v.strip()
    if len(v) > max_len:
        raise RowError(f'{key} longer than {max_len} characters')
    return v


def _num(row, key, lo, hi, unit, required=False, lo_open=False, hi_open=False):
    v = row.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise RowError(f'{key} [{unit}] is required')
        return None
    if isinstance(v, bool):
        raise RowError(f'{key} must be a number [{unit}]')
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise RowError(f'{key} must be a number [{unit}], got {v!r}')
    if not math.isfinite(x):
        raise RowError(f'{key} must be finite')
    if x < lo or x > hi or (lo_open and x == lo) or (hi_open and x == hi):
        raise RowError(f'{key}={x:g} outside {"(" if lo_open else "["}{lo:g}, {hi:g}{")" if hi_open else "]"} {unit}')
    return x


def _vwc(row, key, required=False):
    """Volumetric water content as a fraction. A value like 30 means percent was typed: say so."""
    x = _num(row, key, 0, 100, 'm3/m3', required=required)
    if x is not None and x > 1:
        raise RowError(f'{key}={x:g}: volumetric water content is a fraction m3/m3 (e.g. 0.30), not a percent')
    return _num(row, key, 0, 0.8, 'm3/m3', required=required)


def _pair(lo_v, hi_v, lo_key, hi_key):
    if (lo_v is None) != (hi_v is None):
        raise RowError(f'{lo_key} and {hi_key} must be given together')
    if lo_v is not None and lo_v >= hi_v:
        raise RowError(f'{lo_key} must be less than {hi_key}')


def parse_date(v, key='validated_at'):
    """ISO date or datetime (UTC if no zone) -> epoch seconds."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    try:
        d = datetime.fromisoformat(str(v).strip())
    except ValueError:
        raise RowError(f'{key} must be an ISO date like 2026-12-11, got {v!r}')
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    if d.timestamp() > time.time() + 86400:
        raise RowError(f'{key} is in the future')
    return d.timestamp()


def provenance(row):
    """source required; validated only with validated_by AND validated_at; anything else is a draft."""
    source = _text(row, 'source', max_len=1000)
    if source is None:
        raise RowError('source is required (where the values come from); row rejected')
    url = _text(row, 'source_url', max_len=1000)
    if url is not None and not url.lower().startswith(('http://', 'https://', 'doi:')):
        raise RowError('source_url must start with http://, https:// or doi:')
    by = _text(row, 'validated_by', max_len=200)
    at = parse_date(row.get('validated_at'))
    if by is not None and at is None:
        raise RowError('validated_by given without validated_at (the date the expert validated it)')
    if by is None and at is not None:
        raise RowError('validated_at given without validated_by')
    return {'source': source, 'source_url': url, 'validated_by': by, 'validated_at': at,
            'status': 'validated' if by else 'draft'}


def validate_plant_stage(row):
    out = {'plant': _text(row, 'plant', required=True, max_len=80), 'stage': _text(row, 'stage', required=True, max_len=40)}
    order = _num(row, 'stage_order', 0, 100, 'index')
    out['stage_order'] = None if order is None else int(order)
    out['stage_length_days'] = _num(row, 'stage_length_days', 0, 3650, 'days', lo_open=True)
    out['crop_coefficient'] = _num(row, 'crop_coefficient', 0, 2.5, 'Kc (dimensionless)', lo_open=True)
    out['root_depth_m'] = _num(row, 'root_depth_m', 0, 5, 'm', lo_open=True)
    out['allowed_depletion'] = _num(row, 'allowed_depletion', 0, 1, 'fraction of available water', lo_open=True, hi_open=True)
    out['moisture_low_vwc'] = _vwc(row, 'moisture_low_vwc')
    out['moisture_high_vwc'] = _vwc(row, 'moisture_high_vwc')
    _pair(out['moisture_low_vwc'], out['moisture_high_vwc'], 'moisture_low_vwc', 'moisture_high_vwc')
    out['temp_min_c'] = _num(row, 'temp_min_c', -30, 60, 'degC')
    out['temp_max_c'] = _num(row, 'temp_max_c', -30, 60, 'degC')
    _pair(out['temp_min_c'], out['temp_max_c'], 'temp_min_c', 'temp_max_c')
    ws = _text(row, 'waterlogging_sensitivity', max_len=10)
    if ws is not None and ws.lower() not in ('low', 'medium', 'high'):
        raise RowError('waterlogging_sensitivity must be low, medium or high')
    out['waterlogging_sensitivity'] = ws.lower() if ws else None
    out['notes'] = _text(row, 'notes', max_len=2000) or ''
    if all(out[k] is None for k in ('stage_length_days', 'crop_coefficient', 'root_depth_m', 'allowed_depletion',
                                    'moisture_low_vwc', 'temp_min_c', 'waterlogging_sensitivity')):
        raise RowError('row has no values')
    return out


STRENGTH_UNITS = ('g/L', 'mL/L', 'mg/L', 'ppm')


def validate_fertigation(row):
    out = {'plant': _text(row, 'plant', required=True, max_len=80), 'stage': _text(row, 'stage', required=True, max_len=40),
           'nutrient': _text(row, 'nutrient', required=True, max_len=80)}
    out['frequency_days'] = _num(row, 'frequency_days', 0, 365, 'days', required=True, lo_open=True)
    out['strength_value'] = _num(row, 'strength_value', 0, 100000, 'see strength_unit', lo_open=True)
    unit = _text(row, 'strength_unit', max_len=10)
    if (unit is None) != (out['strength_value'] is None):
        raise RowError('strength_value and strength_unit must be given together')
    if unit is not None and unit not in STRENGTH_UNITS:
        raise RowError(f'strength_unit must be one of {", ".join(STRENGTH_UNITS)}')
    out['strength_unit'] = unit
    out['ec_min'] = _num(row, 'ec_min', 0, 20, 'dS/m')
    out['ec_max'] = _num(row, 'ec_max', 0, 20, 'dS/m')
    _pair(out['ec_min'], out['ec_max'], 'ec_min', 'ec_max')
    out['ph_min'] = _num(row, 'ph_min', 0, 14, 'pH')
    out['ph_max'] = _num(row, 'ph_max', 0, 14, 'pH')
    _pair(out['ph_min'], out['ph_max'], 'ph_min', 'ph_max')
    out['notes'] = _text(row, 'notes', max_len=2000) or ''
    return out


def validate_soil(row):
    out = {'soil': _text(row, 'soil', required=True, max_len=80)}
    fc = out['field_capacity_vwc'] = _vwc(row, 'field_capacity_vwc', required=True)
    wp = out['wilting_point_vwc'] = _vwc(row, 'wilting_point_vwc', required=True)
    if wp >= fc:
        raise RowError('wilting_point_vwc must be less than field_capacity_vwc')
    aw = _vwc(row, 'available_water_vwc')
    if aw is not None and abs(aw - (fc - wp)) > AW_TOLERANCE:
        raise RowError(f'available_water_vwc={aw:g} does not match field_capacity - wilting_point = {fc - wp:g}')
    out['available_water_vwc'] = round(fc - wp, 6) if aw is None else aw
    out['infiltration_rate_mm_h'] = _num(row, 'infiltration_rate_mm_h', 0, 5000, 'mm/h', lo_open=True)
    out['drainage_notes'] = _text(row, 'drainage_notes', max_len=2000) or ''
    out['notes'] = _text(row, 'notes', max_len=2000) or ''
    return out


CALIBRATION_MODELS = ('linear',)


def validate_calibration(row):
    out = {'soil': _text(row, 'soil', required=True, max_len=80)}
    model = _text(row, 'model', required=True, max_len=20)
    if model not in CALIBRATION_MODELS:
        raise RowError(f'model must be one of {", ".join(CALIBRATION_MODELS)}')
    out['model'] = model
    out['vwc_a'] = _vwc(row, 'vwc_a', required=True)
    out['pct_a'] = _num(row, 'pct_a', 0, 100, 'sensor %', required=True)
    out['vwc_b'] = _vwc(row, 'vwc_b', required=True)
    out['pct_b'] = _num(row, 'pct_b', 0, 100, 'sensor %', required=True)
    if out['vwc_a'] == out['vwc_b'] or out['pct_a'] == out['pct_b']:
        raise RowError('the two calibration points must differ in both vwc and pct')
    out['notes'] = _text(row, 'notes', max_len=2000) or ''
    return out


# kind -> (validator, table, catalog column, catalog table, fields stored, unique key columns)
KINDS = {
    'plant_stages': (validate_plant_stage, 'kb_plant_stages', 'plant', 'plants',
                     ('stage', 'stage_order', 'stage_length_days', 'crop_coefficient', 'root_depth_m', 'allowed_depletion',
                      'moisture_low_vwc', 'moisture_high_vwc', 'temp_min_c', 'temp_max_c', 'waterlogging_sensitivity', 'notes'),
                     ('plant_id', 'stage')),
    'fertigation': (validate_fertigation, 'kb_fertigation', 'plant', 'plants',
                    ('stage', 'nutrient', 'frequency_days', 'strength_value', 'strength_unit', 'ec_min', 'ec_max', 'ph_min',
                     'ph_max', 'notes'),
                    ('plant_id', 'stage', 'nutrient')),
    'soils': (validate_soil, 'kb_soils', 'soil', 'soils',
              ('field_capacity_vwc', 'wilting_point_vwc', 'available_water_vwc', 'infiltration_rate_mm_h', 'drainage_notes',
               'notes'),
              ('soil_id',)),
    'sensor_calibrations': (validate_calibration, 'kb_sensor_calibrations', 'soil', 'soils',
                            ('model', 'vwc_a', 'pct_a', 'vwc_b', 'pct_b', 'notes'), ('soil_id',)),
}

# Columns an import file may have per kind (anything else is an error: catches unit typos like root_depth_cm).
ALLOWED_COLUMNS = {
    'plant_stages': {'plant', 'stage', 'stage_order', 'stage_length_days', 'crop_coefficient', 'root_depth_m', 'allowed_depletion',
                     'moisture_low_vwc', 'moisture_high_vwc', 'temp_min_c', 'temp_max_c', 'waterlogging_sensitivity', 'notes'},
    'fertigation': {'plant', 'stage', 'nutrient', 'frequency_days', 'strength_value', 'strength_unit', 'ec_min', 'ec_max',
                    'ph_min', 'ph_max', 'notes'},
    'soils': {'soil', 'field_capacity_vwc', 'wilting_point_vwc', 'available_water_vwc', 'infiltration_rate_mm_h',
              'drainage_notes', 'notes'},
    'sensor_calibrations': {'soil', 'model', 'vwc_a', 'pct_a', 'vwc_b', 'pct_b', 'notes'},
}
for _k in ALLOWED_COLUMNS:
    ALLOWED_COLUMNS[_k] |= set(PROVENANCE)


def is_example(row):
    """Template rows: any value starting with EXAMPLE or containing a <placeholder>."""
    for v in row.values():
        if isinstance(v, str) and (v.strip().upper().startswith('EXAMPLE') or ('<' in v and '>' in v)):
            return True
    return False


def validate_row(kind, row):
    """-> dict of clean values + provenance. Raises RowError."""
    if kind not in KINDS:
        raise RowError(f'unknown kind {kind!r}')
    if is_example(row):
        raise RowError('EXAMPLE / placeholder row: replace it with real, sourced values (template rows are never imported)')
    unknown = set(row) - ALLOWED_COLUMNS[kind]
    if unknown:
        raise RowError(f'unknown column(s) {", ".join(sorted(unknown))} (check the name and unit suffix)')
    prov = provenance(row)          # source first: a row without a source is rejected whatever else it has
    clean = KINDS[kind][0](row)
    return {**clean, **prov}


def write_rows(db, kind, rows, imported_from=None, now=None):
    """Insert or replace validated-clean rows (output of validate_row). Creates missing plant / soil catalog names
    (name only). A row replaces the stored row with the same key AND status: importing a draft never removes a
    validated row. Returns a list of (action, label)."""
    now = time.time() if now is None else now
    _, table, cat_key, cat_table, fields, key_cols = KINDS[kind]
    done = []
    for r in rows:
        name = r[cat_key]
        found = db.execute(f'SELECT id FROM {cat_table} WHERE name=?', (name,)).fetchone()
        if found is None:
            cur = db.execute(f'INSERT INTO {cat_table}(name,notes) VALUES(?,?)', (name, 'Added by the knowledge-base import'))
            cat_id = cur.lastrowid
            done.append(('catalog', f'{cat_table}: added name {name!r}'))
        else:
            cat_id = found[0]
        values = {f'{cat_key}_id': cat_id, **{f: r[f] for f in fields}, **{p: r[p] for p in PROVENANCE},
                  'status': r['status'], 'imported_at': now, 'imported_from': imported_from}
        where = ' AND '.join(f'{c}=?' for c in key_cols) + ' AND status=?'
        key_vals = [values[c] for c in key_cols] + [r['status']]
        existed = db.execute(f'SELECT 1 FROM {table} WHERE {where}', key_vals).fetchone()
        db.execute(f'DELETE FROM {table} WHERE {where}', key_vals)
        cols = ','.join(values)
        db.execute(f'INSERT INTO {table}({cols}) VALUES({",".join("?" * len(values))})', tuple(values.values()))
        label = ' / '.join(str(r[k]) for k in (cat_key, 'stage', 'nutrient') if k in r)
        done.append(('replaced' if existed else 'added', f'{kind}: {label} ({r["status"]})'))
    return done


# ------------------------------------------------------------------------------------- queries
# Only status='validated' rows: drafts never reach the engine.

def _one(db, sql, args):
    r = db.execute(sql, args).fetchone()
    return None if r is None else dict(r)


def validated_stage(db, plant_id, stage):
    return _one(db, "SELECT * FROM kb_plant_stages WHERE plant_id=? AND stage=? AND status='validated'", (plant_id, stage))


def validated_soil(db, soil_id):
    return _one(db, "SELECT * FROM kb_soils WHERE soil_id=? AND status='validated'", (soil_id,))


def validated_calibration(db, soil_id):
    return _one(db, "SELECT * FROM kb_sensor_calibrations WHERE soil_id=? AND status='validated'", (soil_id,))


def validated_fertigation(db, plant_id, stage):
    return [dict(r) for r in db.execute(
        "SELECT * FROM kb_fertigation WHERE plant_id=? AND stage=? AND status='validated' ORDER BY nutrient", (plant_id, stage))]


def source_ref(table, row):
    """What the API shows for a row it used."""
    return {'table': table, 'id': row['id'], 'source': row['source'], 'source_url': row['source_url'],
            'validated_by': row['validated_by'], 'validated_at': row['validated_at'], 'status': row['status']}
