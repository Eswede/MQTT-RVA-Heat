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

### The room sensor is wireless and stays that way (v1.7.0)

A wired room sensor will never be installed. The one in use is a Zigbee
device that reports on change: measured **0.2 C resolution** and a **median
50 minutes** between samples (`zigbee2mqtt/Matsal-Kok`). Everything in the
regulator must therefore work *without* fine room resolution.

Two defaults were wrong for that sensor:

* **`avg_window_s` was 1800 s (30 min).** At a 50-min cadence that window
  holds 0-1 samples, so the requirement `len(hist) >= 2` failed and the
  regulator fell back to the **momentary** quantised value - 0.2 C straight
  into `k_p`. It is now **10800 s (3 h)**, which gives 3-4 samples. For a
  house with a 48 h time constant, three hours of filtering is nothing.
* **`learn_slope_max_c_h` was 0.3 K/h.** One 0.2 C step inside a 45-minute
  window *is* 0.27 K/h, so the threshold meant "one quantum step 20 minutes
  ago". That is why the 14 Dec log showed `kamin/ugn?` three times in 53
  minutes (06:47, 07:30, 07:40) - three firings of the sensor's quantisation,
  not three fires. It is now 0.8, **and** `auto_regulate` puts a floor under
  it:

```
floor = 2.5 x room_res_c / (slope_window_s / 3600)     # 0.67 K/h at 0.2 C, 45 min
```

so the threshold can never be set below what the sensor can resolve. The
floor drops automatically with a better sensor (0.0625 C gives 0.21 K/h, and
`learn_slope_max_c_h` applies again), and `room_res_c = 0` disables it.

**Small decisions are filtered, large ones are not.** The fireplace episode
and its deflection are judged on the **momentary** room value; bias (+/-0.3 K)
sees the 3 h mean `ar`. A fireplace lift is at least 0.6 K = three quanta, so
quantisation drowns, but a 3 h mean would open the episode an hour late. The
deflection is also applied *before* the deadband early-return - otherwise a
2.4 K excursion with a filtered error of 0.0 would drop the whole deflection
while the heating kept running.

This is why the design goes the way it does: the fireplace episode is
**level**-based and needs no slope at all, and `commission_curve()` works on
daily averages. Neither depends on room resolution. The slope guard is now
only a coarse backstop for the falling flank.

### `influence` is not the correction (v1.6.1)

`influence = inject - ute` is the **sum** of

```
influence = offset_c + koldfaktor_gain x windchill + solar_gain x rad/100
            + pre_gain x forecast_drop  -  corr
```

The regulator is only the last term.

**Read the config before reading the number.** With `offset_c = 0`,
`koldfaktor_gain = 0`, `solar_gain = 0` and `pre_gain = 0` - which is the
current configuration - `influence = -corr` *exactly*, and there is no wind
term, no solar term and no offset. The same series means something completely
different depending on the gains, which is the whole point of the breakdown.

Measured over 8-13 Dec (991 samples of `sensor.mqtt_rva_heat_influence`):
|influence| was above 3 K **40.6 %** of the time, above 5 K 24.4 %, and
peaked at **8.14 K** - while `max_correction_c` was 3.0. Those two facts
cannot both be true for a zero-gain config, so the series proves neither side:
either the gains or the ceiling were different that week. (The series also
stops after 11 Dec - 2 samples on the 12th, 1 on the 13th - because with all
gains at zero and a steady `corr` the value never changes, and Home Assistant
writes no new row. A flat sensor is not a broken sensor.)

The Home page now prints the breakdown, and the parts are published as JSON on
`inject/parts` so they can be charted. This matters for commissioning. If
`koldfaktor_gain` is turned up, a wind chill moves the curve on its own, and
`commission_curve()` will see that as noise in the band memory. It matters for
the band index too: `auto_regulate` now takes a `band_ref` so the memory is
keyed on **whatever actually drives the curve**. With `koldfaktor_gain = 0`
the RVA only ever sees `ute`, so two days with the same `ute` and different
wind must land in the same band - indexing on the cold factor would file them
apart and teach them different things about the same plant.

### Two loops, not one (v1.6.0)

The goal is that the RVA **itself** carries the curve, so the regulator only
has to gas and brake a little. Those are two loops with different authorities
and different timescales:

| | Who | How often | Size |
|---|---|---|---|
| The curve (S1 + row 64) | you, on the unit | once per season | 1-4 K |
| Gas / brake | the regulator | minutes to hours | +/-1-2 K |
| Fireplace deflection | the regulator | episodes | up to +/-10 K |

