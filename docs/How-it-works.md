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
during tap-water stops. **DHW gate (v1.3.0)**: the *primary* indicator is now
the district-heating power spike — `auto.power_tap_kw` (12 kW): without a
storage tank the tap water is an instantaneous load in the heat exchanger
(20–58 kW at 385–1072 l/h, 7.6 % of the daily energy), while space heating
needs ~4 kW. The wmbus tap-water meter is a *support* condition only
(`auto.tapflow_skip_m3h` **and** power above `auto.power_skip_kw`), because it
meters **all** water: over 6 measured days 73 % of its flow minutes had
primary power below 8 kW, and the flow reading at those minutes (0.45 m3/h)
is indistinguishable from a real hot-water draw (0.70). The older rule gated
74 min/day; this one gates 23 min/day and misses none of the 34 measured
draws. If the water meter is missing the 8 kW floor applies alone, and if the
power meter is missing the flow reading is the only signal left. The
primary-flow test (`auto.flow_skip_lh`) stays retired after deep-cold radiator
flow (300–340 l/h) caused an hour of false tap stops. The inner power loop never opposes the room error (direction guard,
v0.19), and learning is paused during events the radiators cannot explain.

**Fireplace / sun (v1.4.0) is an episode, not a slope.** The slope test
(`auto.learn_slope_max_c_h`) only sees the *flank*. Measured on 12–13 Dec:
the stove was lit around 15:45, the room sat at 24.1–24.75 °C for **12.4 h**
above the deadband, and the slope during that plateau was ~0. The slope guard
logged six short windows and paused 3 of 62 learning ticks; bias learned
−3.00 °C (the negative clip) from an error the injector did not cause.
With the episode it pauses 46 of 62 and bias moves −0.32 °C. So:

| Key | Default | Meaning |
|---|---|---|
| `auto.kamin_lift_c` | 0.6 | room above setpoint + deadband ⇒ outside our control |
| `auto.kamin_confirm_s` | 1800 | must hold 30 min before the episode opens |
| `auto.kamin_release_s` | 1800 | released only after 30 min back inside the deadband |
| `auto.kamin_max_s` | 43200 | 12 h cap — a real overheat must still be learned down |
| `auto.kamin_solar_wm2` | 15.0 | solar forecast above this just renames the log line to “sol eller kamin/ugn?” |

There is **no `kamin_on` role and no MQTT toggle**. A manual switch can be left
on (a retained `1` for hours) and then pauses learning for nothing. The
episode opens and releases itself from the room temperature. The cap matters:
a real overheat (our bias is too high) never returns to the deadband on its
own, so after 12 h the episode releases and the bias is learned down as
normal. A stove returns. It is the time constant, not the slope, that
separates them.

### How much can we actually move the supply temperature?

`corr` is the number of degrees we fake the outdoor temperature by
(`influence = inject - ute`). The RVA turns that into supply temperature
through the curve and the TAgem blend:

```
dTVw = -corr x 0.75 (row 70 = 1, so 3/4 TAakt + 1/4 TAged) x 1.30 (S1 = 13)
```

So `auto.max_correction_c = 10.0` is **+/-9.75 K of supply temperature**, and
the old 3.0 was +/-2.9 K. Measured on 12 Dec, Ngenic moved TVw from 38 to
19 C (primary flow 180 -> 14 l/h) while the stove burned - 19 K. Three
degrees of authority could not close a radiator.

Two things follow, and they are easy to confuse:

* **`max_correction_c` is the ceiling, not the strength.** With `k_p = 0.5` a
  2 K room error asks for only 1 K. Raising the ceiling does nothing on its
  own.
* **It is `bias` that reaches the ceiling**, one `auto.learn_rate` step per
  `auto.learn_interval_s` - which is exactly why the fireplace episode above
  had to be fixed first. Without it, a stove winds the band memory to the
  clip and the raised ceiling just makes the wound deeper.

`auto.max_power_correction_c` (3.0 K) is separate on purpose: the inner power
loop works in minutes, not hours, and must not inherit the new 10 K.

### What the regulator must not get wrong (v1.5.0)

Three properties, each measured on the 7-13 Dec series:

**The memory must be continuous.** Band lookup used to be
`bands[int(kold // 5) * 5]` - a step function. `kold` -5.1 took band -10's
value and -4.9 took band -5's, so every band boundary was a **jump** in the
correction. With `k_p = 0.5` against up to 10 K of memory, a night drifting
across -5.0 C could step the supply temperature several degrees. `_bias_at`
now interpolates linearly between the band's lower edge and the next band, so
the curve is continuous; at `frac = 0` it returns the band's own value, so
anything stored exactly on a boundary is unchanged. Outside the learned range
it tapers toward 0 (unknown band = no learned correction).

**The integrator must not wind.** If the correction already sits on the
ceiling in the direction the error points, `bias` stops integrating. Clipping
alone - the old behaviour - means every extra tick during a long excursion is
a debt to be repaid over weeks once the ceiling goes to 10 K.

**A disturbance needs a real response, not a pause.** Pausing learning during
a fireplace episode is necessary but not sufficient: with `k_p = 0.5` a 1.7 K
overshoot asks for 1 K. Ngenic took 19 K of supply temperature. So while an
episode is open the regulator deflects:

```
corr = -min(max_correction_c, kamin_deflect_gain x (ar - bor))
```

with `auto.kamin_deflect_gain = 5.0`, i.e. **-8.5 K** at 1.7 K over setpoint,
capped at the ceiling. The deflection sits **outside** `bias`, so it can never
be learned and it disappears the moment the episode releases. It only ever
reduces heating, never increases it.

The solar forecast cannot *detect* the stove. It is global horizontal
irradiance — 25–50 W/m² in a Borlänge December — which is below the
±1.5 kW noise of the energy balance, and 12–13 Dec shows a 6 h +1 K
excursion on a sunny afternoon that is indistinguishable from a second fire.
But the action is identical either way: the room temperature is not caused by
our `inject`, so bias must not learn. District-heating network faults are
still caught by the T1 dip beyond `auto.netfault_drop_c` under the hourly
median.


---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
