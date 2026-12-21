// Rayye soil-moisture-only test: reads 2 capacitive sensors and prints raw ADC to Serial. No BLE.
// Pins as in docs/HARDWARE.md: sensor A AOUT -> GPIO 36, sensor B AOUT -> GPIO 33 (both ADC1).
// Sensors powered from 3V3. A HIGHER raw value means DRIER.
// Every 1 s per sensor: average of 16 samples, plus the min/max of those samples (noise check).
// "INVALID" = reading at the rail (<50 or >4050): sensor disconnected or shorted.

#include <Arduino.h>

#define PIN_A 36
#define PIN_B 33
#define SAMPLES 16
#define RAW_MIN_VALID 50
#define RAW_MAX_VALID 4050

static void readSensor(const char* name, int pin) {
  uint32_t sum = 0;
  int lo = 4095, hi = 0;
  for (int k = 0; k < SAMPLES; k++) {
    int v = analogRead(pin);
    sum += v;
    if (v < lo) lo = v;
    if (v > hi) hi = v;
    delay(2);
  }
  int avg = sum / SAMPLES;
  Serial.printf("%s  raw=%4d  (min %4d, max %4d)", name, avg, lo, hi);
  if (avg < RAW_MIN_VALID || avg > RAW_MAX_VALID) Serial.print("  INVALID (disconnected or shorted?)");
  Serial.println();
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\nRayye soil test (A = GPIO 36, B = GPIO 33)");
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_A, ADC_11db);   // ~0-3.1 V full scale
  analogSetPinAttenuation(PIN_B, ADC_11db);
}

void loop() {
  readSensor("A", PIN_A);
  readSensor("B", PIN_B);
  Serial.println();
  delay(1000);
}
