// Rayye ESP32 sensor node (firmware/esp32/rayye_node) - see config.h for the build flags.
//
// Reads 2 sensors and broadcasts the RAW values in a BLE advertisement (no connection):
//   ROLE_SOIL : 2 capacitive soil sensors -> raw ADC 0-4095 (averaged)
//   ROLE_TANKS: 2 ultrasonic sensors      -> distance in mm (median of N pings)
// plus the node number and a sequence counter. Calibration (dry/wet ADC, empty/full
// distance -> percent) and every decision stay on the Pi (edge/edge/ble_*.py).
// The node never drives an output, so a node fault can only make the Pi stop/not start.

#include <Arduino.h>
#include <BLE.h>

#include "config.h"

#if !defined(ESP_ARDUINO_VERSION_MAJOR) || ESP_ARDUINO_VERSION_MAJOR < 4
#error "Needs the esp32 Arduino core >= 4.0 (new BLE library). Install esp32:esp32 4.x."
#endif

#define STR2(x) #x
#define STR(x) STR2(x)
static const char NODE_NAME[] = "esp32-" STR(RAYYE_NODE);

static BLEAdvertising adv;
static uint32_t seq = 0;
static uint32_t nextSample = 0;

// ------------------------------------------------------------------ advert payload
// Layout documented in config.h; decoded by edge/edge/ble_protocol.py.
// The company id (ADV_COMPANY_ID) is added by setManufacturerData() in front of these bytes.
static size_t buildPayload(uint8_t* out, uint32_t sequence, uint16_t a, uint16_t b) {
  size_t i = 0;
  out[i++] = ADV_FORMAT;
  out[i++] = RAYYE_ROLE;
  out[i++] = RAYYE_NODE;
  for (int k = 0; k < 4; k++) out[i++] = (sequence >> (8 * k)) & 0xFF;
  out[i++] = a & 0xFF;
  out[i++] = a >> 8;
  out[i++] = b & 0xFF;
  out[i++] = b >> 8;
  return i;   // 11 bytes
}

static void publish(uint16_t a, uint16_t b) {
  uint8_t raw[16];
  size_t len = buildPayload(raw, seq, a, b);

  // 3 (flags) + 4 + 11 (manufacturer data) + 9 (name "esp32-N") = 27 of 31 bytes.
  BLEAdvertisementData data;
  data.setFlags(BLEAdvFlag::GeneralDisc | BLEAdvFlag::BrEdrNotSupported);
  data.setManufacturerData(ADV_COMPANY_ID, raw, len);
  data.setName(NODE_NAME);

  adv.stop();
  adv.setAdvertisementData(data);
  BTStatus st = adv.start();
  if (!st) Serial.printf("advertising start failed: %s\n", st.toString());
}

// ------------------------------------------------------------------ soil
#if RAYYE_ROLE == ROLE_SOIL
static uint16_t readSoil(int pin) {
  uint32_t sum = 0;
  for (int k = 0; k < SOIL_SAMPLES; k++) {
    sum += analogRead(pin);
    delay(2);
  }
  uint16_t raw = sum / SOIL_SAMPLES;
  if (raw < SOIL_RAW_MIN_VALID || raw > SOIL_RAW_MAX_VALID) return CHANNEL_INVALID;
  return raw;
}

static void sensorsBegin() {
  analogReadResolution(12);
  analogSetPinAttenuation(SOIL_PIN_A, ADC_11db);   // ~0-3.1 V full scale
  analogSetPinAttenuation(SOIL_PIN_B, ADC_11db);
}

static void sample(uint16_t& a, uint16_t& b) {
  a = readSoil(SOIL_PIN_A);
  b = readSoil(SOIL_PIN_B);
}
#endif

// ------------------------------------------------------------------ tanks
#if RAYYE_ROLE == ROLE_TANKS
static uint16_t pingOnce(int trig, int echo) {
  digitalWrite(trig, LOW);
  delayMicroseconds(5);
  digitalWrite(trig, HIGH);
  delayMicroseconds(TANK_TRIG_US);
  digitalWrite(trig, LOW);
  unsigned long us = pulseIn(echo, HIGH, TANK_ECHO_TIMEOUT_US);
  if (us == 0) return CHANNEL_INVALID;
  uint32_t mm = (uint32_t)us * 343UL / 2000UL;   // speed of sound ~343 m/s at 20 C
  if (mm < TANK_MIN_MM || mm > TANK_MAX_MM) return CHANNEL_INVALID;
  return (uint16_t)mm;
}

// Median of the valid pings; invalid only if fewer than half came back.
static uint16_t readTank(int trig, int echo) {
  uint16_t v[TANK_PINGS];
  int n = 0;
  for (int k = 0; k < TANK_PINGS; k++) {
    uint16_t mm = pingOnce(trig, echo);
    if (mm != CHANNEL_INVALID) {
      int j = n++;
      while (j > 0 && v[j - 1] > mm) { v[j] = v[j - 1]; j--; }
      v[j] = mm;
    }
    delay(TANK_PING_GAP_MS);
  }
  if (n * 2 < TANK_PINGS) return CHANNEL_INVALID;
  return v[n / 2];
}

static void sensorsBegin() {
  pinMode(TANK_WATER_TRIG, OUTPUT);
  pinMode(TANK_FERT_TRIG, OUTPUT);
  digitalWrite(TANK_WATER_TRIG, LOW);
  digitalWrite(TANK_FERT_TRIG, LOW);
  pinMode(TANK_WATER_ECHO, INPUT);
  pinMode(TANK_FERT_ECHO, INPUT);
}

// One sensor after the other so they never hear each other's echo.
static void sample(uint16_t& a, uint16_t& b) {
  a = readTank(TANK_WATER_TRIG, TANK_WATER_ECHO);
  b = readTank(TANK_FERT_TRIG, TANK_FERT_ECHO);
}
#endif

// ------------------------------------------------------------------ main
void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.printf("Rayye node %s fw %s role %s\n", NODE_NAME, FW_VERSION,
                RAYYE_ROLE == ROLE_SOIL ? "SOIL" : "TANKS");
  sensorsBegin();

  BTStatus st = BLE.begin(NODE_NAME);
  if (!st) {
    // A node without radio is useless; the Pi treats it as silent (stale = empty / no soil).
    Serial.printf("BLE init failed (%s) - restarting in 5 s\n", st.toString());
    delay(5000);
    ESP.restart();
  }
  adv = BLE.getAdvertising();
  adv.setInterval(ADV_INTERVAL_MIN_MS, ADV_INTERVAL_MAX_MS);
  adv.setType(BLEAdvType::NonConnectable);           // broadcast only, no connections
  adv.setScanResponse(false);
  publish(CHANNEL_INVALID, CHANNEL_INVALID);         // seq 0 = "booted, no reading yet"
}

void loop() {
  uint32_t now = millis();
  if ((int32_t)(now - nextSample) < 0) {
    delay(10);
    return;
  }
  nextSample = now + SAMPLE_PERIOD_MS;

  uint16_t a, b;
  sample(a, b);
  seq++;
  publish(a, b);
  Serial.printf("seq=%lu a=%u b=%u\n", (unsigned long)seq, a, b);
}
