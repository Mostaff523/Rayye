// Rayye radio test: can the ESP32 hear a "read now" signal from the Pi while it advertises?
// Test node 9, no sensors, no outputs. The live edge code ignores its packets (unknown format).
// Partner script on the Pi: read_now_test.py. Steps: README.md. Needs the esp32 Arduino core >= 4.0.
//
// Signal, Pi -> node (manufacturer data, company id 0xFFFF): [0] = 0xA1, [1] node, [2] number 1..255
// Answer, node -> Pi: [0] = 4, [1] role 2 (tanks), [2] node, [3..6] sequence, [7] number answered
//   (0 = nobody asks), [8..9] packets heard with this number, [10..11] ms from hearing to answering.
// Same layout as edge/edge/tank_demand.py; there [8..11] are the two tank distances.

#include <Arduino.h>
#include <BLE.h>

#define NODE        9
#define IDLE_MS     5000      // own rhythm in this test (the real node: 5 minutes)
#define LIVE_MS     500       // while requests are heard
#define LEASE_MS    5000      // back to the own rhythm this long after the last request
#define REPORT_MS   10000

static BLEAdvertising adv;
static BLEScan scan;
static uint32_t seq;

// Written by the scan callback (Bluetooth task), read by loop().
static portMUX_TYPE lock = portMUX_INITIALIZER_UNLOCKED;
static uint8_t  heardNumber = 0;
static uint16_t heardCount = 0;          // packets with this number
static uint32_t firstAt = 0, lastAt = 0, longestGap = 0;
static int      lastRssi = 0;
static volatile uint32_t anyPackets = 0; // every advert from any device: shows that the scan runs

static void onAdvert(const BLEAdvertisedDevice& dev) {
  anyPackets = anyPackets + 1;
  size_t len = 0;
  const uint8_t* d = dev.getManufacturerData(&len);        // starts with the company id
  if (!d || len != 5 || d[0] != 0xFF || d[1] != 0xFF || d[2] != 0xA1 || d[3] != NODE || d[4] == 0) return;
  uint32_t now = millis();
  int rssi = dev.getRSSI();
  portENTER_CRITICAL(&lock);
  if (d[4] != heardNumber || now - lastAt > LEASE_MS) {
    heardNumber = d[4];
    heardCount = 0;
    longestGap = 0;
    firstAt = now;
  } else if (now - lastAt > longestGap) {
    longestGap = now - lastAt;
  }
  if (heardCount < 0xFFFF) heardCount++;
  lastAt = now;
  lastRssi = rssi;
  portEXIT_CRITICAL(&lock);
}

static void publish(uint8_t number, uint16_t count, uint16_t waited) {
  seq++;
  const uint8_t p[12] = {
    4, 2, NODE,
    (uint8_t)seq, (uint8_t)(seq >> 8), (uint8_t)(seq >> 16), (uint8_t)(seq >> 24),
    number, (uint8_t)count, (uint8_t)(count >> 8), (uint8_t)waited, (uint8_t)(waited >> 8),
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

static bool startScan() {
  BTStatus st = scan.start(0);           // 0 = until stopped
  if (!st) Serial.printf("scan start failed: %s\n", st.toString());
  return (bool)st;
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\nRayye radio test, node esp32-9: advertising and listening for \"read now\"");
  seq = esp_random() & 0xFFFF;           // a restart must not repeat old sequence numbers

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

  scan = BLE.getScan();
  scan.setActiveScan(false);             // listen only
  scan.setInterval(100);
  scan.setWindow(90);                    // 90 % listening; the rest is left for the own adverts
  scan.setFilterDuplicates(false);       // count every packet
  scan.onResult(onAdvert);
  startScan();
  publish(0, 0, 0);
}

void loop() {
  static uint8_t shown = 0;              // number of the request being answered, 0 = none
  static uint16_t waited = 0;            // ms from hearing it to answering
  static uint32_t lastPublish = 0, lastReport = 0, packetsBefore = 0;
  uint32_t now = millis();

  portENTER_CRITICAL(&lock);
  uint8_t number = heardNumber;
  uint16_t count = heardCount;
  uint32_t first = firstAt, last = lastAt, gap = longestGap;
  int rssi = lastRssi;
  portEXIT_CRITICAL(&lock);
  bool live = number != 0 && (int32_t)(now - last) <= LEASE_MS;

  if (live && number != shown) {
    waited = millis() - first;
    publish(number, count, waited);
    lastPublish = now;
    shown = number;
    Serial.printf("%8lu ms  HEARD request %u, rssi %d dBm, answered after %u ms\n",
                  (unsigned long)now, number, rssi, waited);
  } else if (!live && shown != 0) {
    Serial.printf("%8lu ms  request %u ended: %u packets heard, longest gap %lu ms -> own rhythm\n",
                  (unsigned long)now, shown, count, (unsigned long)gap);
    shown = 0;
  }
  if (now - lastPublish >= (live ? LIVE_MS : IDLE_MS)) {
    lastPublish = now;
    publish(live ? number : 0, live ? count : 0, live ? waited : 0);
  }
  if (now - lastReport >= REPORT_MS) {
    uint32_t total = anyPackets;
    Serial.printf("%8lu ms  scan %s, %lu packets from all devices in 10 s, free heap %lu\n",
                  (unsigned long)now, scan.isScanning() ? "running" : "STOPPED",
                  (unsigned long)(total - packetsBefore), (unsigned long)ESP.getFreeHeap());
    packetsBefore = total;
    lastReport = now;
    scan.clearResults();                 // the library keeps one entry per device it ever heard
    if (!scan.isScanning()) startScan();
  }
  delay(5);
}
