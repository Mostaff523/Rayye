// Rayye – Arduino Mega relay driver
//
// The Mega only executes. The Raspberry Pi decides (docs/DECISIONS.md).
//   * Every command from the Pi carries an ID and gets ACK <id> or NAK <id>.
//   * All outputs are OFF at boot.
//   * Communication watchdog: Pi silent for LINK_TIMEOUT_MS -> safe shutdown.
//   * Hardware watchdog: main loop hangs -> Mega resets -> everything OFF.
//   * Per-output hard cap on continuous ON time (last-resort safety net): any
//     output reaching it -> safe shutdown, and that output is latched OFF
//     until the Pi sends SET <out> 0 or ALLOFF.
//   * Safe shutdown (ALLOFF, link watchdog, max-ON): pumps OFF first, valves
//     PUMP_RUNDOWN_MS after the last pump stopped, then the master relay.
//   * Zone interlock: P1 can only be ON while SV3 or SV4 is ON. SET P1 1 with
//     both OFF -> NAK NOZONE; SET <last zone valve> 0 -> P1 OFF first.
//
// Protocol: docs/SERIAL_PROTOCOL.md (the contract with edge/). Wiring: config.h.
// Built on firmware/mega/mega_watchdog_reference.ino.

#include <avr/wdt.h>
#include <string.h>
#include "config.h"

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

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
enum LinkState { LINK_WAIT, LINK_OK, LINK_LOST };

bool          outputOn[OUTPUT_COUNT];
unsigned long outputOnSince[OUTPUT_COUNT];
bool          maxOnLatched[OUTPUT_COUNT];  // hit the max-ON cap; refuses SET 1 until cleared
bool          masterOn = false;

// Safe shutdown in progress: pumps are OFF, valves close once the pumps have
// run down. While set, SET <out> 1 is refused with NAK BUSY.
bool          stopping = false;
bool          pumpStopSeen = false;  // a pump has gone OFF since boot
unsigned long lastPumpOffMs = 0;     // when the last pump went OFF

LinkState     linkState = LINK_WAIT;
unsigned long lastValidCmdMs = 0;
uint16_t      linkTrips = 0;       // link watchdog trips since boot (saturates)

volatile uint32_t flowPulses = 0;

char    lineBuf[MAX_LINE_LEN + 1];
uint8_t lineLen = 0;
bool    lineOverflow = false;

// ---------------------------------------------------------------------------
// Output helpers
// ---------------------------------------------------------------------------
static inline uint8_t levelFor(bool on, bool activeLow) {
  return (on != activeLow) ? HIGH : LOW;
}

void writeMaster(bool on) {
  if (!MASTER_ENABLED) return;
  digitalWrite(MASTER_PIN, levelFor(on, MASTER_ACTIVE_LOW));
  masterOn = on;
}

bool anyOutputOn() {
  for (uint8_t i = 0; i < OUTPUT_COUNT; i++) if (outputOn[i]) return true;
  return false;
}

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
}

// Zone interlock: is any zone valve ON, other than output `except` (-1 = none)?
bool zoneOpen(int8_t except) {
  for (uint8_t i = 0; i < OUTPUT_COUNT; i++)
    if (OUTPUTS[i].isZoneValve && outputOn[i] && (int8_t)i != except) return true;
  return false;
}

// Zone interlock: zone valve `idx` is about to go OFF by a SET. If it is the last
// one open, switch OFF every output that needs a zone (P1) first and report it.
// Safe shutdowns do not come through here: they stop the pumps themselves.
void stopPumpsBeforeLastZone(int8_t idx) {
  if (!OUTPUTS[idx].isZoneValve || zoneOpen(idx)) return;
  for (uint8_t i = 0; i < OUTPUT_COUNT; i++) {
    if (!OUTPUTS[i].needsZone || !outputOn[i]) continue;
    setOutput(i, false);
    Serial.print(F("EVT NOZONE "));
    Serial.println(OUTPUTS[i].name);
  }
}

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

// Boot only: everything OFF at once (nothing can be running yet).
void allOffNow() {
  for (uint8_t i = 0; i < OUTPUT_COUNT; i++) {
    digitalWrite(OUTPUTS[i].pin, levelFor(false, OUTPUTS[i].activeLow));
    outputOn[i] = false;
  }
  writeMaster(false);
  stopping = false;
}

