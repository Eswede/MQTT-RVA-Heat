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

## 2. The curve has three regimes, not one slope

Primary supply binned by `Inject` (= outdoor + influence). This is the shape a
model must reproduce:

| Inject | n | Supply | Return | Regime |
|---|---|---|---|---|
| −14 … −2 °C | 790 | **~71 °C** (flat) | 45–49 °C | **Plateau** — supply stops rising however cold it is faked |
| −2 … +18 °C | 1063 | 67.5 → 57.7 °C | 42 → 30 °C | **Slope** — this is where authority lives |
| +18 … +22 °C | 50 | **34.5 °C** | 28.7 °C | **Cliff** — the controller drops to its minimum |

The cliff sits at +18…+20 °C, which independently confirms the hardcoded
`QAC31_HW_MAX_C = 20.0` in `regulator.py`: above roughly +20 °C faked outdoor
temperature the substation behaves as if it is summer and stops heating. The
constant was set from a datasheet; it is now also measured.

### The curve is bent, and the bend is the whole story

The manual's diagram has two properties worth more than any fitted number: the
curves are **not straight** (Siemens' own documentation says „reglerkurvan är lätt
böjd”, which is why equivalent straight lines are published alongside), and
they flatten towards cold outdoor temperatures.

Two independent anchors:

| Anchor | Source | Value |
|---|---|---|
| Curve `12,5` at outdoor −30 °C | the controller's manual | supply **≈ 70 °C** |
| Curve `13` at faked outdoor ≈ 0 °C | measured here | supply **≈ 66 °C** |

Thirty kelvin of outdoor temperature moves the supply setpoint by only ~4 K.
That is not a clamp and not an artefact: **below roughly −2 °C the curve has
almost no slope left**, and the plateau in the table above is the curve itself,
not a maximum limitation. (The maximum *is* visible in the data, but it sits
higher: supply never exceeded **80,8 °C** in 23 days, p98 at deep cold 79,3 —
consistent with the factory supply setpoint limitation of 80 °C, not with 71.)

Between ≈ 0 and +14 °C the curve is steep. The consequence for control is
brutal and it is the single most important design constraint in this document:

```
useful authority of Inject  ≈  −2 … +18 °C
fake it colder than −2  →  the supply setpoint barely moves
```

MRH must never plan on buying heat by injecting deep negative temperatures.
Below the knee the only remaining lever is **time** — sitting at the top of the
curve long enough — which is precisely what Ngenic's ramp fails to do.

## 3. The lever dies exactly when the house needs it

Splitting by primary return reveals a hard saturation. With return **≥ 50 °C**:

```
T1 = 72.0 − 0.26·outdoor + 0.23·influence      ← influence has no authority
P  =  9.29 + 0.64·outdoor + 0.49·influence     ← P pinned by the limit, not by Inject
```

Compare with the same fit below 50 °C:

```
T1 = 66.0 − 1.48·outdoor − 0.70·influence
P  =  3.74 − 0.277·outdoor − 0.123·influence
```

So: **below 50 °C return, Inject moves the supply; above it, Inject moves
nothing.** The house is already at 9.3 kW and the supply is pinned near 72 °C.
This is the same phenomenon as the owner's radiator theory — at constant supply
temperature, delivered power falls as the return rises — but expressed as
*controllability*: the injection lever is weakest in the load case that needs
it most.

Whether the pin comes from the RVA's own return-temperature limit (standard on
district-heating substations) or from the radiators being unable to dump more
power cannot be separated on primary data alone. The signature favours the
radiators: in the 75–78 °C tests the power fell 6.98 → 5.06 kW as return rose
39.6 → 52.7 °C **with flow constant**, i.e. ΔT collapsed rather than flow being
throttled.

## 4. Marginal power per Kelvin of Inject

`P = −7.36 + 0.203·T1 − 0.058·return` (kW per K, return < 50 °C, n = 2149),
combined with the supply fit, gives the number the harness needs:

| Outdoor band | n | Flow | **dP/dInject** |
|---|---|---|---|
| −15 … −8 °C | 204 | 170 l/h | **−0.100 kW/K** |
| −8 … −4 °C | 313 | 132 l/h | −0.131 kW/K |
| −4 … 0 °C | 988 | 122 l/h | −0.112 kW/K |
| 0 … +5 °C | 442 | 108 l/h | −0.089 kW/K |

**1 K of faked outdoor temperature buys 0.09–0.13 kW** in normal operation, and
0 kW in the saturated regime.

An earlier working figure of 0.35–0.45 kW/K was measured on the steep part of
the curve during large excursions in cold weather; it overstates the gain by
3–4× at the operating point the regulator actually lives in.

Also worth keeping: primary flow runs at **108–170 l/h**, not the 200–340 l/h
seen during deep cold. Low flow, high ΔT — which is why the return ceiling
bites.

## 5. The envelope

```
C · dT_room/dt = P − UA · (T_room − outdoor)
```

- `UA ≈ 0.152 kW/K` (measured on 23 days; ~1.1 W/m²K for 140 m²). Escape rate
  at −5 °C outdoors: 0.23 K/h.
- `C` is **not yet fitted**. The ~48 h time constant quoted in the tuning UI
  implies `C ≈ UA · τ ≈ 26 MJ/K`, to be used as a starting guess only.
- Acceptance criterion: the model must reproduce `T_room` within **±0.3 K** over
  the whole window with `P` as the only input. If it cannot, the harness must
  not be used to judge a control idea.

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
