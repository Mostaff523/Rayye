# Rayye edge controller (Raspberry Pi)

The Pi is the decision-maker: it reads the ESP32 soil nodes, decides when to water,
drives the Arduino Mega relays over USB serial, and reports to the cloud backend.

Code is copied here from the Pi (`~/rayye`), excluding `.venv`, `data`, `logs`,
`.env`, `.alpha_token`, backups and caches.