void clearAllLatches() {
  for (uint8_t i = 0; i < OUTPUT_COUNT; i++) maxOnLatched[i] = false;
}

int8_t findOutput(const char *name) {
  for (uint8_t i = 0; i < OUTPUT_COUNT; i++)
    if (strcasecmp(name, OUTPUTS[i].name) == 0) return i;
  return -1;
}

void onFlowPulse() { flowPulses++; }

uint32_t readFlowPulses() {
  noInterrupts();
  uint32_t n = flowPulses;
  interrupts();
  return n;
}

// ---------------------------------------------------------------------------
// Replies
// ---------------------------------------------------------------------------
void sendNak(const char *id, const char *reason) {
  Serial.print(F("NAK "));
  Serial.print(id ? id : "-");
  Serial.print(' ');
  Serial.println(reason);
}

void sendAckStart(const char *id) {
  Serial.print(F("ACK "));
  Serial.print(id);
}

void printStatusFields() {
  for (uint8_t i = 0; i < OUTPUT_COUNT; i++) {
    Serial.print(' ');
    Serial.print(OUTPUTS[i].name);
    Serial.print('=');
    Serial.print(outputOn[i] ? '1' : '0');
  }
  if (MASTER_ENABLED) {
    Serial.print(F(" MASTER="));
    Serial.print(masterOn ? '1' : '0');
  }
  // Link watchdog trips since boot. (A LINK= field would always read OK here,
  // because this very command just fed the watchdog.) The Pi compares TRIPS
  // between STATUS replies to catch a trip whose EVT line it missed.
  Serial.print(F(" TRIPS="));
  Serial.print((unsigned int)linkTrips);
  // Latched outputs as a comma list, "-" when none (one token, no spaces).
  Serial.print(F(" MAXON="));
  bool any = false;
  for (uint8_t i = 0; i < OUTPUT_COUNT; i++) {
    if (!maxOnLatched[i]) continue;
    if (any) Serial.print(',');
    Serial.print(OUTPUTS[i].name);
    any = true;
  }
  if (!any) Serial.print('-');
  // 1 while a safe shutdown is waiting for the pumps to run down.
  Serial.print(F(" STOPPING="));
  Serial.print(stopping ? '1' : '0');
  if (FLOW_ENABLED) {
    Serial.print(F(" FLOW="));
    Serial.print(readFlowPulses());
  }
  Serial.print(F(" UP="));
  Serial.print(millis());
}

void printResetReason() {
  if (resetFlags & _BV(WDRF))       Serial.print(F("WDT"));
  else if (resetFlags & _BV(BORF))  Serial.print(F("BROWNOUT"));
  else if (resetFlags & _BV(EXTRF)) Serial.print(F("RESET"));
  else if (resetFlags & _BV(PORF))  Serial.print(F("POWERON"));
  else                              Serial.print(F("UNKNOWN"));
}

// ---------------------------------------------------------------------------
// Command handling
// ---------------------------------------------------------------------------
bool validId(const char *id) {
  size_t n = strlen(id);
  if (n == 0 || n > 16) return false;
  for (size_t k = 0; k < n; k++) {
    char c = id[k];
    if (!(isalnum((unsigned char)c) || c == '-' || c == '_')) return false;
  }
  return true;
}

// Called for every command that parsed and was accepted: the Pi is alive.
void feedLinkWatchdog() {
  lastValidCmdMs = millis();
  linkState = LINK_OK;
}

