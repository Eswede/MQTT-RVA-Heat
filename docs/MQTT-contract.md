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
| `mqtt-rva-heat/sec/fram_c` | float, retain | **Secondary** supply temperature (house loop, RVA → radiators). Fed by the sensor owner, not by MRH — see [Secondary side](#secondary-side-v12) |
| `mqtt-rva-heat/sec/retur_c` | float, retain | **Secondary** return temperature (radiators → RVA) |
| `mqtt-rva-heat/sec/delta_k` | float, retain | `fram_c − retur_c` in K. Derived by MRH every cycle while both inputs are fresh |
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

### Secondary side (v1.2)

Two different sides of the plant, do not mix them up:

| Side | Roles | What it is |
|---|---|---|
| Primary | `t1_c`, `t2_c`, `fjv_*` | The district heating network, read by the Kamstrup meter |
| Secondary | `sec_fram_c`, `sec_retur_c` | The house's own loop: what the RVA substation sends to the radiators |

Secondary supply/return is the pair that reveals whether the radiators can
actually *deliver* the power: at constant supply temperature the emitted power
falls as the return temperature rises. That is the measurement behind "the
house has a power ceiling", so it is worth logging before the control work
continues.

**The topics are producer-agnostic.** MRH never invents these values; exactly
one producer publishes them, and the producer may be swapped without touching
MRH:

```text
today   Zigbee/Home Assistant  → mqtt-rva-heat/sec/fram_c
tomorrow ESP32 + DS18B20       → mqtt-rva-heat/sec/fram_c   (same topic)
```

Two ways to connect a sensor whose own topic is something else:

1. **Bind it in `/setup`** — set the role's topic to the sensor topic
   (`zigbee2mqtt/panna|temperature`). MRH subscribes there, uses the value and
   *mirrors it forward* to `mqtt-rva-heat/sec/fram_c`, but only when a **new**
   value arrives. A blind repeat every cycle would keep a dead value looking
   alive forever. If the role already points at the contract topic, nothing is
   mirrored (MRH must never publish to a topic it subscribes to — its own echo
   would defeat the silence detection).
2. **Publish the contract topic yourself** from an HA automation or template.

```yaml
# Home Assistant: mirror a Zigbee sensor to the MRH contract (option 2)
- alias: "MRH sekundar fram"
  trigger:
    - platform: state
      entity_id: sensor.panna_framledning
  action:
    - service: mqtt.publish
      data:
        topic: "mqtt-rva-heat/sec/fram_c"
        payload: "{{ states('sensor.panna_framledning') }}"
        retain: true
```

**Freshness contract.** Discovery sets `expire_after = plant.expire_after_s`
(default 1800 s) on all three entities, so HA shows *unavailable* instead of a
frozen number. The window is intentionally longer than the 180 s used for
`inject`/`influence`: a battery sensor reports sparsely on purpose and can be
silent for many minutes without being broken. A value older than the same
window is not written to SQLite either (`sample_max_age`), and `sec/delta_k`
stops being published as soon as one of its two inputs goes stale.

**Retained is not a measurement (v1.2.6).** MRH now ignores role messages that
arrive with the `retain` flag set on the *delivery*. That flag is 1 only when
the broker re-sends a stored message because a client just subscribed
([MQTT-3.3.1-8/-9](https://docs.oasis-open.org/mqtt/mqtt/v3.1.1/os/mqtt-v3.1.1-os.html#_Toc398718053));
a normal publish to an already-subscribed client always arrives with `retain=0`.

Without that rule a forgotten retained value became a phantom sensor: it was
re-delivered on every reconnect, stamped with the arrival time, and looked
fresh for the whole `expire_after` window — then vanished, and came back at the
next restart. It is the same trap `expire_after` exists to plug, on our own
inputs. The injector side already had the rule (*"a retained value after a
reboot does not count until a new `seq` arrives"*); now both sides do.

Make sure your producer **publishes on change**, not only once with `retain`:

```yaml
# right: a real publish on every change (arrives with retain=0)
trigger: {platform: state, entity_id: sensor.panna_framledning}
# wrong: publishing once with retain and expecting MRH to trust it later
```

Clear a leftover with an empty retained message:

```bash
mosquitto_pub -h <broker> -t "mqtt-rva-heat/sec/fram_c" -r -n
```

MRH logs one warning per topic when this happens, naming the topic and the
command that clears it.

**Observation only.** These roles are not inputs to `compute_inject()` or
`auto_regulate()`. They are logged to `/data/samples.db` and exposed to Home
Assistant; the regulator is unchanged.


---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
