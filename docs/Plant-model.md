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
   [ substation ]  ← the RVA opens a primary valve to control the SECONDARY supply
        │  T2 (primary return)      ← measured
        ▼
   secondary loop ── secondary supply ──► radiators
        │                                     │
        └──────── secondary return ◄──────────┘
                     ← not measured at all
```

The heat meter (`sensor.fjv_*`) sits on the **primary** side, because that is
where the utility bills. Everything the meter reports — T1, T2, flow, power — is
therefore a statement about the district heating connection, not about the
radiators.

The RVA's heating curve does **not** produce T1. It produces the **secondary**
supply setpoint, which the controller achieves by modulating the primary valve.
Secondary supply and secondary return are not measured; that is what the two
DS18B20 sensors are for.

This distinction matters more than it sounds. Three conclusions on this page had
to be retracted because they were drawn from primary-side data as if it were the
controller's output — see section 6.

## 2. T1 is the network's temperature, not ours

The proof is in the flow dependence. At a *fixed* outdoor temperature, the
RVA's setpoint is constant — so a controlled supply should not move. Measured
T1, binned by primary flow at two outdoor bands:

| Outdoor | Flow 20–80 l/h | 80–120 | 120–160 | 160–400 |
|---|---|---|---|---|
| 0 … +4 °C | 58,9 °C | 65,4 | 67,7 | — |
| −4 … 0 °C | — | 66,3 | 67,9 | 69,2 |

T1 moves **9 K purely with flow** at constant outdoor temperature. Nothing
local controls that. The most likely mechanism is the service pipe: at low flow
the water has longer to cool before it reaches the meter, so the same network
temperature is measured colder. Whatever the mechanism, T1 is an *exogenous*
signal with a flow-dependent measurement bias.

Consequence: any curve fitted to T1 against outdoor temperature describes
**Borlänge Energi's network curve**, not the building's heating curve —
regardless of how convincing the fit looks.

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
throttling to protect the network return — a standard function, and a genuine
controller behaviour we can see from this side.

**There is a power and flow ceiling for heating:** power p99 **9,1 kW** (max
12,1), flow p99 **237 l/h** (max 357), typical ΔT 23 K. Deep-cold peaks are
hydraulically limited, not curve-limited.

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
| Indoor temperature actually measured | **22,86 °C** house mean (hall 1,1 K colder) |
| Curve `b = 13` is dimensioned for | **20 °C** room |

The house runs **2,9 K above** what its own curve is designed for, worth roughly
**7 000 kr/year**. That overshoot sits in the curve setting and the parallel
shift — not in the control loop. It is also the reason Ngenic's cooling, and
part of why the house felt unresponsive: there was a large standing offset for
any controller to fight.

## 5. What the injector can and cannot do

`Inject` changes the temperature the controller believes it sees, which moves
the **secondary supply setpoint**, which moves the primary valve, which moves
flow — and flow is what carries the power. The chain is real, but every link
after the first one is measured *through* the primary side, which is why the
numbers below are weaker than they look:

| Chain | Confidence |
|---|---|
| Inject → secondary setpoint | by design, not measured |
| Setpoint → valve position / flow | not measured |
| Flow → power | **solid**: `P = 1,163 · flow · ΔT` |
| Power → room temperature | **solid**: envelope above |

One measured fact about the middle link, from the Ngenic window: Ngenic's
`influence` correlates with T1 at lag 0 with about **half** the strength of an
equal change in real outdoor temperature (coefficient ratio 0,47). That is
consistent with influence → valve → flow, and flow → measured T1 through the
service-pipe effect. It is *not* a clean sensor-offset to supply-temperature
gain, and MRH must not copy Ngenic's influence values.

## 6. Three retracted conclusions, and why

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

The common root cause: **treating primary-side measurements as if they were the
controller's output.** The rule that comes out of it: never identify a
controller's curve or a plant limit from a signal that the controller does not
produce.

## 7. What is needed to close the model

1. **The secondary side** — `sec_fram_c` / `sec_retur_c`. Not a nice-to-have any
   more: it is the only way to see the curve's actual output, to tell whether
   the controller reaches its setpoint, and to separate "the substation is
   throttling" from "the radiators cannot dump more". Until then, every claim
   about the heating curve is unfalsifiable.
2. **Rows 69/70/71/73 on the RVA36.531**: supply setpoint limit, building type,
   and `Adaption reglerkurva` — factory default *active*, which would mean a
   slow second controller inside the substation. The curve is entered as
   slope × 10 (`13` = 1,30; manual's standard `12,5` = 1,24).
3. **A step test** with nobody at home: move `Inject` 5 K for ~5 h and watch the
   secondary supply and the primary flow. A step gives the actuator gain
   directly instead of inferring it through a confounding signal.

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
