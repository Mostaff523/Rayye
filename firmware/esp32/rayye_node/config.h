// Rayye ESP32 sensor node - build configuration.
//
// One sketch for both boards. Pick the board's identity with a build flag:
//
//   arduino-cli compile --fqbn esp32:esp32:esp32:PartitionScheme=min_spiffs --build-property "compiler.cpp.extra_flags=-DRAYYE_NODE=1" --output-dir firmware/esp32/rayye_node/build/node1 firmware/esp32/rayye_node
//
//   (tanks: -DRAYYE_NODE=3 and build/node3.) Since 0.3.0 the partition scheme MUST be min_spiffs:
//   two app slots of 1,966,080 bytes for OTA; the sketch does not fit the default 1,310,720.
//   The first flash of an OTA-capable version must be by USB with this same scheme (OTA cannot
//   change the partition table). First copy secrets.example.h to secrets.h and fill it in.
//
//   esp32-1  ALL soil sensors (SM1A, SM1B, SM2A, SM2B)  -DRAYYE_NODE=1  (role SOIL)
//   esp32-3  both tank ultrasonics (water, fert)        -DRAYYE_NODE=3  (role TANKS)
//   esp32-2  RETIRED (2026-12-21): the old Zone 2 soil board; refused at compile time.
//   ESP-4 (spare): flash it with the node number of the board it replaces,
//   so the Pi needs no config change.
// The role follows the node number (1 -> SOIL, 3 -> TANKS); -DRAYYE_ROLE=... may still be
// given, but must match. Nodes 4..9 are free for test boards (role defaults to SOIL).
//
// In the Arduino IDE (no build flags): edit the RAYYE_NODE default below and pick
// Tools > Partition Scheme > "Minimal SPIFFS (1.9MB APP with OTA...)".
#pragma once

#define ROLE_SOIL  1
#define ROLE_TANKS 2

#ifndef RAYYE_NODE
#define RAYYE_NODE 1
#endif
#ifndef RAYYE_ROLE
#if RAYYE_NODE == 3
#define RAYYE_ROLE ROLE_TANKS
#else
#define RAYYE_ROLE ROLE_SOIL
#endif
#endif

#if RAYYE_ROLE != ROLE_SOIL && RAYYE_ROLE != ROLE_TANKS
#error "RAYYE_ROLE must be ROLE_SOIL or ROLE_TANKS"
#endif
#if RAYYE_NODE < 1 || RAYYE_NODE > 9
#error "RAYYE_NODE must be 1..9 (name esp32-<N>)"
#endif
#if RAYYE_NODE == 2
#error "esp32-2 is retired (2026-12-21): all soil sensors are on esp32-1 (-DRAYYE_NODE=1)"
#endif
#if RAYYE_NODE == 1 && RAYYE_ROLE != ROLE_SOIL
#error "esp32-1 is the soil node (ROLE_SOIL)"
#endif
#if RAYYE_NODE == 3 && RAYYE_ROLE != ROLE_TANKS
#error "esp32-3 is the tanks node (ROLE_TANKS)"
#endif

#define FW_VERSION "0.3.0"
// Needs the esp32 Arduino core >= 4.0 (new BLE library: <BLE.h>, BLE.begin()); built with 4.0.0.

// ---------------------------------------------------------------- OTA (ota_window.h)
// Wi-Fi is on only during this window after each boot; then the node is BLE-only.
// An upload that has started may finish after the window ends.
#define OTA_WINDOW_MS          45000UL
#define OTA_RECEIVE_TIMEOUT_MS 3000      // per wait for data during an upload (4 tries); Wi-Fi shares the radio with BLE

// Wi-Fi and OTA credentials. Only board builds need them: edge/tests/check_ble.py compiles
// this file on the PC (no ARDUINO define) to check the advert payload.
#ifdef ARDUINO
#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "secrets.h is missing: copy firmware/esp32/rayye_node/secrets.example.h to secrets.h (same folder) and fill in the Wi-Fi and OTA values"
#endif
#if !defined(WIFI_SSID) || !defined(WIFI_PASSWORD) || !defined(OTA_PASSWORD)
#error "secrets.h must define WIFI_SSID, WIFI_PASSWORD and OTA_PASSWORD (see secrets.example.h)"
#endif
#endif

// ---------------------------------------------------------------- BLE advert
// Manufacturer-specific data, company id 0xFFFF (Bluetooth SIG "no company / testing").
// Payload after the company id, little-endian - must match edge/edge/ble_protocol.py:
//   [0]    format version: 1 = 2 channels (tanks), 2 = 4 channels (soil)
//   [1]    role (1 = soil, 2 = tanks)
//   [2]    node number (esp32-<N>)
//   [3..6] sequence counter, uint32, +1 per new reading set, restarts at 0 on boot
//   then one uint16 per channel:
//     format 1 (tanks, 11 bytes): [7..8] water tank distance mm, [9..10] fert tank distance mm
//     format 2 (soil, 15 bytes):  [7..8] SM1A, [9..10] SM1B, [11..12] SM2A, [13..14] SM2B
//                                 (raw ADC 0-4095; GPIO 32, 33, 34, 35)
//   0xFFFF in a channel = no valid reading (sensor missing / no echo); only that channel.
#define ADV_COMPANY_ID   0xFFFF
#define ADV_FORMAT_2CH   1
#define ADV_FORMAT_4CH   2
#define CHANNEL_INVALID  0xFFFF
#if RAYYE_ROLE == ROLE_SOIL
#define ADV_FORMAT       ADV_FORMAT_4CH
#define ADV_CHANNELS     4
#else
#define ADV_FORMAT       ADV_FORMAT_2CH
#define ADV_CHANNELS     2
#endif
#define ADV_PAYLOAD_LEN  (7 + 2 * ADV_CHANNELS)   // bytes after the company id
// Legacy advert = 31 bytes: flags (3) + manufacturer data (2 header + 2 company id + payload)
// + complete name "esp32-N" (2 header + 7). Soil: 3 + 19 + 9 = 31 exactly; tanks: 27.
// Checked by a static_assert in rayye_node.ino and by edge/tests/check_ble.py.
#define ADV_MAX_LEN      31
#define ADV_INTERVAL_MIN_MS 100
#define ADV_INTERVAL_MAX_MS 200

// How often a new reading set is taken and advertised.
#define SAMPLE_PERIOD_MS 2000

// ---------------------------------------------------------------- soil (ROLE_SOIL)
// 4 capacitive soil sensors on ADC1 only (ADC2 is unusable while the radio is on).
// Powered from the board's 3V3 pin, shared GND. GPIO 36 and 39 stay spare (unused).
#define SOIL_PIN_1      32        // SM1A, zone 1 (ADC1_CH4)
#define SOIL_PIN_2      33        // SM1B, zone 1 (ADC1_CH5)
#define SOIL_PIN_3      34        // SM2A, zone 2 (ADC1_CH6, input-only)
#define SOIL_PIN_4      35        // SM2B, zone 2 (ADC1_CH7, input-only)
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
#ifndef TANK_MIN_MM     // may be lowered with -DTANK_MIN_MM=0 for a bench measurement only
#define TANK_MIN_MM     40        // closer = invalid; 40 since 2026-12-23 (sensor read 5 cm in a hand test)
#endif
#define TANK_MAX_MM     4500
