// Rayye – Arduino Mega relay driver: configuration
//
// Everything that depends on the physical wiring lives in this file.
// Values marked VERIFY or TODO are not confirmed on the real hardware yet.
// See docs/HARDWARE.md (output map, proposed 2026-11-30).

#ifndef RAYYE_CONFIG_H
#define RAYYE_CONFIG_H

#include <Arduino.h>

#define FIRMWARE_VERSION "0.4.0"
// Serial protocol version (docs/SERIAL_PROTOCOL.md). Bump on any change the Pi
// has to know about; the Pi refuses to drive a Mega with a different PROTO.
#define PROTOCOL_VERSION "2"

// ---------------------------------------------------------------------------
// Relay polarity                                     !!! VERIFY BEFORE WIRING !!!
// ---------------------------------------------------------------------------
// true  = relay energises when the Mega pin is LOW  (typical optocoupled boards)
// false = relay energises when the Mega pin is HIGH
//
// Default: true (active-LOW), as docs/HARDWARE.md expects for the 6-ch board.
// This is NOT yet confirmed by a bench test. To check: power the board, tie one
// IN pin to GND – if that relay clicks, the board is active-LOW.
//
// Why active-LOW is the safer default for these boards: before setup() runs,
// Mega pins float (high impedance), and an optocoupled active-LOW input that is
// left floating stays OFF.
const bool RELAY6_ACTIVE_LOW  = true;   // 6-ch board: SV1–SV4, P1, P2   confirmed active-LOW 2026-12-01
const bool MASTER_ACTIVE_LOW  = true;   // 1-ch master supply-cut relay   VERIFY (TBD in HARDWARE.md)

// ---------------------------------------------------------------------------
// Pin map (docs/HARDWARE.md "Output map", proposed 2026-11-30 – confirm when wired)
// ---------------------------------------------------------------------------
struct OutputDef {
  const char *name;      // name used in the serial protocol
  uint8_t pin;
  bool activeLow;
  unsigned long maxOnMs; // hard cap on continuous ON time, 0 = no cap
  bool isPump;           // pumps stop first in a safe shutdown, valves after
  bool isZoneValve;      // a delivery path for the main pump
  bool needsZone;        // may only be ON while at least one zone valve is ON
};

// Hard caps are a last-resort safety net only; the Pi decides run times.
// TODO: tune once real watering durations are known.
const unsigned long VALVE_MAX_ON_MS = 30UL * 60UL * 1000UL;  // 30 min
const unsigned long PUMP_MAX_ON_MS  = 30UL * 60UL * 1000UL;  // 30 min

const OutputDef OUTPUTS[] = {
  // name   pin  polarity            max on           pump?  zone?  needs zone?
  { "SV1",  22,  RELAY6_ACTIVE_LOW,  VALVE_MAX_ON_MS, false, false, false },  // 6-ch IN1
  { "SV2",  23,  RELAY6_ACTIVE_LOW,  VALVE_MAX_ON_MS, false, false, false },  // 6-ch IN2
  { "SV3",  25,  RELAY6_ACTIVE_LOW,  VALVE_MAX_ON_MS, false, true , false },  // 6-ch IN3
  { "SV4",  24,  RELAY6_ACTIVE_LOW,  VALVE_MAX_ON_MS, false, true , false },  // 6-ch IN4
  { "P1",   26,  RELAY6_ACTIVE_LOW,  PUMP_MAX_ON_MS,  true , false, true  },  // 6-ch IN5
  { "P2",   27,  RELAY6_ACTIVE_LOW,  PUMP_MAX_ON_MS,  true , false, false },  // 6-ch IN6
};

// Safe shutdown order (ALLOFF, link watchdog, max-ON cap): pumps OFF first,
// valves stay open until PUMP_RUNDOWN_MS after the last pump went OFF, so a
// pump never pushes against closed valves. Non-blocking; serial keeps working.
// A hardware-watchdog reset or power loss still drops everything at once.
const unsigned long PUMP_RUNDOWN_MS = 1000;
const uint8_t OUTPUT_COUNT = sizeof(OUTPUTS) / sizeof(OUTPUTS[0]);

// Master actuator-supply cut (1-ch relay, in series with the E-stop).
// The firmware switches it automatically: ON only while at least one output is
// ON, OFF otherwise (including after a watchdog trip). Set to false if the
// master relay is not fitted.
const bool    MASTER_ENABLED = true;
const uint8_t MASTER_PIN     = 28;
// Delay between closing the master relay and switching the first output, so
// the supply is stable before a valve/pump coil is energised.
const unsigned long MASTER_SETTLE_MS = 50;

// MV1 (Tuya motorised valve) is controlled by the Pi over Wi-Fi – not by the Mega.

// Flow meter: pulse input on an interrupt pin. Pulses per litre is TBD,
// so the Mega reports raw pulse counts and the Pi converts to litres.
const bool    FLOW_ENABLED = true;
const uint8_t FLOW_PIN     = 2;    // D2 = INT0   (proposed, confirm when wired)

// Status LED (on-board "L" LED): slow blink = link OK, fast blink = watchdog tripped.
const uint8_t STATUS_LED_PIN = LED_BUILTIN;   // D13

// ---------------------------------------------------------------------------
// Serial link and watchdogs
// ---------------------------------------------------------------------------
const unsigned long SERIAL_BAUD = 115200;
const uint8_t       MAX_LINE_LEN = 64;

// Communication watchdog: if no valid command arrives from the Pi for this
// long, every output and the master relay go OFF. Same value as the reference
// sketch. The Pi should PING at least every 1 s.
const unsigned long LINK_TIMEOUT_MS = 3000;

// Hardware (AVR) watchdog: resets the Mega if the main loop hangs.
// Note: very old Mega 2560 bootloaders loop forever after a watchdog reset.
// Genuine boards sold in recent years are fine. If the board keeps rebooting
// after a hang test, set this to false and reflash the bootloader later.
const bool HW_WATCHDOG_ENABLED = true;

#endif
