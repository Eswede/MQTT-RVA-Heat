# How it works

## How it works

The injection brain runs one formula (all parameters tunable in the web UI):

```
Inject = outdoor
       + offset
       + windchill_gain * (windchill - outdoor)   # only when windchill is colder
       + solar_gain * radiation / 100             # W/m2, warms the signal
       + pre_gain * (forecast_temp(pre_hours) - outdoor)  # weather front lookahead
       clamped to [inject_min, inject_max]
```

With all gains at zero, Inject equals the real outdoor temperature and
Influence is 0: a safe starting point. Every term is visible in the UI so you
always know why the signal moves.

**Influence** = Inject minus real outdoor temperature, the same vocabulary as
a commercial controller, so both can run in parallel all winter for A/B comparison.

Optionally, a self-learning room controller (`auto`, off by default) nudges
Inject toward a target room temperature: a P-term on the filtered room error,
a learned bias per wind-chill band (slow integral), and a fast inner loop on
the measured district-heating power. **Sign convention (v0.18)**: a positive
correction means *increase heat demand* and is applied as `Inject − corr`,
because the substation's heating curve is falling: a higher faked outdoor
temperature means less heat. Balance learning and the power loop are paused
during tap-water stops. **DHW gate (v0.19)**: the primary tap indicator is
the wmbus tap-water meter (`auto.tapflow_skip_m3h`, radiator load reads 0);
the primary-flow test (`auto.flow_skip_lh`) is retired after deep-cold
radiator flow (300–340 l/h) caused an hour of false tap stops, and fjv power
> `auto.power_skip_kw` (17–33 kW peaks vs radiator p95 = 7.2 kW) remains as
backup. The inner power loop never opposes the room error (direction guard,
v0.19), and learning is paused during events the radiators cannot explain:
room-temperature slope beyond `auto.learn_slope_max_c_h` (open window /
fireplace) and district-heating network faults detected as a T1 dip beyond
`auto.netfault_drop_c` under the hourly median.


---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
