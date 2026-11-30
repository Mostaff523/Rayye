"""Hydraulic layout and hard interlocks (docs/HARDWARE.md, confirmed 2026-11-30).

    water tank --SV1--+
                      +--> P1 (main pump) --> MV1 --> flow meter --+--SV3--> Zone 1
    fert. tank --SV2--+                                             +--SV4--> Zone 2

    simulated well --> P2 (submersible, refills the water tank)   [P2 role: assumption]

Pure functions, no I/O: the controller checks every SET ... 1 before sending it and
checks what the Mega reports every tick; the simulator uses the same rules to catch
the controller breaking them.

Further interlocks are TBD - add them to RULES below and to HARDWARE.md.
"""

SOURCE_VALVES = {"water": "SV1", "fert": "SV2"}   # source name -> valve
ZONE_VALVES = ("SV3", "SV4")                       # Zone 1, Zone 2
MAIN_PUMP = "P1"
REFILL_PUMP = "P2"

RULES = (
    "SV1 (water tank) and SV2 (fertigation tank) never open together",
    "P1 runs only with exactly one source valve open (SV1 or SV2)",
    "P1 runs only with MV1 open",
    "P1 runs only with at least one zone valve open (SV3 or SV4)",
)


def violations(state, mv1_open):
    """Every interlock the given output state breaks (empty list = OK).

    state: {"SV1": bool, ..., "P1": bool, "P2": bool}; mv1_open: bool.
    """
    out = []
    sources = [v for v in SOURCE_VALVES.values() if state.get(v)]
    if len(sources) > 1:
        out.append("SV1 and SV2 open together")
    if state.get(MAIN_PUMP):
        if len(sources) != 1:
            out.append(f"P1 on with {len(sources)} source valves open")
        if not mv1_open:
            out.append("P1 on with MV1 not open")
        if not any(state.get(v) for v in ZONE_VALVES):
            out.append("P1 on with no zone valve open")
    return out


def check_switch_on(state, mv1_open, name):
    """Reason why `SET name 1` would break an interlock, or None if it is allowed.

    Only switching ON is checked: switching anything OFF is always allowed (the
    controller turns P1 off first, so closing a valve never leaves P1 deadheaded).
    """
    proposed = dict(state)
    proposed[name] = True
    new = [v for v in violations(proposed, mv1_open) if v not in violations(state, mv1_open)]
    return "; ".join(new) or None
