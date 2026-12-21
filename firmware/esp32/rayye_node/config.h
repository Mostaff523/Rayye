// Rayye ESP32 sensor node - build configuration.
//
// One sketch for all 4 boards. Pick the board's identity with build flags:
//
//   arduino-cli compile --fqbn esp32:esp32:esp32
//     --build-property "compiler.cpp.extra_flags=-DRAYYE_ROLE=ROLE_SOIL -DRAYYE_NODE=1"
//     firmware/esp32/rayye_node                     (one command, shown on 3 lines)
//
//   esp32-1  Zone 1 soil   -DRAYYE_ROLE=ROLE_SOIL  -DRAYYE_NODE=1
//   esp32-2  Zone 2 soil   -DRAYYE_ROLE=ROLE_SOIL  -DRAYYE_NODE=2
//   esp32-3  tanks         -DRAYYE_ROLE=ROLE_TANKS -DRAYYE_NODE=3
//   ESP-4 (spare): flash it with the role AND node number of the board it replaces,
//   so the Pi needs no config change.
//
// In the Arduino IDE (no build flags): edit the two #define defaults below.
#pragma once

#define ROLE_SOIL  1
#define ROLE_TANKS 2

#ifndef RAYYE_ROLE
#define RAYYE_ROLE ROLE_SOIL
#endif
#ifndef RAYYE_NODE
#define RAYYE_NODE 1
#endif

#if RAYYE_ROLE != ROLE_SOIL && RAYYE_ROLE != ROLE_TANKS
#error "RAYYE_ROLE must be ROLE_SOIL or ROLE_TANKS"
#endif
#if RAYYE_NODE < 1 || RAYYE_NODE > 9
#error "RAYYE_NODE must be 1..9 (name esp32-<N>)"
#endif

#define FW_VERSION "0.1.0"
// Needs the esp32 Arduino core >= 4.0 (new BLE library: <BLE.h>, BLE.begin()); built with 4.0.0.

// ---------------------------------------------------------------- BLE advert
// Manufacturer-specific data, company id 0xFFFF (Bluetooth SIG "no company / testing").
// Payload after the company id, little-endian - must match edge/edge/ble_protocol.py:
//   [0]    format version (1)
//   [1]    role (1 = soil, 2 = tanks)
//   [2]    node number (esp32-<N>)
//   [3..6] sequence counter, uint32, +1 per new reading set, restarts at 0 on boot
//   [7..8] channel A, uint16  (soil: raw ADC 0-4095 | tanks: water tank distance, mm)
//   [9..10] channel B, uint16 (soil: raw ADC 0-4095 | tanks: fert tank distance, mm)
//   0xFFFF in a channel = no valid reading (sensor missing / no echo).
#define ADV_COMPANY_ID   0xFFFF
#define ADV_FORMAT       1
#define CHANNEL_INVALID  0xFFFF
#define ADV_INTERVAL_MIN_MS 100
#define ADV_INTERVAL_MAX_MS 200

// How often a new reading set is taken and advertised.
#define SAMPLE_PERIOD_MS 2000

// ---------------------------------------------------------------- soil (ROLE_SOIL)
// Capacitive soil sensors on ADC1 only (ADC2 is unusable while the radio is on).
#define SOIL_PIN_A      36        // SM<n>A  (VP, ADC1_CH0, input-only)
#define SOIL_PIN_B      33        // SM<n>B  (ADC1_CH5)
#define SOIL_SAMPLES    16        // averaged per reading
// A raw reading at the rails means a disconnected / shorted sensor -> sent as invalid.
#define SOIL_RAW_MIN_VALID 50
#define SOIL_RAW_MAX_VALID 4050

// ---------------------------------------------------------------- tanks (ROLE_TANKS)
// JSN-SR04T-style waterproof ultrasonic sensors, powered from 5 V.
// ECHO is a 5 V signal: it goes through a divider (e.g. 10k top / 20k bottom) to the pin.
#define TANK_WATER_TRIG 25
#define TANK_WATER_ECHO 34        // input-only pin, through the divider
#define TANK_FERT_TRIG  26
#define TANK_FERT_ECHO  35        // input-only pin, through the divider
#define TANK_TRIG_US    20        // trigger pulse width (JSN-SR04T needs >= 10 us)
#define TANK_ECHO_TIMEOUT_US 30000UL   // ~5 m round trip; no echo -> invalid
#define TANK_PINGS      5         // median of N pings per reading
#define TANK_PING_GAP_MS 60       // let echoes die out between pings
#define TANK_MIN_MM     200       // closer than the blind zone = not trusted -> invalid
#define TANK_MAX_MM     4500
