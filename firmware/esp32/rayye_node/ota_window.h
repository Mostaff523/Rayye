// OTA window: Wi-Fi + ArduinoOTA for a short time after each boot, then BLE-only again.
//
// Why a separate task: ArduinoOTA.handle() blocks for the whole upload (and for the password
// check), and joining Wi-Fi takes seconds. The Pi counts 60 s without a valid tank reading as
// "tank empty" and blocks P1, so the sensor loop must never wait for any of that.
//   - loop() (sensors + BLE advert) runs at priority 2, this task at 1, so loop() always wins.
//   - Same core as loop() (core 1): the task watchdog watches the idle task of core 0 only, and
//     a long password check there could trip it.
// Only loop() touches BLE; only this task touches Wi-Fi.
#pragma once

#include <Arduino.h>
#include <ArduinoOTA.h>
#include <WiFi.h>

#include "config.h"

#define OTA_LOOP_PRIORITY 2
#define OTA_TASK_PRIORITY 1
#define OTA_TASK_STACK    8192

// Build-time check of secrets.h: refuse the template's public OTA password.
constexpr bool otaSameText(const char* a, const char* b) {
  return *a == *b && (*a == '\0' || otaSameText(a + 1, b + 1));
}
static_assert(!otaSameText(OTA_PASSWORD, "change-me-ota"),
              "secrets.h still has the example OTA_PASSWORD: set your own");
static_assert(sizeof(OTA_PASSWORD) - 1 >= 8, "OTA_PASSWORD in secrets.h needs at least 8 characters");

static const char OTA_HOSTNAME[] = "rayye-esp32-" STR(RAYYE_NODE);

// ------------------------------------------------------------------ longest advert gap
// Time between two successful advert updates (new sequence number) while the window is open.
// In between, the controller keeps repeating the last advert every 100-200 ms by itself.
static volatile bool otaWindowActive = false;
static volatile uint32_t otaLastAdvertMs = 0;
static volatile uint32_t otaMaxGapMs = 0;

// Called by publish() after every successful advert start (loop task).
static void otaNoteAdvert() {
  uint32_t now = millis();
  uint32_t gap = now - otaLastAdvertMs;
  if (otaWindowActive && gap > otaMaxGapMs) otaMaxGapMs = gap;
  otaLastAdvertMs = now;
}

// Longest gap so far, including the one still running.
static uint32_t otaLongestGap() {
  uint32_t last = otaLastAdvertMs;      // read before millis(), so the difference is never negative
  uint32_t running = millis() - last;
  uint32_t longest = otaMaxGapMs;
  return running > longest ? running : longest;
}

// ------------------------------------------------------------------ window
static void otaSetup() {
  ArduinoOTA.setHostname(OTA_HOSTNAME);
  ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.setTimeout(OTA_RECEIVE_TIMEOUT_MS);
  ArduinoOTA.onStart([]() { Serial.println("ota: upload started"); });
  ArduinoOTA.onProgress([](unsigned int done, unsigned int total) {
    static unsigned int next = 0;
    if (done == 0) next = 0;
    unsigned int pct = total ? (unsigned int)((uint64_t)done * 100 / total) : 0;
    if (pct >= next) {
      Serial.printf("ota: %u%%\n", pct);
      next = pct - pct % 10 + 10;
    }
  });
  ArduinoOTA.onEnd([]() {
    Serial.printf("ota: upload complete, longest advert gap %lu ms, rebooting\n",
                  (unsigned long)otaLongestGap());
  });
  ArduinoOTA.onError([](ota_error_t e) {
    const char* why = e == OTA_AUTH_ERROR      ? "wrong password"
                      : e == OTA_BEGIN_ERROR   ? "cannot start (image too big / no second app slot)"
                      : e == OTA_CONNECT_ERROR ? "cannot connect back to the PC (firewall?)"
                      : e == OTA_RECEIVE_ERROR ? "connection lost"
                                               : "image rejected";
    Serial.printf("ota: upload failed: %s; old firmware keeps running\n", why);
  });
}

static void otaTask(void*) {
  uint32_t start = millis();
  bool ready = false;
  Serial.printf("ota: window %lu s, host %s, joining Wi-Fi (free heap %lu)\n",
                (unsigned long)(OTA_WINDOW_MS / 1000), OTA_HOSTNAME, (unsigned long)ESP.getFreeHeap());
  otaSetup();
  WiFi.persistent(false);               // do not store the credentials in NVS as well
  WiFi.setHostname(OTA_HOSTNAME);
  // Wi-Fi modem sleep stays on (core default): it is required while BLE shares the radio.
  if (WiFi.mode(WIFI_STA)) {
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    while (millis() - start < OTA_WINDOW_MS) {
      if (!ready && WiFi.status() == WL_CONNECTED) {
        ArduinoOTA.begin();
        ready = true;
        Serial.printf("ota: window open, %s.local = %s, %lu s left (free heap %lu)\n", OTA_HOSTNAME,
                      WiFi.localIP().toString().c_str(),
                      (unsigned long)((OTA_WINDOW_MS - (millis() - start)) / 1000),
                      (unsigned long)ESP.getFreeHeap());
      }
      if (ready) ArduinoOTA.handle();   // blocks (this task only) until an upload has finished
      delay(20);
    }
  } else {
    Serial.println("ota: Wi-Fi start failed");
  }
  if (ready) {
    // An upload accepted at the very last moment: first call = password reply, second = transfer.
    ArduinoOTA.handle();
    ArduinoOTA.handle();
    ArduinoOTA.end();
  }
  WiFi.mode(WIFI_OFF);
  uint32_t gap = otaLongestGap();
  otaWindowActive = false;
  Serial.printf("ota: window closed (%s), Wi-Fi off, BLE only; longest advert gap %lu ms (free heap %lu)\n",
                ready ? "no upload completed" : "Wi-Fi did not connect", (unsigned long)gap,
                (unsigned long)ESP.getFreeHeap());
  vTaskDelete(NULL);
}

// Call at the end of setup(), after the first advert is on air.
static void otaWindowBegin() {
  vTaskPrioritySet(NULL, OTA_LOOP_PRIORITY);   // setup() runs in the loop() task
  otaWindowActive = true;
  if (xTaskCreatePinnedToCore(otaTask, "ota", OTA_TASK_STACK, NULL, OTA_TASK_PRIORITY, NULL,
                              xPortGetCoreID()) != pdPASS) {
    otaWindowActive = false;
    Serial.println("ota: could not start the OTA task, BLE only");
  }
}
