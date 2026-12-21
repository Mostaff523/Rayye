// Rayye soil + BLE test: reads the 2 soil sensors, prints them to Serial AND broadcasts them over BLE.
// Packet format = the real rayye_node / edge/ble_protocol.py format, sent as test node 9 (role soil),
// so the edge config ignores it. Sensors: A AOUT -> GPIO 36, B AOUT -> GPIO 33, powered from 3V3.
// Needs the esp32 Arduino core >= 4.0. Raw values only; calibration stays on the Pi.

#include <Arduino.h>
#include <BLE.h>

#define PIN_A 36
#define PIN_B 33
#define SAMPLES 16
#define RAW_MIN_VALID 50
#define RAW_MAX_VALID 4050
#define INVALID 0xFFFF
#define NODE 9

static BLEAdvertising adv;
static uint32_t seq = 0;

static uint16_t readSoil(int pin) {
  uint32_t sum = 0;
  for (int k = 0; k < SAMPLES; k++) { sum += analogRead(pin); delay(2); }
  uint16_t raw = sum / SAMPLES;
  return (raw < RAW_MIN_VALID || raw > RAW_MAX_VALID) ? INVALID : raw;
}

static void publish(uint16_t a, uint16_t b) {
  uint8_t p[11] = {
    1, 1, NODE,                                   // format, role soil, node
    (uint8_t)seq, (uint8_t)(seq >> 8), (uint8_t)(seq >> 16), (uint8_t)(seq >> 24),
    (uint8_t)(a & 0xFF), (uint8_t)(a >> 8),
    (uint8_t)(b & 0xFF), (uint8_t)(b >> 8),
  };
  BLEAdvertisementData data;
  data.setFlags(BLEAdvFlag::GeneralDisc | BLEAdvFlag::BrEdrNotSupported);
  data.setManufacturerData(0xFFFF, p, sizeof(p));
  data.setName("esp32-9");

  adv.stop();
  adv.setAdvertisementData(data);
  BTStatus st = adv.start();
  if (!st) Serial.printf("advertising start failed: %s\n", st.toString());
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\nRayye soil + BLE test, node esp32-9");
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_A, ADC_11db);
  analogSetPinAttenuation(PIN_B, ADC_11db);

  BTStatus st = BLE.begin("esp32-9");
  if (!st) {
    Serial.printf("BLE init failed (%s) - restarting in 5 s\n", st.toString());
    delay(5000);
    ESP.restart();
  }
  adv = BLE.getAdvertising();
  adv.setInterval(100, 200);
  adv.setType(BLEAdvType::NonConnectable);
  adv.setScanResponse(false);
}

void loop() {
  uint16_t a = readSoil(PIN_A);
  uint16_t b = readSoil(PIN_B);
  seq++;
  publish(a, b);
  Serial.printf("sent seq=%lu  A=%d  B=%d%s\n", (unsigned long)seq,
                a == INVALID ? -1 : a, b == INVALID ? -1 : b,
                (a == INVALID || b == INVALID) ? "   (-1 = invalid)" : "");
  delay(1000);
}
