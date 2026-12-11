# Knowledge base for the advisory recommendation engine

The recommendation engine (`GET /zones/{id}/recommendation`, see `docs/ARCHITECTURE.md`, "Recommendation (advisory)")
compares a zone's readings with **validated** plant and soil knowledge. This folder holds the import **templates** only.
There are no real values in the repo: an agricultural expert supplies and validates them.

Nothing here can change watering: the knowledge lives in its own tables (`kb_*`), separate from `zones.low/high` and
`plant_stages` (the thresholds the Pi uses). Applying a recommendation is a person's decision via `PUT /zones/{id}/thresholds`.

## Import

```powershell
cd backend
python tools/import_knowledge_base.py --kind soils --file my_soils.csv --db rayye.db --dry-run   # check only
python tools/import_knowledge_base.py --kind soils --file my_soils.csv --db rayye.db             # write
```

- `--db` defaults to `$RAYYE_DB` (on the VM: inside the container, like `issue_device_token.py`). The API must have run once
  so the database exists.
- **All or nothing:** any bad row -> every error is listed, nothing is written (exit 1).
- A missing plant / soil **name** is added to the catalog (`plants` / `soils`, name only).
- The same key (plant + stage [+ nutrient] or soil) **and** status replaces the stored row. Importing a draft never removes
  a validated row.

## Provenance (every kind, every row)

| column | required | meaning |
|---|---|---|
| `source` | **yes** | where the values come from (publication, lab report, expert note). A row without it is rejected. |
| `source_url` | no | `http(s)://…` or `doi:…` |
| `validated_by` | no | the expert who checked the row |
| `validated_at` | with `validated_by` | ISO date, e.g. `2026-12-11` (the day they validated it, not the import day) |

`validated_by` + `validated_at` -> status **validated**; neither -> status **draft**. Only one of them -> error.
**The engine ignores drafts.** To promote a draft, import the same row again with both columns filled.

## Template rows are refused

Each template has **one row marked EXAMPLE** with `<placeholders>` instead of numbers. The tool refuses any row with a value
that starts with `EXAMPLE` or contains a `<…>` placeholder, so copy the header, delete the example row and add real rows.
(Consequence: do not use `<` and `>` together in notes.)

## Kinds, columns and units

Volumetric water content (VWC) is always a **fraction m3/m3** (`0.30`, never `30`; a value above 1 is rejected with that hint).
Unknown columns are rejected (catches unit typos like `root_depth_cm`). Empty cell = not given.

### `plant_stages` (one row per plant + stage)
| column | unit / allowed | notes |
|---|---|---|
| `plant`, `stage` | text | stage name must match the zone's `growth_stage` (e.g. `vegetative`) |
| `stage_order` | integer 0-100 | display order |
| `stage_length_days` | days, > 0 | |
| `crop_coefficient` | Kc, > 0 to 2.5 | |
| `root_depth_m` | m, > 0 to 5 | |
| `allowed_depletion` | fraction of available water, 0 < p < 1 | **needed for the recommended band** |
| `moisture_low_vwc`, `moisture_high_vwc` | m3/m3, together, low < high | expert's preferred range; compared with the computed band |
| `temp_min_c`, `temp_max_c` | degC, together, min < max | |
| `waterlogging_sensitivity` | `low` / `medium` / `high` | |
| `notes` | text | |

### `fertigation` (one row per plant + stage + nutrient)
| column | unit / allowed |
|---|---|
| `plant`, `stage`, `nutrient` | text |
| `frequency_days` | days between runs, required, > 0 |
| `strength_value` + `strength_unit` | together; unit `g/L`, `mL/L`, `mg/L` or `ppm` |
| `ec_min`, `ec_max` | dS/m, together |
| `ph_min`, `ph_max` | pH 0-14, together |

There is **no fertigation sensor**: EC and pH are mixing guidance only. The "due" estimate is schedule-based (time since the last
recorded fert run vs `frequency_days`).

### `soils` (one row per soil)
| column | unit / allowed |
|---|---|
| `soil` | text |
| `field_capacity_vwc` (FC) | m3/m3, required |
| `wilting_point_vwc` (WP) | m3/m3, required, < FC |
| `available_water_vwc` | m3/m3; empty = FC - WP; if given must equal FC - WP within 0.005 |
| `infiltration_rate_mm_h` | mm/h |
| `drainage_notes`, `notes` | text |

### `sensor_calibrations` (one row per soil)
Maps the soil's volumetric water content to the moisture sensor's percent scale. Without a validated calibration the engine
returns the recommendation in m3/m3 with **"not convertible until calibrated"**; it never guesses one.
| column | unit / allowed |
|---|---|
| `soil` | text |
| `model` | `linear` (the converter is pluggable: `CONVERTERS` in `app/advisor_calc.py`) |
| `vwc_a`, `pct_a`, `vwc_b`, `pct_b` | two measured points: m3/m3 and sensor % (0-100); they must differ |

## JSON

Same columns as objects: `{"kind": "soils", "rows": [{...}, {...}]}` (or a plain list plus `--kind`). Numbers may be JSON numbers
or strings. See `templates/plant_stages.json`.
