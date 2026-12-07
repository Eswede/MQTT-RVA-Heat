# Minimalt bärarkort — utan utvecklingskort (WROOM-1 direkt på eget PCB)

Ja, det går utmärkt. WROOM-1 är en komplett modul (ESP32-S3 + flash + PSRAM);
det enda den behöver utifrån är ström, ett sätt att flasha, och vårt injector-kretslopp.

## Vad som MÅSTE finnas runt WROOM-1

| Del | Funktion | Exempel |
|---|---|---|
| 3V3-regulator | 5V (USB) → 3,3 V, minst 500 mA | AMS1117-3.3 eller buck + LDO |
| 100 nF + 10 µF | avkoppling vid varje VDD-pin | keramik + elektrolyt |
| EN pull-up 10k till 3V3 + kond 100 nF | håller chipet igång | — |
| BOOT-knapp (GPIO0 → GND) + pull-up 10k | flash-läge | tryckknapp |
| RESET-knapp (EN → GND) | omstart | tryckknapp |
| Flashning | USB-UART (CH340C/CP2102) på GPIO1/3 **eller** bara 2x3 stiftlist TX/RX/3V3/GND + extern adapter | välj CH340C om boxen ska kunna flashas utan öppning |
| USB-C | ström (+5V) och ev. data | USB-C 16-pin eller 6-pin power-only |

## Resten = samma injector-krets som tidigare

MCP41010 (CS=G4, SCK=G18, SI=G17) + R_p 720 Ω + G5V-1 relä (GPIO5 via BC547) +
1N4007 + dubbel skyddsdiod + skruvplintar J1/J2/J3 — kopiera från `LAYOUT-70x90.md`.

## Föreslagen kortstorlek

Hela bygget (WROOM-1 + regulator + USB + injector) får plats på ca **40×60 mm** —
mindre än experimentkortet, och passar i ännu mindre box.

## KiCad-prompt (klistra in)

```
Skapa .kicad_sch + .kicad_pcb, kort 40x60 mm, 2 lager, 4 monteringshal 3 mm.
ESP32-S3-WROOM-1 (N8R2) i mitten. USB-C (power + CH340C UART till GPIO1/3) pa
kortsidan. BOOT (GPIO0) och RESET (EN) knappar pa samma sida. 3V3 LDO med
100nF+10uF nar varje VDD. Injector-del: MCP41010 sockel, R_p 720R (1k||1k+220R),
G5V-1 rela + BC547 + 1N4007 i ett horn >=10 mm fran antennen, 3 skruvplintar
(J1 fejkad, J2 QAC31, J3 RVA) pa motsatta sidan. GND-plan bada sidor.
Pinnar: CS=G4 SCK=G18 SI=G17 RELAY=G5. Se kicad/README.md netlista.
```

## Flash första gången

BOOT-knapp in + RESET → USB-C in → Arduino IDE "ESP32S3 Dev Module" (QIO, 8MB) →
uppladdning. Därefter OTA över WiFi (PR #17).
