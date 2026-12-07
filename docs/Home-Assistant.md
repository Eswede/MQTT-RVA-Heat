# Home Assistant guide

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

---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
