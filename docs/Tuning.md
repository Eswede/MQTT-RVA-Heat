# Configuration (`auto`)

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

---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
