// Rayye BLE concept test: broadcasts a counter once a second. No sensors needed.
// Same packet format as rayye_node, as test node 9 (the edge config ignores node 9).
// Needs the esp32 Arduino core >= 4.0.

#include <Arduino.h>
#include <BLE.h>

static BLEAdvertising adv;
static uint32_t seq = 0;

static void publish() {
  const uint16_t a = 1234, b = 5678;   // fixed test values
  uint8_t p[11] = {
    1, 1, 9,                           // format, role soil, node 9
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
  if (st) Serial.printf("sent seq=%lu\n", (unsigned long)seq);
  else    Serial.printf("advertising start failed: %s\n", st.toString());
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("Rayye BLE test, node esp32-9");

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
  publish();
  seq++;
  delay(1000);
}
