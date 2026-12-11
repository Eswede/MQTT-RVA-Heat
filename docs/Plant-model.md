# Plant model

What the replay harness needs is a model of the house and of the delivery chain,
so a regulator change can be evaluated offline — 30 days of reality in seconds —
instead of costing a week and 400 kWh per experiment.

This page records only what has been **measured** on this installation, states
plainly what **cannot** be measured yet, and keeps the two apart.

The house: 140 m² in Borlänge, district heating, a Siemens RVA36.531 substation
controller, and a QAC31 outdoor sensor that two different boxes have emulated —
Ngenic first, MRH later.

## 1. Two sides of the plant, and only one of them is instrumented

```
district heating network
        │  T1 (primary supply)      ← measured, but it is the NETWORK's temperature
        ▼
   [ substation ]  ← the RVA sets the SECONDARY supply (mixing / primary valve)
        │  T2 (primary return)      ← measured
        ▼
   secondary loop ── secondary supply ──► radiators
        │                                     │
        └─────── secondary return ◄──────────┘
                     ← not measured at all
```

The heat meter (`sensor.fjv_*`) sits on the **primary** side, because that is where
the utility bills. Everything it reports — T1, T2, flow, power — is a statement
about the district heating connection, not about the radiators.

**T1 is not the controller's output.** At a fixed outdoor temperature the RVA's
setpoint is constant, yet measured T1 moves 9 K with primary flow alone (58,9 °C
at 20–80 l/h, 67,7 at 120–160, same outdoor band). T1 is the network's
temperature seen through a service pipe that cools the water more at low flow.
Any curve fitted to T1 against outdoor temperature describes **the utility's**
curve, however convincing the fit looks.

## 2. The actuator, from the manual

Controller: **Siemens RVA36.531**, heating circuit. The chain is documented in
`CE1P2372sv` and it is the whole model:

```
Inject  →  TAakt  →  TAged  →  TAgem  →  heating curve  →  TVw  →  valve  →  secondary supply
             6.3       6.4         3.15 + 4.14      4.17/4.18
```

| Step | Rule | Source |
|---|---|---|
| **S1** curve slope | setting 2,5…40,0; the value is **slope × 10** (`13` = 1,30; family standard `12,5` = 1,24) | 3.15, p 42 |
| Curve shape | `TVw = 20 + (S1/10) · (20 − TAgem)`; diagram: curve `12,5` reads ~50 °C at 0 °C and ~70 °C at −20 °C | 3.15 diagram |
| **TAged** damped outdoor | simulated room temperature of a fictitious building, recomputed **every 10 minutes** from TAakt, not adjustable | 6.3, p 96 |
| **TAgem** mixed outdoor | `½ TAakt + ½ TAged` (heavy, row 70 = 0) or **`¾ TAakt + ¼ TAged`** (light, row 70 = 1) — **this unit is set to 1** | 6.4, p 97 |
| **TVmin / TVmax** | clamp of the supply setpoint: row 68 (default 8 °C), row 69 (default **80 °C**) | 4.17/4.18, p 57–58 |
| Parallel shift | row 64, −4,5…+4,5 K, shifts every room setpoint by the entered value | 4.14, p 54 |
| Adaption | row 71, default 1 = active — **but requires a room sensor to be connected** | 4.20, p 60 |

### Configured values, read off this unit

| Row | Value | Meaning |
|---|---|---|
| 64 | **0,0 K** | no parallel shift |
| 69 | **80 °C** | TVmax at factory value |
| 70 | **1** | light construction → `TAgem = ¾ TAakt + ¼ TAged` |
| 71 | **0** | adaption inactive (and no room sensor is wired, so it could not run) |

With curve 13 (`TVw = 20 + 1,30·(20 − TAgem)`) clamped between TVmin 8 and TVmax
80 °C, the actuator map is:

| TAgem | +20 | +10 | 0 | −10 | −20 | −26 |
|---|---|---|---|---|---|---|
| TVw | 20 | 33 | 46 | 59 | 72 | 80 (cap) |

**The lever is wide.** Inject runs from +20 (heating off) down to about −26 °C,
where TVmax takes over. That is the real authority window — not the ±2 K idea,
which came from a window where Ngenic's own output was clamped.

**A step in Inject lands 75 % at once.** With row 70 = 1 the blend is ¾/¼, so
three quarters of a step reach the curve within the next 10-minute computation
and the last quarter arrives as TAged catches up over hours. The actuator is
fast but not instantaneous, and the tail is what a naive loop gets wrong.

