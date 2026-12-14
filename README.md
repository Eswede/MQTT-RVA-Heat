![Rött timmerhus i snöklätt fjällandskap med varma, upplysta fönster](docs/img/hero-winter.jpg)

# MQTT RVA Heat

[![Test](https://github.com/Eswede/MQTT-RVA-Heat/actions/workflows/test.yml/badge.svg)](https://github.com/Eswede/MQTT-RVA-Heat/actions/workflows/test.yml)
[![Docker image](https://github.com/Eswede/MQTT-RVA-Heat/actions/workflows/docker-image.yml/badge.svg)](https://github.com/Eswede/MQTT-RVA-Heat/actions/workflows/docker-image.yml)
[![Version](https://img.shields.io/github/v/tag/Eswede/MQTT-RVA-Heat?label=version)](https://github.com/Eswede/MQTT-RVA-Heat/tags)
[![Licens](https://img.shields.io/github/license/Eswede/MQTT-RVA-Heat)](LICENSE)

Självstyrande värmereglering för Siemens RVA. En ESP32-S3 fejkar
QAC31-utegivaren — digital potentiometer och fail-safe-relä — och en hjärna på
Raspberry Pi räknar ut rätt *inject* och publicerar den över MQTT.

Helt self-hosted, MIT-licens.

> Personligt hobbyprojekt — inte affilierat med något företag.

---

## Vad det gör

- **Fejkar utegivaren.** Siemens-centralen styrs av en utetemperatur. MRH byter
  ut den mot ett motståndsnät och skriver dit ett värde som ger den
  framledning huset faktiskt behöver.
- **Räknar med väder, vind och sol.** Prognos, köldfaktor och solinstrålning
  vägs in, så värmen är på plats innan köldknäcken är det.
- **Lär sig huset.** Korrigering per köldfaktorband, balanseffekt och
  inbyggda händelsevakter för vädring, fjärrvärmenätfel och kamin/sol —
  inlärningen pausas när felet inte är husets. Kamin-/sol-episoden känns igen
  på rumstemperaturen själv (en brasa håller rummet 1,5–2 K över börvärde i
  tolv timmar medan lutningen är noll), så det finns ingen knapp att glömma.

## Arkitektur

```
   väderprognos
        │
        ▼
   ┌──────────┐
   │ Pi       │  regulator, webb-UI
   │ MQTT-RVA │  port 8080
   └────┬─────┘
        │ MQTT
        ▼
   ┌──────────┐
   │ ESP32-S3 │  fejkar QAC31
   │ digipot  │  fail-safe-relä
   └────┬─────┘
        ▼
   Siemens RVA
        │
        ▼
   radiatorerna
```

Allt går över en MQTT-broker. Faller hjärnan bort släpper reläet och
centralen får tillbaka en riktig givare — huset blir aldrig kallt för att
mjukvaran stannar.

## Kom igång

```bash
git clone https://github.com/Eswede/MQTT-RVA-Heat.git
cd MQTT-RVA-Heat
docker compose up -d             # hämtar ghcr.io/eswede/mqtt-rva-heat:latest, webb på :8080
docker logs mqtt-rva-heat | head -1   # "startar: mqtt-rva-heat v1.7.4 - ..."
```

Uppdatera till senaste releasen:

```bash
docker compose pull && docker compose up -d
```

Bygga ur källkoden i stället (utveckling, publicerar ingenting):

```bash
docker compose -f docker-compose.build.yml up -d --build
```

`docker-compose.yml` hämtar alltså färdigbygda images och innehåller därför
ingen `build:` — annars hoppar `docker compose pull` över tjänsten.

Hårdvaran byggs separat: [firmware/README.md](firmware/README.md) och
[kicad/README.md](kicad/README.md).

## Referens

- **[Hur det fungerar](docs/How-it-works.md)** — prognos till framledning
- **[Anläggningsmodellen](docs/Plant-model.md)** — huset och ställdonet
- **[MQTT-kontrakt](docs/MQTT-contract.md)** — topics, roller, ESP32-regler
- **[Styrning & tuning](docs/Tuning.md)** — gain, band, inlärning
- **[Eco-schema & felsäkerhet](docs/Eco-and-failsafe.md)** — sänkning, fallback
- **[Home Assistant](docs/Home-Assistant.md)** — discovery och [exempel](examples/)
- **[Hårdvara](kicad/README.md)** — KiCad och [layout 70×90](kicad/LAYOUT-70x90.md)
- **[Firmware](firmware/README.md)** — ESP32, OTA, inkoppling
- **[HTTPS på LAN](docs/HTTPS-LAN.md)** — eget certifikat
- **[Utveckling & tester](docs/Development.md)** — lokalt och i CI
- **[Säkerhet](docs/Security.md)** — hotbild och avvägningar
- **[Migrering](docs/Migration.md)** — från äldre installation
- **[Ändringslogg](CHANGELOG.md)** — vad som ändrats när

## Namn och prefix

**MQTT-RVA-Heat**, förkortning **MRH**.

- MQTT-prefix: `mqtt-rva-heat/`
- HA-entiteter: `mrh_*`
- Miljövariabler: `MQTT_RVA_HEAT_DATA`, `MQTT_RVA_HEAT_PORT`

`mqtt.topic_prefix` i `config.json` måste matcha `MQTT_TOPIC_PREFIX` i
ESP32:ns `secrets.h`. Vid mismatch visar webben *ESP32: offline/stale*.

## Licens

[MIT](LICENSE)
