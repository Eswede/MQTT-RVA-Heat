# Eco and failsafe

## Eco schedule & eco mode (v0.23)

Eco mode is built on one principle: **HA sends intent, MQTT RVA Heat owns
execution and every failure mode.** HA never ramps a setpoint minute by
minute; it publishes the current target and, at every scheduled transition,
the next one. MQTT RVA Heat then:

1. **Waits** and regulates toward the current setpoint.
2. **Starts the recovery by itself** (optimal start): when
   `now + (gap / k_upp + margin) >= deadline` it switches the setpoint to the
   next target internally. `gap` is the room's distance to the next target,
   `k_upp` is the house's heating rate (K/h) for the current wind-chill band,
   `margin` is 15 min. No HA pulse is needed, so **the return from a night
   setback survives HA being down**.
3. **Fails warm**: a one-shot deadline that passed more than
   `fallback_grace_s` (2 h) ago without a new target drops the schedule and
   sets the setpoint to `fallback_target_c` (23°) with a loud log line. Daily
   `at`-times can never pass permanently, so "away/vacation without a
   schedule" is untouched.

### Failure modes

| Failure | Result | Protection |
|---|---|---|
| HA dies after "night 19°" | – | MRH has `next_target 23@05:30` and recovers alone |
| HA dies, one-shot deadline passes | warm house | After 2 h grace: setpoint → `fallback_target_c` + log line |
| Eco with no pending deadline (vacation) | – | No pending deadline = no fallback: the low setpoint stands |
| MQTT broker / MRH restart | – | Retained commands + config persistence restore everything |
| Invalid value (target 35°, bad JSON, past deadline format) | – | Clipped or ignored; the previous schedule stands |
| Manual slider / "away" in HA | wins | `cmd/setpoint` alone clears the schedule until the next scheduled transition |

### Home Assistant guide

At every **scheduled** transition, publish the new setpoint **and** the next
scheduled target, in that order (setpoint first, then next_target; a lone
setpoint clears the schedule):

```yaml
automation:
  # Weekday rhythm: home 05:30 -> job 08:00 -> home 16:30 -> night 23:00
  - alias: "MRH hemma 05:30"
    trigger: [{ platform: time, at: "05:30:00" }]
    action:
      - service: mqtt.publish
        data: { topic: "mqtt-rva-heat/cmd/setpoint", payload: "23.0" }
      - service: mqtt.publish
        data:
          topic: "mqtt-rva-heat/cmd/next_target"
          payload: '{"target_c": 19.0, "at": "08:00"}'

  - alias: "MRH jobb 08:00"
    trigger: [{ platform: time, at: "08:00:00" }]
    condition: [{ condition: time, weekday: ["mon","tue","wed","thu","fri"] }]
    action:
      - service: mqtt.publish
        data: { topic: "mqtt-rva-heat/cmd/setpoint", payload: "19.0" }
      - service: mqtt.publish
        data:
          topic: "mqtt-rva-heat/cmd/next_target"
          payload: '{"target_c": 23.0, "at": "16:30"}'

  - alias: "MRH natt 23:00"
    trigger: [{ platform: time, at: "23:00:00" }]
    action:
      - service: mqtt.publish
        data: { topic: "mqtt-rva-heat/cmd/setpoint", payload: "19.0" }
      - service: mqtt.publish
        data:
          topic: "mqtt-rva-heat/cmd/next_target"
          payload: '{"target_c": 23.0, "at": "05:30"}'
```

For **manual** changes (leaving for a weekend, coming home early) publish
only `cmd/setpoint` — the schedule clears, the house follows your value
until the next scheduled transition sends a new pair:

```yaml
script:
  et_borta:
    sequence:
      - service: mqtt.publish
        data: { topic: "mqtt-rva-heat/cmd/setpoint", payload: "19.0" }   # no next_target
  et_hemma:
    sequence:
      - service: mqtt.publish
        data: { topic: "mqtt-rva-heat/cmd/setpoint", payload: "23.0" }
```

The *MQTT RVA Heat Nästa mål* sensor (auto-discovered) shows the pending target
with `eta_s` (estimated recovery time) and `deadline_iso` as attributes —
useful for a dashboard card and for an alert when a fallback fires.

### Configuration (`auto`)

| Key | Default | Meaning |
|---|---|---|
| `next_target` | `null` | The active schedule (`{"target_c", "at"}` or `{"target_c", "deadline"}`); set via MQTT, persisted |
| `fallback_target_c` | 23.0 | Fail-warm setpoint when a one-shot deadline passes without a new target |
| `fallback_grace_s` | 7200 | Grace before the fallback fires |
| `prewarm_margin_s` | 900 | Safety margin on the recovery-time estimate |
| `k_upp` | see below | Heating rate (K/h) per wind-chill band |

`k_upp` is seeded from the 2026-12-01 setback test (heating fully off at
+4 °C outdoors: house cooled 0.32–0.37 K/h, recovery at 9–10 kW ≈ 0.7–1.0
K/h): `{"5": 0.7, "0": 0.6, "-5": 0.5, "-10": 0.4, "-15": 0.35, "-20":
0.3}`, interpolated between bands and clamped conservatively outside the
table (colder = slower = earlier start). These are estimates: adjust in
`data/config.json` as measured recovery data accumulates. `k_upp` is **learned online** from observed recoveries (v0.26, review point #7).

### Migration notes

- v0.23 includes all of v0.22 (bias learning frozen in shadow, 2 h settle
  freeze after every setpoint change — which is what makes scheduled
  transitions safe for the bias memory, flow-gated T1 network-fault guard,
  split tap-stop backup threshold).
- If you previously pushed the setpoint every minute from HA: stop. Send
  transitions only. The old per-minute ramp is superseded by optimal start.
- Nothing here controls the substation while MQTT RVA Heat runs in `shadow`
  mode: the schedule is dry-run, but the log lines (`schemabyte`,
  `FELSAKER FALLBACK`) show exactly what it *would* do.


---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