**Nothing self-corrects.** Adaption is off and there is no room sensor, so no
hidden controller exists and no automatic correction will ever remove a standing
error. What is set is what you get.

## 3. What the primary side does tell us

Three things, and they are solid.

**Power is the meter's own arithmetic**, verified rather than assumed: measured
power divided by `flow · ΔT · 1,163` has a median ratio of **0,995** with
correlation 0,94. So

```
P = 1,163 · flow · (T1 − T2) / 1000        [kW, flow in l/h]
```

and power is carried by **flow**, not by T1: flow alone explains 82 % of the
variance in P, T1 alone 31 %, T2 alone 0 %.

**The return temperature is capped.** Median primary return by outdoor band over
the year:

| Outdoor | −24…−16 | −16…−12 | −12…−8 | −8…−4 | −4…0 | 0…+4 |
|---|---|---|---|---|---|---|
| Return | 58,6 | 55,1 | 54,4 | 53,5 | 45,9 | 42,4 |

A ceiling at **54–55 °C** that binds exactly in cold weather is the substation
throttling to protect the network return — a genuine controller behaviour,
visible from this side.

**There is a power and flow ceiling for heating:** power p99 **9,1 kW** (max
12,1), flow p99 **237 l/h** (max 357), typical ΔT 23 K.

## 4. The envelope and the money

This part does not depend on which side of the heat exchanger anything sits: the
house receives `P`, and the room temperature responds to it.

```
C · dT_room/dt = P − UA · (T_room − outdoor)
```

| Quantity | Value | How |
|---|---|---|
| `UA` | **≈ 0,16 kW/K** (~1,2 W/m²K for 140 m²) | slope of power against outdoor temperature, pre-Ngenic year, n = 6377 |
| `C` | not fitted | ~48 h time constant implies `C ≈ 28 MJ/K`; starting guess only |
| Acceptance | **± 0,3 K** on `T_room` | with `P` as the only input. If it fails, the harness must not judge a control idea |

### Consumption

| | Value |
|---|---|
| Metered energy 2026-01-01 → 2026-12-11 | **17 709 kWh** |
| Daily model, 301 days | `kWh/day = −28,4 + 5,00 · (T_room − outdoor)`, R² 0,908 |
| At 1,30 kr/kWh | 1 K room = 5,0 kWh/day = 6,50 kr/day = **≈ 2 400 kr/year** |
| Curve `b = 13` is dimensioned for | **20 °C** room |

### The standing error is a parallel offset, not a slope error

Room temperature by outdoor band, year before Ngenic:

| Outdoor | −16…−12 | −12…−8 | −8…−4 | −4…0 | 0…+4 | +4…+8 | +8…+12 | +12…+16 |
|---|---|---|---|---|---|---|---|---|
| Room | 21,40 | 21,24 | 21,44 | 21,82 | 21,87 | 22,05 | 23,09 | 23,59 |

Fitted: `room = 21,94 + 0,092 · outdoor`. The slope is essentially zero, so the
house is not getting warmer as it gets colder — meaning the curve is **not too
steep**. The standing error in the heating season is **≈ +1,3 K**, flat.

That is the diagnosis the manual is written for. Its own example (4.14): a
normal value of 20 °C that consistently gives 22 °C should have the curve
shifted down by 2 K.

Note that **row 64 is 0,0 K** on this unit, so the offset is not a shift that
somebody entered — it means the curve delivers slightly more heat than this
house needs at every outdoor temperature. The correct remedy is still a
parallel one, because 4.14 says every setpoint adjustment *is* a parallel
shift: lower the normal value (room temperature) by ≈ 1,3 K, which moves the
whole curve down. Changing the slope instead would fix the cold end and make
the mild end worse — and with adaption off (row 71 = 0) and no room sensor,
nothing will ever correct it by itself.

Worth roughly **1,3 K × 5,0 kWh/day × ~200 heating days ≈ 1 300 kWh ≈ 1 700
kr/year** at 1,30 kr/kWh — an order of magnitude less than a naive
"2,9 K below the design point" calculation, because the warm-season overshoot
is internal and solar gain, which the controller never caused and cannot
remove.

## 5. A number the data cannot answer

Measured inside the Ngenic window, the two drivers of the *primary* supply
separated as

```
T1 = 65,3 − 1,84 · outdoor − 0,86 · influence      R² 0,69
```