void handleLine(char *line) {
  char *cmd  = strtok(line, " \t");
  if (!cmd) return;                                  // blank line: ignore
  char *id   = strtok(NULL, " \t");
  char *arg1 = strtok(NULL, " \t");
  char *arg2 = strtok(NULL, " \t");
  char *rest = strtok(NULL, " \t");

  if (!id || !validId(id)) { sendNak(NULL, "BADID"); return; }

  if (strcasecmp(cmd, "PING") == 0) {
    if (arg1) { sendNak(id, "BADARGS"); return; }
    feedLinkWatchdog();
    sendAckStart(id); Serial.println(F(" PONG"));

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
    if (on && OUTPUTS[idx].needsZone && !zoneOpen(-1)) { sendNak(id, "NOZONE"); return; }
    if (!on) {
      maxOnLatched[idx] = false;           // SET x 0 = the Pi has seen the cap
      stopPumpsBeforeLastZone(idx);
    }
    setOutput(idx, on);
    sendAckStart(id);
    Serial.print(' ');
    Serial.print(OUTPUTS[idx].name);
    Serial.print('=');
    Serial.println(on ? '1' : '0');

  } else if (strcasecmp(cmd, "ALLOFF") == 0) {
    if (arg1) { sendNak(id, "BADARGS"); return; }
    feedLinkWatchdog();
    startSafeShutdown();                   // ACK now; valves may close up to 1 s later
    clearAllLatches();
    sendAckStart(id); Serial.println(F(" ALLOFF"));

  } else if (strcasecmp(cmd, "STATUS") == 0) {
    if (arg1) { sendNak(id, "BADARGS"); return; }
    feedLinkWatchdog();
    sendAckStart(id);
    printStatusFields();
    Serial.println();

  } else if (strcasecmp(cmd, "VERSION") == 0) {
    if (arg1) { sendNak(id, "BADARGS"); return; }
    feedLinkWatchdog();
    sendAckStart(id);
    Serial.print(F(" FW=" FIRMWARE_VERSION " PROTO=" PROTOCOL_VERSION " RELAY6="));
    Serial.print(RELAY6_ACTIVE_LOW ? F("ACTIVE_LOW") : F("ACTIVE_HIGH"));
    if (MASTER_ENABLED) {
      Serial.print(F(" MASTER="));
      Serial.print(MASTER_ACTIVE_LOW ? F("ACTIVE_LOW") : F("ACTIVE_HIGH"));
    } else {
      Serial.print(F(" MASTER=NONE"));
    }
    Serial.print(F(" OUTPUTS="));
    for (uint8_t i = 0; i < OUTPUT_COUNT; i++) {
      if (i) Serial.print(',');
      Serial.print(OUTPUTS[i].name);
    }
    Serial.println();

  } else {
    sendNak(id, "BADCMD");
  }
}

void pollSerial() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      if (lineOverflow) {
        sendNak(NULL, "TOOLONG");
      } else {
        lineBuf[lineLen] = '\0';
        handleLine(lineBuf);
      }
      lineLen = 0;
      lineOverflow = false;
    } else if (lineLen < MAX_LINE_LEN) {
      lineBuf[lineLen++] = c;
    } else {
      lineOverflow = true;                 // discard until end of line
    }
  }
}

// ---------------------------------------------------------------------------
// Safety checks
// ---------------------------------------------------------------------------
void checkLinkWatchdog() {
  if (linkState != LINK_OK) return;        // nothing to protect before the first command
  if (millis() - lastValidCmdMs > LINK_TIMEOUT_MS) {
    startSafeShutdown();
    linkState = LINK_LOST;
    if (linkTrips < 0xFFFF) linkTrips++;
    Serial.println(F("EVT WATCHDOG ALLOFF"));
  }
}

// Any output over its cap -> latch it, report it, and shut the whole system
// down in safe order (closing one valve under a running pump is not safe).
void checkMaxOnTime() {
  if (stopping) return;                    // everything is going OFF already
  unsigned long now = millis();
  bool capped = false;
  for (uint8_t i = 0; i < OUTPUT_COUNT; i++) {
    if (outputOn[i] && !maxOnLatched[i] && OUTPUTS[i].maxOnMs > 0 &&
        now - outputOnSince[i] >= OUTPUTS[i].maxOnMs) {
      maxOnLatched[i] = true;
      Serial.print(F("EVT MAXON "));
      Serial.println(OUTPUTS[i].name);
      capped = true;
    }
  }
  if (capped) startSafeShutdown();
}

void updateStatusLed() {
  // OK: 1 Hz slow blink. WAIT/LOST: 5 Hz fast blink.
  unsigned long period = (linkState == LINK_OK) ? 1000 : 200;
  digitalWrite(STATUS_LED_PIN, (millis() % period) < (period / 2) ? HIGH : LOW);
}

// ---------------------------------------------------------------------------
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

void loop() {
  if (HW_WATCHDOG_ENABLED) wdt_reset();
  pollSerial();
  checkLinkWatchdog();
  checkMaxOnTime();
  serviceShutdown();
  updateStatusLed();
}
