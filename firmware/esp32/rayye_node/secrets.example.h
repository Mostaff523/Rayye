// Rayye ESP32 node - template for secrets.h (this file is committed, secrets.h is not).
//
// 1. Copy this file to secrets.h in the same folder.
// 2. Put the real values in secrets.h. Do NOT put them in this file.
//
// secrets.h is gitignored (see .gitignore in this folder). The compiled .bin contains these
// values too, so do not share or commit it.
// tools/ota_upload.py reads OTA_PASSWORD from secrets.h, so write it as one plain
// #define line: printable ASCII, no quote (") or backslash (\).
#pragma once

#define WIFI_SSID     "your-wifi-name"        // 2.4 GHz network (the ESP32 has no 5 GHz)
#define WIFI_PASSWORD "your-wifi-password"
#define OTA_PASSWORD  "change-me-ota"         // at least 8 characters, not your Wi-Fi password