**We can only shift the curve in parallel.** We fake an outdoor temperature,
and `TVw = 20 + (S1/10) x (20 - TAgem)`, so an offset in `inject` gives
`dTVw = 0.75 x (S1/10) x d-inject` - a constant shift, independent of outdoor
temperature. **The slope lives in row 60 (section 3.15) and must be set on the
unit.**

`commission_curve()` reads the learned band memory and turns it back into the
RVA's own parameters:

| Row | What | Register |
|---|---|---|
| 60 | slope S1 (x10; 13 = 1.30) | 3.15 |
| 64 | parallel shift, -4.5...+4.5 K | 4.14 |

With `corr = a + b x (20 - TAgem)` the controller's own formula becomes
identical to the RVA's when `P = 0.75 x S x a` and `S' = S x (1 + 0.75 x b)`:
a constant part is a parallel shift, a temperature-dependent part is a slope.

If the memory does not tilt (`|dS1| < 0.5`) only row 64 is moved, and
`P = 0.75 x S x mean(corr)` - the house is then right across the whole range.
If it does tilt, rows 60 and 64 move as a **pair**, and the straight line's
intercept becomes P. Because that intercept is the value at `TAgem = 20 C` -
easy to misread - the function always returns a table of what the change does
at -20...+5 C outdoor. Negative delta means a lower supply temperature.

Validated against the known error: a flat band memory at -1.33 C gives
**row 64 = -1.3 K** across the range, which is exactly the standing error we
measured (`room = 21.94 + 0.092 x outdoor`, about 2 400 kr/yr). The tool also
reports `left_for_regulator_k`: what remains for gas and brake once the curve
is commissioned.

### A new default never reaches an old install (v1.7.2)

`load_config()` fills in **missing** keys and nothing else. Once a key exists
in `config.json`, whatever value it holds wins forever - so changing a default
in code does nothing for anyone already running. Found on the 14 Dec config,
which still carried `avg_window_s: 1800`, `learn_slope_max_c_h: 0.3` and
`max_correction_c: 3.0` days after v1.7.0 and v1.4.1 shipped: both fixes were
in the image and neither was in effect.

Three values are now migrated at start-up, and only when they hold **exactly
the old default**:

| Key | Old | New | Why |
|---|---|---|---|
| `max_correction_c` | 3.0 | 10.0 | old code allowed +/-2.9 K supply, not +/-9.75 K |
| `avg_window_s` | 1800 | 10800 | 30 min held 0-1 samples at a 50-min cadence |
| `learn_slope_max_c_h` | 0.3 | 0.8 | 0.3 K/h was inside the sensor's 0.2 C quantisation |

A hand-set value is never touched - 900 s stays 900 s. The pattern is the same
one used for `power_backup_kw -> power_tap_kw` (v1.3.0) and for
`max_correction_c` (v1.4.1), and the reason is the same: **an old default is
not a setting.** Every migration logs the old value, the new value and why.

### A curve cannot explain everything (v1.7.2)

`commission_curve()` now refuses to commission a band memory that a straight
line in `(20 - koldfaktor)` cannot describe. A real curve error **is** a
straight line: too much or too little heat, possibly growing with cold. A
memory that instead says *"we need more heat at -15 C than at -10 C"* is not a
curve error - no setting on rows 60/64 can produce it. It is a memory that
learned from fires and broken guards.

The test is the **residual**, the mean distance to the best-fit line:

| Memory | Residual |
|---|---|
| healthy, flat (the measured -1.3 K) | 0.01 K |
| healthy, tilted | 0.06 K |
| the 14 Dec config | **1.17 K** |

Twenty to a hundred times the healthy value, so the threshold (0.8 K) is not a
tuned number - anything between 0.1 and 1.0 gives the same verdict. The
**spread** is deliberately *not* part of the test: a genuine tilt has a large
spread by definition (1.8 K in the tilted test case), and rejecting large
spreads would block exactly the job the tool exists to do.

With an inconsistent memory the tool returns `mode: none`, an empty supply
temperature table, and says so; the dashboard shows the warning **instead of**
a suggestion. On the 14 Dec config the unguarded tool would have recommended
**row 64 = -0.8 K** from a memory containing the 12 Dec fire - a number that
would have been entered on the unit, where the regulator cannot reach it once
it is wrong.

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