i.e. influence appearing to act at 0,47 of an equal outdoor change. It is
tempting to read that as the ½ blend from 6.4 — but row 70 is set to **1**, so
the blend is ¾/¼ and the immediate fraction should be 0,75, not 0,47.

So the 0,47 is not the blend. It is the influence → valve → primary flow path,
seen through T1, which is the network's temperature and does not encode the
controller's setpoint at all. The number is not evidence of anything, and the
fraction that matters (0,75 immediate, 1,0 settled) comes from the manual.

What can be said: the documented blend is **¾ TAakt + ¼ TAged**, one quarter of
every Inject step is delayed by the damped-temperature dynamic, and that quarter
is what a naive loop will mis-handle.

## 6. Retracted conclusions, and why

Recorded so the same trap is not walked into again.

1. *"The curve is linear with slope 1,29, matching `b = 13`."* Fitted to T1
   against outdoor temperature. T1 is the **network's** supply. The fit
   describes the utility's curve. The agreement with 1,30 is a coincidence.
2. *"The curve is bent and flattens below −2 °C, so Inject has no authority
   there."* Same confusion, seen through a window where Ngenic was injecting
   cooling.
3. *"Influence has no authority once the primary return passes 50 °C."* Ngenic's
   own `influence` sat at its +24 / −13 limits 44 % of the time. When a
   controller's output is clamped, the plant looks saturated; that was the
   controller, not the plant.
4. *"The supply follows Inject with zero lag."* Measured against T1, which does
   not follow anything. The controller's own 10-minute `¾`/`¼` blend
   (section 2) is the real dynamic.
5. *"The measured 0,47 confirms the ½ blend."* Row 70 is 1, so the blend is
   ¾/¼. The 0,47 was another artefact of reading T1.
6. *"The house runs 2,9 K too warm, worth 7 000 kr/year."* The warm-season part
   of that overshoot is internal and solar gain. The heating-season standing
   error is **+1,3 K**, worth ~1 700 kr/year (section 4).

The common root cause: **treating primary-side measurements as if they were the
controller's output.** The rule that comes out of it: never identify a
controller's curve or a plant limit from a signal that the controller does not
produce.

## 7. What is needed to close the model

1. **The secondary side** — `sec_fram_c` / `sec_retur_c`. The actuator is now
   documented from the manual, but whether the controller *reaches* its
   setpoint cannot be seen from the primary side at all: a starved substation
   and a throttling one look identical there. This is the one remaining blind
   spot.
2. **Four rows on the RVA36.531**: 64 (parallel shift, expected 0,0), 69
   (TVmax, default 80), 70 (building type — decides ½ or ¾ weighting), 71
   (adaption). All four are readable in a minute and three of them change the
   numbers above.
3. **A step test** with nobody at home: move `Inject` 5 K for ~5 h. Half the
   step should land on the secondary supply within 10 minutes and the rest
   over the following hours — which tests the documented blend directly, and
   gives the actuator gain without any confounding.

## 8. Reproducing the numbers

```python
import pandas as pd, numpy as np

df = pd.read_csv("history.csv")          # HA export: entity_id,state,last_changed
df["ts"] = pd.to_datetime(df.last_changed, utc=True, errors="coerce")
df["num"] = pd.to_numeric(df.state, errors="coerce")
piv = {e: g.drop_duplicates("ts").set_index("ts").num
       for e, g in df.groupby("entity_id")}
F = pd.DataFrame(piv)
F.index = F.index.tz_convert("Europe/Stockholm")

# daily energy and the house's own sensitivity
en = F["sensor.fjv_consumed_energy"].dropna()                  # MWh
kwh = (en.resample("1D").last().ffill().diff() * 1000).dropna()
ute = F["sensor.ute_temperature"].resample("1D").mean()
rum = F["sensor.matsal_temperature"].resample("1D").mean()
d = pd.DataFrame({"kwh": kwh, "ute": ute, "rum": rum}).dropna()
d = d[(d.kwh > 0) & (d.kwh < 400)]
X = np.column_stack([np.ones(len(d)), d.rum - d.ute])
b, *_ = np.linalg.lstsq(X, d.kwh.values, rcond=None)
print(b)      # -> [-28.4, 5.00]   kWh/day per K of (room - outdoor)
```

`fjv_power` is already kW. `fjv_consumed_energy` is MWh with 1 kWh resolution.

---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
