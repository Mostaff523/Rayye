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
    mv1_tuya.py       <- MV1 driver (simulated placeholder)
  tests/              <- python -m tests.check_*
  requirements.txt
```
Deploy = copy this folder's contents to `~/rayye` (never overwrite `.env`, `.alpha_token`, `data/`).

## Run the decision-maker (SIMULATION_MODE)
```
python -m edge.main --duration 60                 # Python Mega + simulated soil (x30 speed)
python -m edge.main --scenario noflow             # also: reboot stall mute tankempty interlock rain
python -m edge.main --source fert                 # SV2 feeds P1 (also: --source schedule --fert-hours 6,18)
python -m edge.main --mega-sim path/to/mega_sim   # real firmware (0.3.0, PROTO=2) compiled for the PC
python -m edge.main --port COM5                   # real Mega, simulated sensors + MV1, no-flow check ON
python -m edge.main --port COM5 --bench           # DRY bench test (LEDs / no water): no-flow check OFF
python -m tests.check_main                        # offline checks, virtual time
python -m tests.check_cloud                       # 24 offline checks: command poller + telemetry uploader
```
Events and telemetry go to `data/sim.db`. A lockout is cleared with `--reset-lockout`
(simulation runs clear it automatically). `--port` needs `pip install pyserial`.

**No-flow (dry-pump) check:** ON by default with a real Mega. If P1 is on and the flow meter shows
< 0.5 L/min 8 s after pump start, the controller locks out. Without water or without a wired flow
meter this always trips, so dry bench tests need `--bench` (logged as a warning at every start).
Never use `--bench` with water in the system. (`--mega-sim` has no flow model, so it is off there too.)
