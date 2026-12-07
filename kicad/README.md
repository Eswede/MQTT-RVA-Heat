# KiCad-projekt: ESP32-S3 + fejkad QAC31 + relä

Hårdvaran som firmware/ i detta repo kör på. Generera .kicad_sch /
.kicad_pcb genom att klistra in prompten nedan i KiCad (eller ett
KiCad-kopplat AI-verktyg).

## Komponentlista (Electrokit)

- ESP32-S3 utvecklingskort 32MB+PSRAM, med headers (41036454) på
  stackningsbara hylslister (41015755)
- MCP41010-E/P DIP-8 10 kΩ 256-steg (40351010) i DIL-socket (40410008)
- Relä G5V-1 5V NO/NC (41002144)
- 1N4007 (40310007), BC547C (40320001), 220R basmotstånd (40811222), R5 10k bas→GND (40811410), C1 100 nF 3V3–GND vid MCP41010
- R_p = 720 Ω: 2× 1k 1% (40811310) parallellt + 220R i serie
- Jackbar skruvplint 5.08 mm 4-pol (40210013) — EN plint: pin 1–2 riktig QAC31 (J2), pin 3–4 till RVA plint 1 + GND (J3). Fejkad givare (J1) = samma QAC_A-nät som relä NO.
- Experimentkort 70×90 mm FR4 (41010658) som kortmall
- PCB stiftlist hane vinklad 4-pol (41017344)

## Nätlista

| Nät | Koppling |
|---|---|
| 5V | ESP32 5V → reläspole |
| 3V3 | ESP32 3V3 → MCP41010 pin 8 |
| GND | allt gemensamt incl. J1/J2/J3 pin 2 och RVA givar-GND |
| GPIO4/18/17 | MCP41010 CS/SCK/SI (pin 1/2/3) — GPIO17, INTE GPIO23 (finns ej på ESP32-S3) |
| QAC_A | MCP41010 PA+PW+PB (6+5+7), R_p ena sida, J1 pin 1, relä NO |
| QAC_B | R_p andra sida, GND |
| SKYDD_A | 1N4007 **anod→QAC_A, katod→3V3** (klämmer överspänning; leder EJ vid mV-nivå) + 1N4007 anod→GND, katod→QAC_A (klämmer underspänning). FÖRSLAG: 1N4148/BAT85 (lägre kapacitans/läckage) |
| QAC_REAL | J2 pin 1 → relä NC |
| RVA_IN | relä COM → J3 pin 1 (RVA plint 1) |
| RELAY_DRV | GPIO5 → 220R → BC547C bas; emitter GND; collector spole; 1N4007 över spolen katod→5V |

## Verifierad mot riktig RVA (B9–M)

Mätt med riktig QAC31 inkopplad: spänningen över B9–M ligger på
**mV-nivå** (bryggans seriemotstånd gör att belastad spänning är låg;
~10 V gäller bara tomgång vid den pulserade mätningen). Därför är
direktkoppling av MCP41010 med VDD = 3,3 V säker. Skyddsdioderna (SKYDD_A, riktning enligt tabellen: anod mot QAC_A för överklämning) på
QAC_A (SKYDD_A) sitter kvar ändå som dubbel säkerhet mot felkoppling
och transienter. RVA:s M och ESP32:s GND måste vara gemensam jord.

## KiCad-prompt

```
Skapa .kicad_sch + .kicad_pcb, kort 70x90 mm, 4 monteringshal 3 mm.
ESP32-S3 pa hylslister langs ena lansidan (USB utat), J1/J2/J3 pa
motsatta sidan. Rela+BC547C+1N4007 i eget horn >=10 mm fran
ESP32-antennen (hall antennomradet kopparfritt). MCP41010 i sockel
nära mitten, R_p nära J1. GND-plan bada sidor. 5V/GND 0.8 mm,
signaler 0.3 mm. Se nätlistan i denna README.
```

## QAC31-tabell (575–672 Ω) — EJ verifierad mot Siemens datablad

Värdena i firmwaren kommer från ett linjärt NTC-antagande (575 Ω @ +20 °C).
Kontrollera mot Siemens datablad eller genom att mäta en riktig QAC31 innan skarp drift.
Kalibrera ditt MCP41010-exemplar via `mqtt-rva-heat/esp32/cmd` (`{"r_ab":…,"r_w":…}`);
notera att 672 Ω (−35 °C) ligger precis vid digipotens tak (~671,7 Ω vid kod 255).
