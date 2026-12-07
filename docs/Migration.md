# Migration notes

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
