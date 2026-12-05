# ESP32-S3 firmware (PlatformIO)

Drives the MCP41010 digital potentiometer that fakes the Siemens QAC31
outdoor sensor (NTC 575 Ω @ 20 °C) for the heating controller, with a
fail-safe relay that passes the real QAC31 through when the ESP32 is
unpowered or releases it.

## MQTT contract (erik-tune v0.24)

Subscribes to `erik-tune/inject/json` (retain, QoS 1):

```json
{"temp_c": -3.5, "influence_c": 1.2, "mode": "active", "ts": 1733400000, "seq": 42, "valid_s": 180}
```

- `temp_c = null` → release relay immediately (real QAC31 via NC)
- `ts + valid_s < now` → stale: park wiper at safe value (`SAFE_TEMP_C`, default 0 °C)
- no inject message within `WATCHDOG_MS` (default 30 s) → park at safe value
- publishes status to `erik-tune/esp32/status` and LWT on `erik-tune/esp32/lwt`

## Pins

| Signal | GPIO |
|---|---|
| MCP41010 CS | 4 |
| MCP41010 SCK | 18 |
| MCP41010 SI | 23 |
| Relay (via 220R → BC547C) | 5 |
| ADC read of real QAC31 (optional) | 1 |

## Fake-sensor network

MCP41010 PA/PW/PB tied together = `QAC_A`; `R_p = 720 Ω` (1k‖1k + 220R)
from `QAC_A` to GND. Relay: COM → RVA plint 1, NO → `QAC_A`, NC → real QAC31.

Wiper mapping: `wiper = R_ntc·720 / ((720 − R_ntc)·39.0625)`, with the
Siemens NTC table interpolated in `ntcResistance()`.

## Build

```
pio run -e esp32-s3 -t upload
```

Set WiFi/MQTT credentials in `src/main.cpp` (or move to a `secrets.h`).
