# MQTT RVA Heat

Självstyrande värmereglering för Siemens RVA: en ESP32-S3 fejkar QAC31-utegivaren
(med MCP41010 digital potentiometer + fail-safe-relä) och en "hjärna" på Raspberry Pi
räknar ut optimal inject över MQTT. Helt self-hosted, MIT-licens.

> Personligt hobbyprojekt — inte affiliierat med något företag.

## Snabbstart

```bash
git clone https://github.com/Eswede/MQTT-RVA-Heat.git
cd MQTT-RVA-Heat
docker compose up -d --build     # webb på :8080
```

ESP32-injektorn: se [firmware/README.md](firmware/README.md) och [kicad/README.md](kicad/README.md).

## Innehåll (detaljer)

| Ämne | Länk |
|---|---|
| Hur det fungerar | [docs/How-it-works.md](docs/How-it-works.md) |
| Anläggningsmodellen (mätt) | [docs/Plant-model.md](docs/Plant-model.md) |
| Hårdvara / KiCad / layout | [kicad/README.md](kicad/README.md), [kicad/LAYOUT-70x90.md](kicad/LAYOUT-70x90.md) |
| Firmware (ESP32) | [firmware/README.md](firmware/README.md) |
| MQTT-kontrakt + ESP32-regler | [docs/MQTT-contract.md](docs/MQTT-contract.md) |
| Styrning & tuning | [docs/Tuning.md](docs/Tuning.md) |
| Eco-schema & felsäkerhet | [docs/Eco-and-failsafe.md](docs/Eco-and-failsafe.md) |
| Home Assistant | [docs/Home-Assistant.md](docs/Home-Assistant.md), [examples/](examples/) |
| HTTPS på LAN | [docs/HTTPS-LAN.md](docs/HTTPS-LAN.md) |
| Utveckling & tester | [docs/Development.md](docs/Development.md) |
| Säkerhet | [docs/Security.md](docs/Security.md) |
| Migrering | [docs/Migration.md](docs/Migration.md) |
| Ändringslogg | [CHANGELOG.md](CHANGELOG.md) |

## Namn och prefix (v1.0)

**MQTT-RVA-Heat** (förkortning **MRH**); MQTT-prefix `mqtt-rva-heat/`, HA-entiteter `mrh_*`, env `MQTT_RVA_HEAT_DATA` / `MQTT_RVA_HEAT_PORT`. `mqtt.topic_prefix` i config.json måste matcha `MQTT_TOPIC_PREFIX` i ESP32:ns secrets.h — vid mismatch visar webben "ESP32: offline/stale".

## Licens

[MIT](LICENSE)
