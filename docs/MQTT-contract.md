# MQTT contract

## MQTT contract

| Topic | Payload | Purpose |
|---|---|---|
| `mqtt-rva-heat/inject/temp_c` | float, retain, QoS 1 | The faked outdoor temperature |
| `mqtt-rva-heat/influence/c` | float, retain | Inject − real outdoor temperature |
| `mqtt-rva-heat/mode` | `shadow` \| `active` | Publication-only marker |
| `mqtt-rva-heat/heartbeat` | `online`/`offline` | Retained + MQTT LWT |
| `mqtt-rva-heat/koldfaktor/c` | float | Wind chill right now |
| `mqtt-rva-heat/forecast/koldfaktor_c` | float | Wind chill at horizon (+N h) |
| `mqtt-rva-heat/weather/now` | JSON | Full weather: temp, wind, radiation, wind chill series |
| `mqtt-rva-heat/solar/wm2` | int | Shortwave radiation |
| `mqtt-rva-heat/inject/json` | JSON, retain, QoS 1 | ESP32-injektor-kontrakt (v0.24): `{"temp_c","influence_c","mode","ts","seq","valid_s"}`; `temp_c=null` = släpp reläet; `ts+valid_s < nu` = vakthund. Konsumeras av [`firmware/`](firmware/) |
| `mqtt-rva-heat/esp32/status` | JSON, retain | Status från ESP32-firmware v2: `{relay, temp_applied_c, r_target_ohm, code, r_code_ohm, seq_seen, reason, ntp, r_ab, r_w, uptime_s, rssi}`. **Hjärnan konsumerar denna (v0.26)**: chip på dashboarden, `esp32` + `injector_stale` i `/api/state`, och bias-inlärningen fryses när injectorn är stale/offline |
| `mqtt-rva-heat/esp32/lwt` | `online`/`offline`, retain, LWT | ESP32:ns egen anslutningsstatus |
| `mqtt-rva-heat/esp32/cmd` | JSON, QoS 1 | Kommandon till ESP32: `{"r_ab": 9850, "r_w": 80}` kalibrerar digipoten (sparas i NVS); `{"test_code": 73}` ställer testkod (bara när reläet är AV) |
| `mqtt-rva-heat/forecast/temp_c` | float | Forecast temperature at horizon |
| `mqtt-rva-heat/forecast/drop_c` | float | Forecast temp − current temp |
| `mqtt-rva-heat/ute/temp_c` | float, retain | Outdoor temp actually used (MQTT role or Open-Meteo fallback) |
| `mqtt-rva-heat/room/temp_c` | float, retain | Raw indoor temp from the configured indoor role |
| `mqtt-rva-heat/room/ar_c` | float, retain | Regulator's filtered room temp (30-min mean) |
| `mqtt-rva-heat/room/bor_c` | float, retain | The setpoint the regulator aims at |
| `mqtt-rva-heat/next_target/json` | JSON, retain | The active eco schedule: `{"target_c": 23.0, "at": "05:30", "eta_s": 4500, "deadline_iso": "..."}`; empty payload = no schedule |
| `mqtt-rva-heat/inject/json` | JSON, retain, QoS 1, every cycle (v0.24) | **The ESP32 contract**: `{"temp_c": 4.25, "influence_c": -1.0, "mode": "active", "ts": 1796400000, "seq": 812, "valid_s": 180}`. `temp_c: null` = do not drive (no outdoor temperature, or publishing off) |

### ESP32 injector rules (v0.24)

The injector must only switch to the faked sensor when **all** of these hold,
and otherwise release the relay (real sensor connected):

1. a message on `mqtt-rva-heat/inject/json` has been *received* within `valid_s`
   seconds (watchdog on arrival time; a retained value after a reboot does
   not count until a new `seq` arrives),
2. `mode == "active"`,
3. `temp_c` is not `null`,
4. `mqtt-rva-heat/heartbeat` is not `offline` (LWT).

Clamp `temp_c` to the hardware range (the QAC31 injector covers +20 … −35 °C).
`heartbeat` is re-published every cycle since v0.24, so it also tracks a
stalled control loop, but the arrival-time watchdog above is the primary guard.

Command topics (from HA, a slider or `mosquitto_pub`; all retained on the MQTT RVA Heat side via saved config):

| Topic | Payload | Effect |
|---|---|---|
| `mqtt-rva-heat/cmd/offset` | float | Manual Influence offset (Påverkan) |
| `mqtt-rva-heat/cmd/mode` | `shadow` \| `active` | Publication-only marker |
| `mqtt-rva-heat/cmd/setpoint` | float 5–30 | **Manual** target room temperature. Clears the schedule (manual wins) unless followed by `cmd/next_target` |
| `mqtt-rva-heat/cmd/next_target` | JSON | The scheduled next target. `{"target_c": 23.0, "at": "05:30"}` recurs daily; `{"target_c": 23.0, "deadline": "2026-12-24T05:30"}` is one-shot. Invalid payloads are ignored, the previous schedule stands |

Subscribable roles (configured in the UI): outdoor temperature, indoor
temperature, heating supply/return (T1/T2), district heating flow (l/h), power
(kW), tap water flow (m3/h). Any role left empty simply stays unlogged, and if
the outdoor temperature topic is empty, Open-Meteo's current temperature is used.


---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
