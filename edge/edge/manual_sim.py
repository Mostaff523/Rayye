"""Type sensor values by hand and watch what the real controller switches (offline, virtual time).

Run from the edge folder:  python -m edge.manual_sim
No Pi, Mega, sensors, network or database file is used.
"""

import logging

from edge.behaviour_sim import Bench, SOIL, TANKS, ZONES
from edge.soil_sim import lock_down
from edge.mega_link import OUTPUTS

HELP = """
  z1 25          zone 1 soil at 25 % (both sensors); z2 for zone 2
  SM1A 25        one soil sensor only
  water 10       water tank at 10 %;  fert 10  for the fertigation tank
  lose z1        sensor stops reporting (z1, z2, SM1A..., water, fert)
  back z1        sensor reports again
  irrigate 1     app button: water zone 1 for 60 s
  fertigate 2    app button: fertigate zone 2 for 60 s
  refill         app button: refill for 30 s
  stop           app button: Stop
  wait 60        let 60 simulated seconds pass
  help, quit
"""
STEP_S = 10          # simulated seconds that pass after every line


def names(word):
    """The sensors a word stands for: z1, z2, water, fert or one soil sensor."""
    for z in ZONES:
        if word == "z" + z.name:
            return list(z.sensors)
    for s in SOIL + TANKS:
        if word.lower() == s.lower():
            return [s]
    raise ValueError(f"unknown sensor '{word}'")


def new_bench():
    b = Bench([60, 60, 60, 60], [70, 70], bench=True, speed=1.0, dry_rate=0.0)
    b.world.pipe_blocked = True             # no water moves: values stay as typed
    b.world.refill_lpm = 0.0
    b.rng.uniform = lambda low, high: 0.0   # no sensor noise
    b.run(STEP_S)
    b.show = True
    return b


def handle(b, words):
    word = words[0].lower()
    if word == "wait":
        b.run(float(words[1]))
        return
    if word in ("irrigate", "fertigate"):
        b.command("water_zone", zone_id=int(words[1]), source="fert" if word == "fertigate" else "water",
                  duration_s=60)
    elif word == "refill":
        b.command("refill_tank", duration_s=30)
    elif word == "stop":
        b.command("stop_all")
    elif word == "lose":
        for s in names(words[1]):
            b.lost[s] = float("inf")
        print("(a lost sensor counts as missing after 60 s: use 'wait 60')")
    elif word == "back":
        for s in names(words[1]):
            b.lost.pop(s, None)
    else:
        sensors, pct = names(words[0]), float(words[1].rstrip("%"))
        if not 0 <= pct <= 100:
            raise ValueError("use a value from 0 to 100")
        for s in sensors:
            (b.world.tanks if s in TANKS else b.world.moisture)[s] = pct
    b.run(STEP_S)


def main():
    logging.disable(logging.CRITICAL)
    lock_down()
    b = new_bench()
    print(HELP)
    print("Start: all soil 60 %, both tanks 70 %, automatic watering and refill ON.")
    while True:
        try:
            words = input("\nsim> ").split()
        except (EOFError, KeyboardInterrupt):
            break
        if not words:
            continue
        if words[0].lower() in ("quit", "exit"):
            break
        if words[0].lower() == "help":
            print(HELP)
            continue
        try:
            handle(b, words)
        except (ValueError, IndexError) as exc:
            print(f"Not understood ({exc}). Type help.")
            continue
        print(f"{b.at()}  NOW    on: {' '.join(o for o in OUTPUTS if o in b.on) or 'all off'}   |  {b.values()}")


if __name__ == "__main__":
    main()
