// Rayye ultrasonic-only test: reads the 2 tank sensors and prints to Serial. No BLE.
// Pins as in docs/HARDWARE.md. ECHO must go through the 10k/20k divider (5 V -> 3.3 V).
// Every 1 s, per sensor: 5 pings, then the median distance in mm.
// "no echo" = timeout (nothing wired, wrong pin, or no reflection).
// "<200 mm" = inside the JSN-SR04T blind zone, not trusted.

#include <Arduino.h>

#define WATER_TRIG 25
#define WATER_ECHO 34
#define FERT_TRIG  26
#define FERT_ECHO  35

#define PINGS        5
#define PING_GAP_MS  60
#define TIMEOUT_US   30000UL
#define BLIND_MM     200

// Returns echo time in microseconds, 0 = no echo.
static unsigned long pingUs(int trig, int echo) {
  digitalWrite(trig, LOW);
  delayMicroseconds(5);
  digitalWrite(trig, HIGH);
  delayMicroseconds(20);
  digitalWrite(trig, LOW);
  return pulseIn(echo, HIGH, TIMEOUT_US);
}

static void readSensor(const char* name, int trig, int echo) {
  uint32_t v[PINGS];
  int n = 0;
  Serial.printf("%-5s", name);
  for (int k = 0; k < PINGS; k++) {
    unsigned long us = pingUs(trig, echo);
    if (us == 0) {
      Serial.print("  no-echo");
    } else {
      uint32_t mm = (uint32_t)us * 343UL / 2000UL;   // 343 m/s, there and back
      Serial.printf("  %4lumm", (unsigned long)mm);
      int j = n++;
      while (j > 0 && v[j - 1] > mm) { v[j] = v[j - 1]; j--; }
      v[j] = mm;
    }
    delay(PING_GAP_MS);
  }
  if (n == 0)                 Serial.println("  ->  NO VALID READING");
  else if (v[n / 2] < BLIND_MM) Serial.printf("  ->  median %lu mm (<200 mm: blind zone)\n", (unsigned long)v[n / 2]);
  else                        Serial.printf("  ->  median %lu mm  (%d/%d valid)\n", (unsigned long)v[n / 2], n, PINGS);
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\nRayye ultrasonic test (water 25/34, fert 26/35)");
  pinMode(WATER_TRIG, OUTPUT);
  pinMode(FERT_TRIG, OUTPUT);
  digitalWrite(WATER_TRIG, LOW);
  digitalWrite(FERT_TRIG, LOW);
  pinMode(WATER_ECHO, INPUT);
  pinMode(FERT_ECHO, INPUT);
}

void loop() {
  readSensor("water", WATER_TRIG, WATER_ECHO);   // one after the other, so they never hear each other
  readSensor("fert", FERT_TRIG, FERT_ECHO);
  Serial.println();
  delay(1000);
}
