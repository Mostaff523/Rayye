// Rayye ESP32 sensor node (firmware/esp32/rayye_node) - see config.h for the build flags.
//
// Reads its sensors and broadcasts the RAW values in a BLE advertisement (no connection):
//   ROLE_SOIL : 4 capacitive soil sensors -> raw ADC 0-4095 (averaged)   advert format 2
//   ROLE_TANKS: 2 ultrasonic sensors      -> distance in mm (median of N pings)  format 1
// plus the node number and a sequence counter. Calibration (dry/wet ADC, empty/full
// distance -> percent) and every decision stay on the Pi (edge/edge/ble_*.py).
// For a short window after each boot it also joins Wi-Fi and accepts a firmware update (OTA,
// ota_window.h); after that it is BLE-only. Sampling and adverts go on during the window.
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

// Whole legacy advert must fit in 31 bytes, name included (see config.h):
// flags 3 + manufacturer data (2 + 2 + payload) + name (2 + strlen).
static_assert(3 + (2 + 2 + ADV_PAYLOAD_LEN) + (2 + sizeof(NODE_NAME) - 1) <= ADV_MAX_LEN,
              "BLE advert does not fit in 31 bytes");

#include "ota_window.h"   // uses STR()

// Printed at boot; tools/ota_upload.py looks for it in the .bin to refuse the wrong node's image.
static const char FW_TAG[] = "rayye-fw:esp32-" STR(RAYYE_NODE) ":" FW_VERSION;

static BLEAdvertising adv;
static uint32_t seq = 0;
static uint32_t nextSample = 0;

// ------------------------------------------------------------------ advert payload
// Layout documented in config.h; decoded by edge/edge/ble_protocol.py.
// The company id (ADV_COMPANY_ID) is added by setManufacturerData() in front of these bytes.
static size_t buildPayload(uint8_t* out, uint32_t sequence, const uint16_t* ch) {
  size_t i = 0;
  out[i++] = ADV_FORMAT;
  out[i++] = RAYYE_ROLE;
  out[i++] = RAYYE_NODE;
  for (int k = 0; k < 4; k++) out[i++] = (sequence >> (8 * k)) & 0xFF;
  for (int c = 0; c < ADV_CHANNELS; c++) {
    out[i++] = ch[c] & 0xFF;
    out[i++] = ch[c] >> 8;
  }
  return i;   // ADV_PAYLOAD_LEN: 11 bytes (tanks) / 15 bytes (soil)
}

static void publish(const uint16_t* ch) {
  uint8_t raw[ADV_PAYLOAD_LEN];
  size_t len = buildPayload(raw, seq, ch);

  // tanks: 3 (flags) + 4 + 11 (manufacturer data) + 9 (name "esp32-N") = 27 of 31 bytes
  // soil:  3 (flags) + 4 + 15 (manufacturer data) + 9 (name "esp32-N") = 31 of 31 bytes
  BLEAdvertisementData data;
  data.setFlags(BLEAdvFlag::GeneralDisc | BLEAdvFlag::BrEdrNotSupported);
  data.setManufacturerData(ADV_COMPANY_ID, raw, len);
  data.setName(NODE_NAME);

  if (seq == 0) Serial.printf("advert %u of %d bytes\n", (unsigned)data.length(), ADV_MAX_LEN);

  adv.stop();
  adv.setAdvertisementData(data);
  BTStatus st = adv.start();
  if (st) otaNoteAdvert();
  else Serial.printf("advertising start failed: %s\n", st.toString());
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

// Channel order = advert order = SM1A, SM1B, SM2A, SM2B on the Pi (edge/edge/ble_config.py).
static const int SOIL_PINS[ADV_CHANNELS] = {SOIL_PIN_1, SOIL_PIN_2, SOIL_PIN_3, SOIL_PIN_4};

static void sensorsBegin() {
  analogReadResolution(12);
  for (int c = 0; c < ADV_CHANNELS; c++)
    analogSetPinAttenuation(SOIL_PINS[c], ADC_11db);   // ~0-3.1 V full scale
}

// Each sensor is checked on its own: one bad sensor only makes its own channel invalid.
static void sample(uint16_t* ch) {
  for (int c = 0; c < ADV_CHANNELS; c++) ch[c] = readSoil(SOIL_PINS[c]);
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
static void sample(uint16_t* ch) {
  ch[0] = readTank(TANK_WATER_TRIG, TANK_WATER_ECHO);
  ch[1] = readTank(TANK_FERT_TRIG, TANK_FERT_ECHO);
}
#endif

// ------------------------------------------------------------------ main
void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.printf("Rayye node %s fw %s role %s\n", NODE_NAME, FW_VERSION,
                RAYYE_ROLE == ROLE_SOIL ? "SOIL" : "TANKS");
  Serial.println(FW_TAG);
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
  uint16_t none[ADV_CHANNELS];
  for (int c = 0; c < ADV_CHANNELS; c++) none[c] = CHANNEL_INVALID;
  publish(none);                                     // seq 0 = "booted, no reading yet"
  otaWindowBegin();                                  // own task; never blocks loop()
}

void loop() {
  uint32_t now = millis();
  if ((int32_t)(now - nextSample) < 0) {
    delay(10);
    return;
  }
  nextSample = now + SAMPLE_PERIOD_MS;

  uint16_t ch[ADV_CHANNELS];
  sample(ch);
  seq++;
  publish(ch);
#if ADV_CHANNELS == 4
  // 65535 = invalid (sensor missing / at the rails)
  Serial.printf("seq=%lu SM1A(32)=%u SM1B(33)=%u SM2A(34)=%u SM2B(35)=%u\n",
                (unsigned long)seq, ch[0], ch[1], ch[2], ch[3]);
#else
  Serial.printf("seq=%lu a=%u b=%u\n", (unsigned long)seq, ch[0], ch[1]);
#endif
}
