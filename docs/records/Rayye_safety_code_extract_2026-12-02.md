# Rayye - safety-critical code and test counts (verbatim from main)

Extracted 2026-12-02 from the working tree of `D:\Me\Uni\Senior Project\Rayye`. Code blocks are copied by line range, not retyped.

## Test counts

| Suite | Count | Source |
|---|---|---|
| Edge `check_main` | 41/41 | re-run 2026-12-02 |
| Edge `check_cloud` | 25/25 | re-run 2026-12-02 |
| Edge `check_ble` | 18/18 | re-run 2026-12-02 |
| Edge `check_service` | 6/6 | re-run 2026-12-02 |
| Mega firmware host test | 80/80 | docs/STATUS.md (not re-run) |
| Mega `bench_test.py` on real hardware | 34/34 | docs/STATUS.md (not re-run) |

Note: docs/STATUS.md still says check_main 38/38 and check_service 5/5; those are out of date.

## 1. Pi interlock check (valid tank-to-zone path before a pump runs)

### violations() and check_switch_on()
`edge/edge/interlocks.py`, lines 29-57

```python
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
```

Called from `reconcile()` in `edge/edge/main.py`, line 450: `if on and check_switch_on(self.link.state, self.mv1.state == "open", name): continue`

## 2. Ordered shutdown (pumps off, 1 s, valves, master)

### a) Pi-side ordering in reconcile()
`edge/edge/main.py`, lines 434-442

```python
        def order(item):
            name, on = item
            pump = name in PUMPS
            return (0 if not on and pump else 1 if not on else 2 if not pump else 3)
        for name, on in sorted(self.wanted.items(), key=order):
            if self.link.state[name] == on:
                continue
            if not on and name not in PUMPS and not self.link.valves_may_close():
                continue                   # pumps first, then 1 s, then valves
```

### b) 1 s run-down gate
`edge/edge/mega_link.py`, lines 365-368

```python
    def valves_may_close(self):
        """Pi's own sequencing (section 6.9): every pump OFF for >= 1 s."""
        return (not any(self.state[p] for p in PUMPS)
                and self.clock.now() - self.pumps_off_at >= PUMP_RUNDOWN_S)
```

Constant, `edge/edge/mega_link.py` line 39:
```python
PUMP_RUNDOWN_S = 1.0       # pumps OFF -> wait this long -> valves OFF (both sides use it)
```

### c) Pi 'stopping' phase (end of a run)
`edge/edge/main.py`, lines 869-882

```python
        elif self.phase == "stopping":
            # Pi ends the run itself: ALL pumps OFF first; the valves go OFF only once
            # every pump has been OFF for 1 s (reconcile enforces it via valves_may_close).
            z = self.zones.get(self.zone)
            for p in PUMPS:
                self.wanted[p] = False
            pumps_off = not self.link.ready or not any(self.link.state[p] for p in PUMPS)
            if pumps_off:
                path = (z.valve, SOURCE_VALVES[self.source])
                for v in path:
                    self.wanted[v] = False
                valves_off = not self.link.ready or not any(self.link.state[v] for v in path)
                if valves_off:
                    self.mv1.request("closed")
```

### d) Mega-side safe shutdown
`firmware/mega/rayye_mega/rayye_mega.ino`, lines 102-121

```cpp
// Step 2 of a safe shutdown, called from loop(): once every pump has been OFF
// for PUMP_RUNDOWN_MS, close the valves (setOutput then drops the master).
void serviceShutdown() {
  if (!stopping) return;
  if (anyOutputOn()) {
    if (pumpStopSeen && millis() - lastPumpOffMs < PUMP_RUNDOWN_MS) return;
    for (uint8_t i = 0; i < OUTPUT_COUNT; i++) setOutput(i, false);
  }
  stopping = false;
}

// Step 1 of a safe shutdown: pumps OFF now; valves follow in serviceShutdown().
// If no pump ran in the last PUMP_RUNDOWN_MS the valves close straight away.
// Does not touch the max-ON latches: only the Pi may clear them (ALLOFF).
void startSafeShutdown() {
  for (uint8_t i = 0; i < OUTPUT_COUNT; i++)
    if (OUTPUTS[i].isPump) setOutput(i, false);
  stopping = true;
  serviceShutdown();
}
```

### e) Mega setOutput (master drops last)
`firmware/mega/rayye_mega/rayye_mega.ino`, lines 81-99

```cpp
void setOutput(uint8_t i, bool on) {
  if (on) {
    if (outputOn[i]) return;               // already ON: keep the original start time
    if (MASTER_ENABLED && !masterOn) {     // supply first, then the load
      writeMaster(true);
      delay(MASTER_SETTLE_MS);
    }
    digitalWrite(OUTPUTS[i].pin, levelFor(true, OUTPUTS[i].activeLow));
    outputOn[i] = true;
    outputOnSince[i] = millis();
  } else {
    if (outputOn[i] && OUTPUTS[i].isPump) {  // start of the pump run-down
      lastPumpOffMs = millis();
      pumpStopSeen = true;
    }
    digitalWrite(OUTPUTS[i].pin, levelFor(false, OUTPUTS[i].activeLow));
    outputOn[i] = false;
    if (!anyOutputOn()) writeMaster(false); // load off first, then the supply
  }
```

