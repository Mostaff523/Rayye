# Radio test: "read now" from the Pi to an ESP32

Question: can the Pi send a "read now" advert while it scans, and does the ESP32 hear it while it advertises itself?
Everything in `edge/edge/tank_demand.py` depends on a yes. No pump, relay, sensor or cloud is involved.

- `tank_radio_test.ino`: test node `esp32-9`. Advertises, listens, prints what it hears.
- `read_now_test.py`: runs on the Pi. Sends requests while scanning; reports delay and missed requests.

State 2026-12-24: the sketch compiles (esp32 core 4.0.0). It has not run on a board. The script's arithmetic is
self-tested; its Bluetooth part has not run anywhere.

## Steps
1. **Use the spare ESP32** (or accept re-flashing the tanks board with `rayye_node` afterwards). The sketch replaces what is on it.
   Plug it into the laptop by USB. Nothing else needs to be connected.
2. **Find its port** (it was COM4 before; use the number shown in the next steps):
   ```powershell
   arduino-cli board list
   ```
3. **Compile and flash** from the repo folder. This uses the normal partition scheme (no Wi-Fi, no `secrets.h`):
   ```powershell
   arduino-cli compile --upload -p COM4 --fqbn esp32:esp32:esp32 firmware/esp32/tank_radio_test
   ```
   If `arduino-cli` is not found, use `& "$env:LOCALAPPDATA\Programs\arduino-cli\arduino-cli.exe"` instead.
4. **Open the serial monitor** and leave it open. It is the ESP32's half of the result:
   ```powershell
   arduino-cli monitor -p COM4 --config baudrate=115200
   ```
   Expect `scan running, N packets from all devices in 10 s`. N = 0 with phones nearby means it is not listening.
5. **Copy the script to the Pi** (its own folder, so the live code is untouched):
   ```powershell
   scp firmware/esp32/tank_radio_test/read_now_test.py mostaff523@<pi-ip>:~/
   ```
6. **On the Pi, stop the controller** with no watering running. It scans too and would blur the result; all outputs go OFF:
   ```bash
   sudo systemctl stop rayye-edge
   ```
7. **Check Bluetooth.** Expect `Powered: yes`, and an `Advertising Features` part with `SupportedInstances` above 0:
   ```bash
   bluetoothctl show
   ```
8. **Run the test** (about 1.5 min; up to 5 min if every request is missed), Pi and ESP32 a few metres apart:
   ```bash
   ~/rayye/.venv/bin/python ~/read_now_test.py
   ```
9. **Run it again where the tanks node will really be**, once with the pumps' supply on. Both nodes went silent on that supply on 2026-12-24.
10. **Start the controller again:**
    ```bash
    sudo systemctl start rayye-edge
    ```
11. **Keep** the `=== Result` block and the ESP32's `HEARD` / `ended` lines.

## Reading the result
| Result | Meaning |
|---|---|
| 0 missed, median under about 1 s, longest silence under 5 s | The design works as simulated |
| Answers arrive but slowly, and the ESP32 shows `longest gap` near 1300 ms | The Pi sends slowly. The script asks for 100 ms, but the Pi may ignore it. Still usable: the node's 5 s limit covers it |
| ESP32 prints `HEARD`, but the Pi reports missed | The Pi does not scan well while it sends |
| ESP32 never prints `HEARD`, packets from other devices > 0 | The Pi is not sending (look for an error at the first request) |
| Longest silence near 15 s | Not usable: the pump would stop by itself |

The simulation assumes 0.3 s from request to node and 30 % packet loss. Replace both with the measured values.
Delay is measured on the Pi's clock only, from handing the request to Bluetooth to seeing the answer.
