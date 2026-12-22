// Rayye soil-moisture-only test, 4 sensors: reads them and prints raw ADC to Serial. No BLE.
//   Same pins as the real esp32-1 node (config.h, fw 0.3.0), all ADC1:
//   A = SM1A -> GPIO 32   B = SM1B -> GPIO 33   C = SM2A -> GPIO 34   D = SM2B -> GPIO 35
// All sensors powered from 3V3. A HIGHER raw value means DRIER.
// Every 1 s per sensor: average of 16 samples, plus the min/max of those samples (noise check).
// Connection check per sensor: INVALID = at the rail (<50 or >4050); NOISY = samples spread >150;
// OK = stable value. A floating (unconnected) pin usually shows INVALID or NOISY.

#include <Arduino.h>

static const int PINS[] = {32, 33, 34, 35};
static const char* NAMES[] = {"SM1A", "SM1B", "SM2A", "SM2B"};
static const int N = 4;

#define SAMPLES 16
#define RAW_MIN_VALID 50
#define RAW_MAX_VALID 4050
#define NOISY_SPREAD  150      // max-min of the 16 samples above this = unstable reading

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
  Serial.printf("%s (GPIO %2d)  raw=%4d  (min %4d, max %4d)", name, pin, avg, lo, hi);
  if (avg < RAW_MIN_VALID || avg > RAW_MAX_VALID) Serial.print("  INVALID: at the rail (AOUT not connected, or VCC/GND missing/shorted)");
  else if (hi - lo > NOISY_SPREAD)                Serial.print("  NOISY: AOUT wire probably floating or loose");
  else                                            Serial.print("  OK: connected and stable");
  Serial.println();
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\nRayye soil test, 4 sensors (SM1A=32, SM1B=33, SM2A=34, SM2B=35)");
  analogReadResolution(12);
  for (int i = 0; i < N; i++) analogSetPinAttenuation(PINS[i], ADC_11db);   // ~0-3.1 V full scale
}

void loop() {
  for (int i = 0; i < N; i++) readSensor(NAMES[i], PINS[i]);
  Serial.println();
  delay(1000);
}