## 3. Backend command-queue expiry (120 s)

### expire_commands()
`backend/app/control.py`, lines 52-54

```python
def expire_commands(now):
    with core.conn() as db:
        db.execute("UPDATE commands SET status='expired' WHERE status IN ('queued','delivered') AND expires_at<=?", (now,))
```

Default TTL (`backend/app/control.py` line 144; per-command, 10-600 s allowed):
```python
    ttl_s: int = Field(default=120, ge=10, le=600)
```
Expiry set when queued (line 173):
```python
        cur = db.execute(
            'INSERT INTO commands(device_id,type,args,status,requested_by,created_at,expires_at) VALUES(?,?,?,?,?,?,?)',
            (body.device_id, body.type, json.dumps(body.args), 'queued', who, now, now + body.ttl_s))
```

## 4. rayye_mega.ino

### Reset-cause capture (disables watchdog at once)
`firmware/mega/rayye_mega/rayye_mega.ino`, lines 21-35

```cpp
// ---------------------------------------------------------------------------
// Reset cause: captured before the Arduino core starts, then cleared, and the
// hardware watchdog is disabled straight away so a watchdog reset cannot loop.
// ---------------------------------------------------------------------------
#ifdef __AVR__
uint8_t resetFlags __attribute__((section(".noinit")));
void captureResetFlags() __attribute__((naked, used, section(".init3")));
#else
uint8_t resetFlags;                 // host test build (firmware/mega/host_test)
#endif
void captureResetFlags() {
  resetFlags = MCUSR;
  MCUSR = 0;
  wdt_disable();
}
```

### Boot setup()
`firmware/mega/rayye_mega/rayye_mega.ino`, lines 362-394

```cpp
void setup() {
  // 1. Outputs OFF before they become outputs (no glitch on the relay inputs).
  for (uint8_t i = 0; i < OUTPUT_COUNT; i++) {
    digitalWrite(OUTPUTS[i].pin, levelFor(false, OUTPUTS[i].activeLow));
    pinMode(OUTPUTS[i].pin, OUTPUT);
    outputOn[i] = false;
    outputOnSince[i] = 0;
    maxOnLatched[i] = false;
  }
  if (MASTER_ENABLED) {
    digitalWrite(MASTER_PIN, levelFor(false, MASTER_ACTIVE_LOW));
    pinMode(MASTER_PIN, OUTPUT);
  }
  allOffNow();

  pinMode(STATUS_LED_PIN, OUTPUT);

  if (FLOW_ENABLED) {
    pinMode(FLOW_PIN, INPUT_PULLUP);
    attachInterrupt(digitalPinToInterrupt(FLOW_PIN), onFlowPulse, FALLING);
  }

  Serial.begin(SERIAL_BAUD);

  if (HW_WATCHDOG_ENABLED) wdt_enable(WDTO_2S);

  // Announce boot so the Pi knows the Mega (re)started and every output is OFF.
  Serial.print(F("EVT BOOT "));
  printResetReason();
  Serial.println(F(" FW=" FIRMWARE_VERSION " PROTO=" PROTOCOL_VERSION));

  lastValidCmdMs = millis();
}
```

### loop()
`firmware/mega/rayye_mega/rayye_mega.ino`, lines 396-403

```cpp
void loop() {
  if (HW_WATCHDOG_ENABLED) wdt_reset();
  pollSerial();
  checkLinkWatchdog();
  checkMaxOnTime();
  serviceShutdown();
  updateStatusLed();
}
```

### Link-watchdog check
`firmware/mega/rayye_mega/rayye_mega.ino`, lines 327-335

```cpp
void checkLinkWatchdog() {
  if (linkState != LINK_OK) return;        // nothing to protect before the first command
  if (millis() - lastValidCmdMs > LINK_TIMEOUT_MS) {
    startSafeShutdown();
    linkState = LINK_LOST;
    if (linkTrips < 0xFFFF) linkTrips++;
    Serial.println(F("EVT WATCHDOG ALLOFF"));
  }
}
```

### SET guard
`firmware/mega/rayye_mega/rayye_mega.ino`, lines 246-263

```cpp
  } else if (strcasecmp(cmd, "SET") == 0) {
    if (!arg1 || !arg2 || rest) { sendNak(id, "BADARGS"); return; }
    int8_t idx = findOutput(arg1);
    if (idx < 0) { sendNak(id, "BADOUT"); return; }
    bool on;
    if (strcmp(arg2, "1") == 0)      on = true;
    else if (strcmp(arg2, "0") == 0) on = false;
    else { sendNak(id, "BADVAL"); return; }
    feedLinkWatchdog();                    // well-formed: the Pi is alive
    if (on && maxOnLatched[idx]) { sendNak(id, "MAXON"); return; }
    if (on && stopping)          { sendNak(id, "BUSY");  return; }
    if (!on) maxOnLatched[idx] = false;    // SET x 0 = the Pi has seen the cap
    setOutput(idx, on);
    sendAckStart(id);
    Serial.print(' ');
    Serial.print(OUTPUTS[idx].name);
    Serial.print('=');
    Serial.println(on ? '1' : '0');
```

Observation: the SET guard checks only the max-ON latch and the `stopping` state. It has no SV1/SV2 or P1-path check, so that interlock exists only on the Pi (`interlocks.py`).
