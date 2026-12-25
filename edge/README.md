# Rayye edge controller (Raspberry Pi)

The Pi is the decision-maker: it reads the ESP32 soil nodes, decides when to water,
drives the Arduino Mega relays over USB serial, and reports to the cloud backend.

Code is copied here from the Pi (`~/rayye`), excluding `.venv`, `data`, `logs`,
`.env`, `.alpha_token`, backups and caches.

## Layout
This folder mirrors `~/rayye` on the Pi, so imports and commands are identical:

```
edge/                 <- = ~/rayye on the Pi
  edge/               <- Python package (python -m edge.main)
    main.py           <- decision-maker (python -m edge.main)
    mega_link.py      <- Pi <-> Mega serial client (docs/SERIAL_PROTOCOL.md)
    interlocks.py     <- hydraulic layout + hard interlocks (pure functions)
    mega_sim.py       <- SIMULATION_MODE: Python Mega + plant model (2 tanks, 2 zones)
    soil_sleep.py     <- rules for the deep-sleeping soil node (opt-in, NOT used by edge.main yet)
    soil_sim.py       <- simulation of that node (python -m edge.soil_sim)
  tests/              <- python -m tests.check_*
  requirements.txt
```
Deploy = copy this folder's contents to `~/rayye` (never overwrite `.env`, `.alpha_token`, `data/`).

## Run the decision-maker (SIMULATION_MODE)
```
python -m edge.main --duration 60                 # Python Mega + simulated soil (x30 speed)
python -m edge.main --scenario noflow             # also: reboot stall mute tankempty interlock rain
python -m edge.main --source fert                 # SV2 feeds P1 (also: --source schedule --fert-hours 6,18)
python -m edge.main --mega-sim path/to/mega_sim   # real firmware (0.4.0, PROTO=2) compiled for the PC
python -m edge.main --port COM5                   # real Mega, simulated sensors, no-flow check ON
python -m edge.main --port COM5 --bench           # DRY bench test (LEDs / no water): no-flow check OFF
python -m tests.check_main                        # offline checks, virtual time
python -m tests.check_cloud                       # offline checks: command poller, telemetry uploader, config poller
```
Events and telemetry go to `data/sim.db`. A lockout is cleared with `--reset-lockout`
(simulation runs clear it automatically). `pip install -r requirements.txt` installs pyserial
(`--port`) and bleak (`--sensors ble`).

**Water path:** SV1 or SV2 -> P1 -> flow meter -> SV3 / SV4. The motorised valve MV1 was removed on
2026-12-24: it is left unpowered in the open position and the edge neither drives nor reports it.

**No-flow (dry-pump) check:** ON by default with a real Mega. If P1 is on and the flow meter shows
< 0.5 L/min 8 s after pump start, the controller locks out. Without water or without a wired flow
meter this always trips, so dry bench tests need `--bench` (logged as a warning at every start).
Never use `--bench` with water in the system. (`--mega-sim` has no flow model, so it is off there too.)

## Actuator behaviour simulation
The real controller on random soil and tank values (lost and stuck sensors, app commands), in fast virtual time:
```
python -m edge.behaviour_sim                              # timeline + checks over 100 seeds + bench table
python -m edge.behaviour_sim --seed 42 --part timeline    # repeat one run (the seed is always printed)
python -m edge.behaviour_sim --part table                 # what to expect on the real hardware
python -m tests.check_behaviour                           # proves the checks notice a broken controller
```
No hardware, network or database file.

**Stop hold:** a cloud `stop_all` also blocks automatic watering in every zone and the automatic refill for 15 min (`Settings.stop_hold_s`), kept
across a restart; pressing Stop again starts it again. App commands still work. The journal shows "Stop hold started / ended".

## Sleeping soil node (simulation only)
Decided 2026-12-24: the soil ESP32 will deep sleep and wake every 5 minutes. No firmware or live code does
this yet; `edge/soil_sleep.py` holds the Pi's rules and `edge/soil_sim.py` tries them in fast virtual time:
```
python -m edge.soil_sim                  # all 11 cases: timeline + PASS/FAIL (about 27 simulated hours)
python -m edge.soil_sim --case request   # one case; --list shows the names
python -m edge.soil_sim --quiet          # results only
python -m tests.check_soil_sleep         # the same cases + unit checks
```
- **Real code:** controller, interlocks, Mega link, BLE decoding, tank rules, stay-awake rules. **Simulated:**
  the node, the radio, the Mega and the plant. So it proves the logic, not the radio or the battery.
- **Isolated:** cloud address and token are blanked, the database is in memory, and network connections,
  database files, serial and BLE are refused by the process itself. On the Pi run it from its own folder
  (`~/rayye-sim`), never by copying over `~/rayye`.
- **Timeline:** starts at 06:00:00. A wake where nothing happens is one line; anything else is one line per event.
- **Limits while watering (2026-12-24):** soil and the tank in use must have a reading at most 15 s old, else the
  pump stops (idle: 660 s and 60 s). A run starts only on readings at most 10 s old. The live controller still uses 60 s.
- **Packet loss:** the `packets` case drops 30 % of all single packets (assumed, not measured). Each reading is sent about
  10 times in 2 s, so the oldest reading stays near 3 s.
- **Assumed numbers** (`SimSoilNode`, `SleepSettings`): 0.5 s from wake to first reading, 3 s listening, 0.3 s radio
  delay, "stay awake" valid 30 s and repeated every 0.5 s, node's own limit 30 min, sleep timer 1 % slow (5 % tested).
