# Plant model

The replay harness needs a model of the house and of the delivery chain, so a
regulator change can be evaluated offline — 30 days of reality in a few
seconds — instead of costing a week and 400 kWh per experiment. This page
records what has been **measured** on the real installation, what is still
**assumed**, and how to reproduce every number.

The house: 140 m² in Borlänge, district heating, a Siemens RVA substation and a
QAC31 outdoor sensor that two different boxes have emulated — Ngenic first, MRH
later.

## The chain

```
MRH Inject ──► [RVA curve] ──► T1 (primary supply) ──► [HX + radiators] ──► P ──► [envelope] ──► T_room
   ▲                                                                                              │
   └──────────────────────────── auto_regulate() ◄────────────────────────────────────────────────┘
```

Only `Inject` is ours to command. Everything else must be modelled. The
secondary side (the house's own loop) is not measured yet; see
[what is still missing](#what-is-still-missing).

## 1. The actuator: Inject → primary supply

Ngenic emulates the QAC31 with what it calls **inject**, i.e. the same variable
MRH publishes as `mqtt-rva-heat/inject/temp_c`. Inside the Ngenic controller it
is `inject = outdoor + influence`, and `influence` is exposed to Home Assistant.
That makes three weeks of Ngenic operation an open-loop identification
experiment on the same physical path MRH will use: the faked outdoor
temperature was swept over **−12.8 … +22.9 °C** while supply, return, flow,
power and room temperature were logged.

Fitting primary supply against *both* outdoor temperature and influence
separately (5-minute means, 2026-11-22 → 2026-12-09, n = 2149 samples with
return below 50 °C):

```
T1 = 66.0 − 1.48·outdoor − 0.70·influence        R² = 0.62
```

The coefficients are not equal even though they act on the same input. That is
expected and does not weaken the conclusion: `influence` is a cloud-computed
control output sampled irregularly, so its fast component is attenuated in a
regression against a slow follower, while `outdoor` moves on the seasonal
timescale. **Read −0.70 as a lower bound on the static gain; −1.48 on
`outdoor` is the better estimate of the curve slope** (section 6).

### Lag scan

Supply responds to `influence` **immediately** — best fit at lag 0, monotone
decay after that. There is no slow actuator to model:

| Lag | Coefficient on `influence` | R² |
|---|---|---|
| 0 min | −0.93 | 0.657 |
| 15 min | −0.88 | 0.596 |
| 30 min | −0.76 | 0.484 |
| 60 min | −0.51 | 0.299 |
| 120 min | −0.24 | 0.182 |

(Lag scan run over all samples; the two-regressor fit above uses the
`return < 50 °C` subset.) Consequence for the harness: the actuator is
**quasi-static**. Put the dynamics in the envelope, not in the substation.

## 2. The curve

The controller forms its supply setpoint from the outdoor temperature through a
heating curve. Everything downstream depends on getting that curve right, so it
is fitted on the **year before Ngenic existed** (2026-01-01 → 2026-11-22),
where nothing was injecting anything and the controller ran bare.

### The curve is linear, and it matches curve `13` exactly

A full year of data (2026-01-01 → 2026-11-22, i.e. **before** Ngenic was
installed, so nothing was injecting anything) gives the bare controller curve:

```
T1 = 68,27 − 1,289 · outdoor        R² 0,778,  n = 5871
```

Slope **1,29 K/K** against a programmed `b = 13`, i.e. 1,30. Two independent
sources, same number, no fitting freedom left. The manual's remark that the
curve is "lätt böjd" describes the *published diagram*, where every curve is
clipped at the supply setpoint limitation — not a bend in the control law.

| Outdoor | −16 | −12 | −8 | −4 | 0 | +4 | +8 | +12 | +16 |
|---|---|---|---|---|---|---|---|---|---|
| Supply, median | 84,7 | 82,6 | 79,9 | 68,9 | 63,8 | 60,0 | 54,8 | 49,6 | 48,2 |

The measured ceiling is **≈ 92 °C** (max 92,95; p95 90,2 at −16), not 80 —
so the supply setpoint limitation on this unit is not at factory value.

> **Correction.** An earlier version of this page claimed the curve flattens
> below −2 °C and that Inject therefore has no authority there. That was an
> artefact of the Ngenic window: Ngenic was injecting *cooling*, holding the
> supply near 66–71 °C while the bare curve asked for 80+. The lever works on
> the cold side. See section 3b.

### The summer cut-off confirms `QAC31_HW_MAX_C`

Binned by injected outdoor temperature inside the Ngenic window, the supply
falls off a cliff between +18 and +22 °C (57,7 → 34,5 °C). That independently
confirms the hardcoded `QAC31_HW_MAX_C = 20.0` in `regulator.py`: above roughly
+20 °C of faked outdoor temperature the substation behaves as if it is summer
and stops heating. The constant was set from a datasheet; it is now measured.

## 3. The inject path is not one kelvin per kelvin

Measuring the Ngenic window (which has a known `influence` alongside the
supply) and separating the two drivers:

```
T1 = 65,3 − 1,84 · outdoor − 0,86 · influence      R² 0,69
```

If Ngenic's influence were applied as a pure offset on the outdoor sensor —
which is what the hardware does — the two coefficients would be equal. They are
not: influence acts at **about half** the strength of an equal change in real
outdoor temperature (ratio 0,47).

Two candidate explanations, and the harness does not care which is right:

- Ngenic's injector scales its offset somewhere in its own hardware, or
- `influence` in Home Assistant is not exactly the offset that reaches the
  controller.

**What matters for MRH:** our own injector maps temperature to resistance with
the QAC31 table, so *our* Inject should be 1:1. That makes MRH's lever roughly
**twice as strong per kelvin** as Ngenic's `influence`. Never copy a Ngenic
influence value into an MRH Inject value.

## 3b. Two "saturations" that were Ngenic's own clamps

Earlier drafts of this page reported that the supply was pinned near 72 °C and
power at 9,3 kW whenever the primary return passed 50 °C, and that Inject had no
authority there. That was wrong, and the reason is worth recording: Ngenic's
`influence` sat at its own **+24 / −13 °C limits 44 % of the time**. When a
controller's output is clamped, the *plant* looks saturated. On the bare curve
the supply reaches **92 °C** and the return of 54–55 °C is simply what a cold
house produces — not a ceiling the actuator cannot cross.

The lesson for the harness: never identify a plant limit from a window where a
controller was in saturation. Use the pre-Ngenic year.

## 4. Marginal power per Kelvin of Inject

The meter's own fields are consistent, so power is taken from physics rather
than from a regression: measured power / (`flow · ΔT · 1,163`) has a median
ratio of **0,995** and correlation 0,94.

```
P = 1,163 · flow · (T1 − T2) / 1000        [kW, flow in l/h]
```

At the observed flow of 108–170 l/h that gives **dP/dT1 = 0,13–0,15 kW/K**
(fitted independently: 0,130). Multiply by the curve slope:

| Lever | dT1 per K | dP per K |
|---|---|---|
| A clean 1:1 Inject (what MRH will have) | 1,29 K | **≈ 0,17 kW/K** |
| Ngenic's `influence` (half strength) | 0,65 K | ≈ 0,08 kW/K |

So one kelvin of MRH Inject is worth about 0,17 kW — roughly 0,2 kWh per hour of
injection. Modest, but it is the only lever there is, and it is enough: a 10 K
injection moves the supply by 13 K, which is the difference between the house
holding 23 °C and falling to 20 °C at −8 °C outdoors.

## 5. The envelope and the money

```
C · dT_room/dt = P − UA · (T_room − outdoor)
```

- `UA ≈ 0,16 kW/K`, measured directly as the slope of power against outdoor
  temperature over the pre-Ngenic year (`P = 3,34 − 0,162·outdoor`, n = 6377).
  That is ~1,2 W/m²K for 140 m² and it agrees with the earlier 0,152 kW/K.
- `C` is still not fitted. The ~48 h time constant in the tuning UI implies
  `C ≈ UA · τ ≈ 28 MJ/K` as a starting guess only.
- Acceptance criterion: reproduce `T_room` within **± 0,3 K** over the window with
  `P` as the only input. If it cannot, the harness must not judge a control idea.

### What the year says about consumption

| | Value |
|---|---|
| Metered energy 2026-01-01 → 2026-12-11 | **17 709 kWh** |
| Daily model, 301 days with data | `kWh/day = −28,4 + 5,00 · (T_room − outdoor)`, R² 0,908 |
| Cost at 1,30 kr/kWh | 1 K room ≈ 5,0 kWh/day ≈ 6,50 kr/day ≈ **2 400 kr/year** |
| Indoor temperature actually measured | **22,86 °C** (house mean; hall 1,1 K colder) |
| Curve `b = 13` is dimensioned for | **20 °C** room |

The house runs **2,9 K above** what its own curve is designed for, and that
overshoot is worth roughly **7 000 kr/year** at 1,30 kr/kWh. That, not the
injection cleverness, is where the money is: the curve is simply set too high
for this building. Ngenic never touched it — it could only inject against it.

## 6. RVA settings

Controller: **Siemens RVA36.531** (district-heating variant, "VILLATVÅAN och
VILLATREAN" handbook). On this family the curve is entered as **slope × 10**:
the manual's standard value 12,5 corresponds to slope 1,24.

| Setting | Value |
|---|---|
| Heating curve (slope) | `13` → **1,30 K supply per K outdoor** (standard is `12,5` = 1,24) |
| Night setback | none |
| Room compensation | none |
| Other adjustments | none |

That confirms the scale. The programmed **1,30** sits inside the plausible range
of the fitted slope, but see the damping note below: the estimate moves between
1,4 and 2,0 depending on how the controller's outdoor-temperature damping is
modelled, so the two sources agree in size — not to 14 %.

### Three things in the manual that the model must respect

1. **The x axis is "blandad utetemperatur"** — the controller's *damped*
   outdoor temperature, not the raw sensor. This is measurable, and it matters.
   Filtering the outdoor series with a single pole and refitting:

   | Damping τ | R² | Slope on outdoor | Diurnal residual span |
   |---|---|---|---|
   | 0 (raw) | 0.660 | −1.77 | 6.6 K |
   | 1 h | 0.682 | −1.84 | 4.8 K |
   | **3 h** | **0.693** | −1.92 | **3.9 K** |
   | 4 h | 0.691 | −1.95 | 3.6 K |
   | 8 h | 0.677 | −2.05 | 4.5 K |

   So τ ≈ **3–4 h**, and half the apparent diurnal error disappears once it is
   modelled. Two consequences: the model needs this filter, and the slope
   estimate is **not** independent of it — which is why 1,30 versus the fitted
   1,4–2,0 cannot be called agreement to 14 %. A step test settles it.
2. **Row 71 "Adaption reglerkurva"** (0 = inactive, 1 = active) makes the
   controller *self-adapt the curve*, with an adaptation sensitivity that acts
   below +4 °C. Factory default is active. If it is active on this unit there
   **is** a second, slow controller inside the RVA and the "fixed curve"
   assumption is wrong — it would also help explain why the measured slope
   sits 14 % above the programmed one. **Must be read off the unit.**
3. **Supply setpoint limitation (rows 69/73, factory 80 °C)** — the data says
   the limit is near **80 °C** (max observed 80,8; p98 at deep cold 79,3), i.e.
   probably still at factory value. It is *not* what produces the ~71 °C
   plateau; that is the bent curve. Worth confirming anyway, because it caps
   the top of the range.

### No time program is visible in the data

The Siemens factory time program is comfort 20 °C 06:00–22:00 and economy
18 °C the rest of the day. A night setback would show up as a *rectangular*
step in the supply around 22:00 and 06:00. After removing the outdoor and
Inject dependence, the residual has a **smooth diurnal shape** — +3.6 K around
noon, −3.0 K around midnight — with no step at either boundary. That is the
signature of the damped outdoor temperature (item 1), not of a time program, so
the owner's "no night setback" is supported by the data.

So the actuator is:

```
T1* = clamp(curve(damped(Inject)), T1_min, T1_max),  possibly adapted slowly by row 71
```

Do not treat the "+14 %" as noise until rows 69, 70, 71 and 73 have been read.

## 7. Actuation started 2026-11-27, not on install day

Ngenic was installed 2026-11-22 13:37, but `influence` had **no effect** on
supply for the first days. Fitting each day separately:

| Day | Coefficient on `influence` | R² | Influence span |
|---|---|---|---|
| 2026-11-25 | +0.03 | 0.16 | −3 … +14 |
| 2026-11-26 | −0.00 | 0.00 | −3 … +11 |
| 2026-11-27 | −0.15 | 0.70 | +2 … +19 |
| 2026-12-03 | −1.24 | 0.76 | −7 … +24 |
| 2026-12-06 | −1.39 | 0.78 | 0 … +24 |

Influence swept 17 K on 25–26 November without moving the supply at all. Any
before/after comparison that includes 22–26 November is therefore measuring the
commissioning period, not the controller.

## 8. What is still missing

1. **A fresh export** (1-minute, through today) to confirm nothing changed
   after 2026-12-09, when the house was handed back to shadow mode.
2. **The secondary side** (`sec_fram_c` / `sec_retur_c`, already in the MQTT
   contract, sensors not yet installed). Not needed for the model — `P` on the
   primary side is what the house feels — but it separates "the substation is
   throttling" from "the radiators cannot dump more", and it turns the return
   ceiling into a real radiator model instead of an empirical clamp.
3. **A step test** with nobody at home: drop `Inject` by 5 K for ~5 h. A step
   identifies `C` and `UA` far better than 23 days of natural variation.
4. **Rows 69/70/71/73 on the RVA36.531**: supply setpoint limit, building
   type, and — most important — `Adaption reglerkurva`. Factory default is
   active, which would mean a slow second controller inside the substation.
   The curve scale (`13` = 1,30) is now confirmed against the manual.

## 9. Reproducing the fit

```python
import pandas as pd, numpy as np

df = pd.read_csv("history.csv")                  # HA export: entity_id,state,last_changed
df["ts"] = pd.to_datetime(df.last_changed, utc=True, errors="coerce")
df["num"] = pd.to_numeric(df.state, errors="coerce")
piv = {e: g.drop_duplicates("ts").set_index("ts").num
       for e, g in df.groupby("entity_id")}
F = pd.DataFrame(piv)
F.index = F.index.tz_convert("Europe/Stockholm")

D = pd.DataFrame({
    "outdoor": F["sensor.ute_temperature"],
    "influence": F["sensor.ngenic_controller_ngenic_influence_controller"],
    "supply": F["sensor.fjv_temperature_in"],
    "return": F["sensor.fjv_temperature_out"],
    "power": F["sensor.fjv_effekt"],             # already kW
}).resample("5min").mean().dropna()

D = D[(D.power > 0) & (D.power < 20) & (D["return"] < 50)]
X = np.column_stack([np.ones(len(D)), D.outdoor, D.influence])
b, *_ = np.linalg.lstsq(X, D.supply.values, rcond=None)
print(b)      # -> [66.0, -1.48, -0.70]
```

Data period 2026-11-22 → 2026-12-09. `sensor.fjv_effekt` is in kW;
`sensor.fjv_power` is a second, noisier power source from the same meter.

---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
