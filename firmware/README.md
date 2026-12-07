# ESP32-S3 firmware (PlatformIO)

Drives the MCP41010 digital potentiometer that fakes the Siemens QAC31
outdoor sensor (NTC 575 Ω @ 20 °C) for the heating controller, with a
fail-safe relay that passes the real QAC31 through when the ESP32 is
unpowered or releases it.

## MQTT contract (mqtt-rva-heat v0.24)

Subscribes to `mqtt-rva-heat/inject/json` (retain, QoS 1):

```json
{"temp_c": -3.5, "influence_c": 1.2, "mode": "active", "ts": 1733400000, "seq": 42, "valid_s": 180}
```

- `mode != "active"` → release relay (real QAC31 via NC); only `active` drives the fake sensor
- `temp_c = null` → release relay immediately
- `ts + valid_s < now` (or no NTP time yet) → stale: release relay, never park at a fake value
- watchdog runs first in every `loop()` pass: relay releases when `freshUntilMs` expires, even if WiFi/MQTT is down (`valid_s` min 90 s, counted from the brain's `ts`)
- brain `mqtt-rva-heat/heartbeat` = `offline` → release relay (LWT)
- publishes JSON status to `mqtt-rva-heat/esp32/status` (retain) and LWT on `mqtt-rva-heat/esp32/lwt`
- `mqtt-rva-heat/esp32/cmd`: `{"r_ab": 9850, "r_w": 80}` saves digipot calibration to NVS; `{"test_code": 73}` sets a test code (only while relay is released)

## Pins

| Signal | GPIO |
|---|---|
| MCP41010 CS | 4 |
| MCP41010 SCK | 18 |
| MCP41010 SI/MOSI | 17 (GPIO23 finns INTE på ESP32-S3) |
| Relay (via 220R → BC547C) | 5 |

## Fake-sensor network

MCP41010 PA/PW/PB tied together = `QAC_A`; `R_p = 720 Ω` (1k‖1k + 220R)
from `QAC_A` to GND. Relay: COM → RVA plint 1, NO → `QAC_A`, NC → real QAC31.

Wiper mapping (v2, with calibration): `R_wb = R·720/(720−R)`,
`code = round((R_wb − r_w)·256 / r_ab)` with the Siemens NTC table
interpolated in `qacResistance()`. `r_ab`/`r_w` are stored in NVS (defaults
10000 Ω / 75 Ω) and can be calibrated via `mqtt-rva-heat/esp32/cmd`.

## Build

```
pio run -e esp32-s3 -t upload
```

Credentials live in `src/secrets.h` (gitignored) — copy from
`src/secrets.h.example`.

Flash (WROOM-1 N8R8, QSPI 8 MB): antingen Arduino IDE ("ESP32S3 Dev Module",
QIO 8 MB) **eller** PlatformIO: `pio run -d firmware -t upload` — båda
bygger samma variant (`platformio.ini`: flash qio 8MB, psram opi).

## OTA-uppdatering (v1.1)

Firmwaren har ArduinoOTA på port **3232** (lösenord = `OTA_PASS`, default `MQTT_PASS`).
Fungerar när flashen är **QSPI** (WROOM-1 N8R8). Uppdatera via Arduino IDE
(Tools → Port → nätverksport) eller `pio run -d firmware -t upload --upload-port <ip>`.
