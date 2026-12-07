# Layoutförslag: 70×90 mm experimentkort (FR4, 41010658)

Komponentplacering tänkt för att passa i en liten 3D-utskriven plastbox.
Koordinater är ungefärliga (mm från kortets övre vänstra hörn, sett uppifrån,
komponentsida). "Hål" = borra 1 mm om du vill dra tråd mellan sidorna.

```
        0        10        20        30        40        50        60        70        80        90
       +---------+---------+---------+---------+---------+---------+---------+---------+---------+
  0    |                                                                                       |
       |   [ESP32-S3 på hylslister, USB-C utåt vänster]                                          |
 10    |   ┌──────────────────────────────┐                                                        |
       |   │  ANTENN-zon: INGEN komponent │  ← håll ≥10 mm runt antennen fri (kopparfritt)        |
 20    |   │  här, inga spolar/reläer     │                                                        |
       |   └──────────────────────────────┘                                                        |
 30    |                                                                   [RELA-HORN]         |
       |                                              ┌──────────────┐   G5V-1 relä            |
 40    |      [MCP41010 i sockel]                   │ R5 10k, BC547│   1N4007 över spolen    |
       |      pin1=CS(G4) pin2=SCK(G18)             │ 220R bas     │   (katod till +5V)     |
 50    |      pin3=SI(G17) pin8=3V3                 └──────────────┘                          |
       |      PA+PW+PB ihop -> QAC_A                                                   |
 60    |   [R_p: 1k || 1k + 220R = 720 ohm]  QAC_A ──[R_p]── GND                           |
       |                                                                                       |
 70    |   [SKYDD_A: 1N4007 katod->QAC_A, anod->3V3] + [1N4007 anod->GND, katod->QAC_A]      |
       |                                                                                       |
 80    |   [J1 fejkad givare]   [J2 riktig QAC31]   [J3 -> RVA plint 1 + GND]   skruvplint 4-pol |
 90    +---------+---------+---------+---------+---------+---------+---------+---------+---------+
```

## Kopplingspunkter (netlista, samma som kicad/README.md)

| Nät | Koppling |
|---|---|
| 5V | ESP32 5V → reläspole (via 1N4007 katod på andra sidan) |
| 3V3 | ESP32 3V3 → MCP41010 pin 8 + skyddsdiod |
| GND | allt gemensamt: ESP32 GND, R_p, J1/J2/J3 pin 2, RVA givar-GND, BC547 emitter |
| GPIO4/18/17 | MCP41010 CS/SCK/SI (pin 1/2/3) |
| GPIO5 | 220R → BC547 bas (R5 10k bas→GND) |
| QAC_A | MCP41010 PA+PW+PB (6+5+7), R_p ena sida, J1 pin 1, relä NO, skyddsdioder |
| QAC_B | R_p andra sida = GND |
| RVA_IN | relä COM → J3 pin 1 (RVA plint 1) |
| QAC_REAL | J2 pin 1 → relä NC |

## Box-tips

- Innermått minst **75×95 mm**; höjd efter **reläet** (högsta komponenten, ~15–20 mm över kortet)
- Fäst kortet i boxens hörnskruvar med **M3-distanser**
- Hål på kortsidan för **skruvplintarna** och ett hål för **USB-C** (flashning utan att öppna boxen)
- Antenn-zonen: tunn plastvägg där, ingen metall i närheten
- Skriv ut etikett: `J1=fejkad  J2=QAC31  J3=RVA(1,GND)  5V`

## Lödordning (minst risk för fel)

1. Strömförsörjning först: 5V/3V3/GND-stamnät på kortet
2. MCP41010 + R_p + skyddsdioder (mät QAC_A–GND innan du går vidare)
3. Relähörnet sist (högst, sist in i boxen)
4. Skruvplintar sist, märk upp direkt
5. Testa med `test_code` via MQTT innan lådan stängs
