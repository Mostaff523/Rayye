# Rayye v0.3.1: Azure preparation (no Azure credentials provisioned)

## What this package actually is

This uploaded v0.3 codebase uses **Python FastAPI + SQLite**, *not* Node.js + MongoDB. All watering and valve activity remains **simulated**; Azure deployment does not grant real hardware control. The Raspberry Pi must eventually run an independently verified local edge controller that enforces timeouts and fail-off behavior.

## Suggested initial hosting

- Build the provided Dockerfile and deploy a **single instance** to Azure App Service for Containers (or a comparable Azure container hosting service). Set the App Service container port to **8000** (`WEBSITES_PORT=8000` for App Service custom containers). Configure HTTPS-only and access restrictions at the Azure layer.
- Set `RAYYE_DEPLOYMENT_TARGET=azure` for status visibility only. This does **not** activate an Azure SDK, IoT Hub, or hardware connection.
- Set `RAYYE_API_TOKEN` using App Service secure application settings (prefer Key Vault references). The current shared bearer token is **prototype-only**; never embed it in distributed Flutter apps. Prior to public access, implement an identity provider, device-specific scoped credentials, authorization and rate limits.
- Set `RAYYE_DB=/data/rayye.db` **only after** a persistent volume is mounted at `/data` with read/write permission for UID 10001. The current SQLite implementation assumes single-worker/single-instance access, and is **not** appropriate for horizontal scale-out. Persist and back up SQLite and archived CSVs; if persistent mounts are not available, keep the stateful backend local until a managed-database migration is designed.
- Optional `RAYYE_CORS_ORIGINS=https://your-web-app.example` for a Flutter *web* frontend. Native Flutter clients don't use browser CORS. Never enter wildcard origins for an authenticated production app.
- Configure Azure health check to `/ready` (checks database availability). `/health` is a lightweight liveness endpoint and does not check DB availability.
- Expose `https://YOUR_HOST/docs` only through appropriate access controls. Use `wss://YOUR_HOST/ws/live` for the existing WebSocket.

## Example settings (placeholders, not live values)

```text
RAYYE_DEPLOYMENT_TARGET=azure
RAYYE_API_TOKEN=<stored-in-azure-settings-or-key-vault>
RAYYE_DB=/data/rayye.db
RAYYE_CORS_ORIGINS=https://YOUR-FLUTTER-WEB-ORIGIN
WEBSITES_PORT=8000
```

## Edge/cloud division (future integration; not implemented in v0.3.1)

1. ESP32 sensors publish to a Raspberry Pi local receiver.
2. The Raspberry Pi keeps independent fail-safe logic and actuates an Arduino only after hardware verification.
3. Pi synchronizes telemetry and reads requested configuration/commands over authenticated HTTPS, with short timeouts, exponential backoff, deduplicated event IDs and an offline local queue.
4. Cloud records device state and sends *requested* commands; actual execution should require an explicit device acknowledgment. Cloud-side simulated watering is not proof that valves moved.
5. Establish a command lifetime, command IDs, synchronization conflict policy and edge watchdog **before** cloud-issued actions operate hardware.

## Do not deploy this publicly yet

The REST and WebSocket API currently use one static bearer token, have no user identities, and are simulation-only. The `/docs` interface and basic API protections must be reviewed before any internet-facing deployment. SQLite is only suitable for a controlled single-instance proof of concept. There is no Azure IoT Hub integration, managed database, message queue, CI/CD service connection, key vault connection, or verified device link in this update.

## Details needed to finalize Azure integration

Azure service (App Service / Container Apps / VM), existing API hostname, database choice, persistent storage option, identity/auth plan, deployment method (GitHub Actions or manual), Pi network direction (polling vs MQTT/IoT Hub), and whether Flutter is web, Android, iOS, or multiple platforms.
