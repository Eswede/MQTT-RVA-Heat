"""Konfiguration: ROLES, DEFAULT_CONFIG, load/save/prune av config.json."""
import json
import os
import time

import state
from state import _cfg_lock, log


ROLES = {
    "ute_temp_c":        "Utetemperatur (verklig; kan med fördel hämtas från väder-APIt om topic saknas)",
    "indoor_temp_c":     "Rumstemperatur (valfri, för framtida komfortreglering)",
    "t1_c":              "Framledningstemperatur T1",
    "t2_c":              "Returledningstemperatur T2",
    "fjv_flow_lh":       "Fjärrvärme-flöde (l/h)",
    "fjv_power_kw":      "Fjärrvärme-effekt (kW)",
    "tapwater_flow_m3h": "Tappvatten-flöde (m3/h)",
    "fjv_energy_mwh":    "Fjärrvärme-energi, ACKUMULERAD räknare i MWh (Kamstrup 'energy', format 123.456 = 1 kWh upplösning. Bind som 'fjv/kamstrup/values|energy'; tim-delta loggas som kWh)",
    "fjv_volume_m3":     "Fjärrvärme-volym, ACKUMULERAD räknare (m3; Kamstrup 'volume')",
    "fjv_tempdiff_k":    "Kamstrup tempDiff (mätarens egna delta-T, K)",
    # v1.4.0: rollen "kamin_on" är BORTTAGEN. En manuell toggle kan glömmas
    # kvarlåtande (retained "1" i timmar) och då pausas inlärningen i onödan;
    # kamin-/sol-episoden känns igen av rumstemperaturen själv (se
    # _kamin_episode i regulator.py). Gamla config.json-kopplingar städas
    # automatiskt av prune_stale_roles().
    # v1.2: sekundärsidan = husets EGEN krets (RVA -> radiatorerna). Primärsidan
    # är fjärrvärmenätet (t1_c/t2_c från Kamstrup). Två givare matas in på
    # mqtt-rva-heat/sec/... - idag från HA/Zigbee, i morgon från ESP32:ns
    # DS18B20. BARA observation: ingen av rollerna är ett regleringsingång.
    "sec_fram_c":        "Sekundär framledning (RVA -> radiatorerna; husets egen krets, EJ primär T1)",
    "sec_retur_c":       "Sekundär returledning (radiatorerna -> RVA; EJ primär T2)",
}

DEFAULT_CONFIG = {
    "mqtt": {"host": "", "port": 1883, "user": "", "pass": "",
             "client_id": "mqtt-rva-heat",
             "topic_prefix": "mqtt-rva-heat",   # v0.28: alla egna topics ligger under detta prefix
             "explorer": "on",
             "explorer_window_s": 86400},  # v0.26 (#8): topics äldre än så gallras; 0 = behåll alla
    "location": {"lat": 60.4858, "lon": 15.4342, "tz": "Europe/Stockholm",
                 "place": "Borlänge (default)"},
    # v1.2: sekundärsidans två roller pekar redan från start på vårt EGET
    # kontrakt (mqtt-rva-heat/sec/...). Samma topic i dag (Zigbee/HA som
    # producent) och i morgon (ESP32:ns DS18B20) - bara producenten byts,
    # ingen ommappning i efterhand.
    "topics": {**{role: "" for role in ROLES},
               "sec_fram_c": "mqtt-rva-heat/sec/fram_c",
               "sec_retur_c": "mqtt-rva-heat/sec/retur_c"},
    "injector": {
        "mode": "shadow",        # shadow = publicera men styrning är avstängd
        "offset_c": 0.0,         # konstant Påverkan (positiv = energibesparing)
        "pre_gain": 0.0,         # grader Inject per grads prognostiserad ändring
        "pre_hours": 6,          # prognoshorisont
        "koldfaktor_gain": 0.0,  # andel vindavkylning som fejkad kyla (0..1)
        "solar_gain": 0.0,       # grader fejkad värme per 100 W/m2
        "min_inject_c": -30.0, "max_inject_c": 30.0,
        "hw_min_c": -35.0, "hw_max_c": 20.0,   # v0.25: ESP32/digipotens omrade (QAC31)
    },
    "weather": {"poll_interval_s": 1800, "max_age_s": 3600},
    "logging": {"retention_days": 400},   # gallring av samples.db (0 = av)
    "publish": {"inject": "on", "discovery": "on"},
    # v1.2: sekundärsidans givare är observation. expire_after styr hur länge
    # HA visar ett värde innan entiteten blir "unavailable". Längre än inject-
    # kontraktets 3 x CYCLE_S = 180 s: en batterigivare (Zigbee) rapporterar
    # medvetet glest och kan vara tyst i många minuter utan att vara trasig.
    "plant": {"expire_after_s": 1800},
    "auto": {
        "enabled": "off",        # självlärande rumsreglering (är/bör)
        "setpoint_c": 21.0,      # Bör-värde: mål-rumstemperatur
        "k_p": 0.5,              # grader korrigering per grad fel (P-ledet)
        "learn_rate": 0.05,      # band-minnets steg per lärtillfälle (I-ledet)
        "learn_interval_s": 900, # lär max var 15 min: huset svarar i timmar
        "deadband_c": 0.3,       # fält inom dödbandet: inget nytt lärande
        # v1.7.0: fönstret MÅSTE spänna flera prover. Rumsgivaren är trådlös
        # och rapporterar bara vid ändring: uppmätt median 50 min mellan
        # proverna (Matsal-Kök, 0,2 C upplösning). Med 1800 s rymdes 0-1 prov,
        # så filtret föll tillbaka på det MOMENTANA kvantiserade värdet - och
        # 0,2 C rakt in i k_p. 3 h ger ~3-4 prover.
        # OBS: en trådad rumsgivare kommer aldrig att sättas upp. Allt som
        # kräver fin rumsupplösning måste bort, inte skruvas på.
        "avg_window_s": 10800,   # fältfilter: medel av RÅ rumstemp senaste 3 h
        "room_res_c": 0.2,       # rumsgivarens kvantisering (0,2 C) — sätter golvet för lutningsvakten
        "band_size": 5,          # köldfaktorbandens bredd, °C
        "power_gain": 0.5,       # grader inject per kW effectgap (snabb innerslinga)
        "power_max_age_s": 900,  # effectvandet far vara max 15 min gammalt
        # DHW-gate v1.3.0: PRIORITETEN VÄND. Fjy-effekten är primär indikator,
        # tappmätaren är stöd. Utan acc-tank är tappvattnet en momentan last i
        # värmeväxlaren (20-58 kW vid 385-1072 l/h, 1,3 kWh per händelse), och
        # tappmätaren mäter ALLT vatten - 73 % av dess flödesminuter har
        # primäreffekt under 8 kW. Se regulator.py för mätserien.
        # Primärflödestestet PENSIONERAS: djupkyla 26/11 körde ren radiatorlast
        # (5,5-8,2 kW) med 300-340 l/h => 57 min falska tappstopp. Nya nycklar
        # backfills automatiskt av load_config till gamla config.json.
        "power_tap_kw": 12.0,      # kW: effekt som bara tappvatten ger (huvudtröskel)
        "tapflow_skip_m3h": 0.05,  # m3/h tappvatten: över = stödvillkor
        "power_skip_kw": 8.0,      # kW: effektgolv för stödvillkoret (och fallback)
        "flow_skip_lh": 300.0,     # PENSIONERAD i v0.19 (läses inte längre)
        # Händelsevakter v0.19: regulatorn lär bara i kvasi-jämvikt
        "slope_window_s": 2700,     # lutningsfönster på RÅ rumstemp (45 min)
        # v1.7.0: 0,3 gick inte att skilja från kvantiseringen. Ett 0,2 C-steg
        # i ett 45-minutersfönster är 0,27 K/h, så tröskeln 0,3 betydde "ett
        # kvantsprång för 20 min sedan" - 14/12 small den tre gånger på 53 min.
        # Nu 0,8 (drygt tre språng), och auto_regulate lägger dessutom ett
        # golv på 2,5 kvantiseringstrappor så värdet aldrig kan hamna under
        # vad givaren kan upplösa.
        "learn_slope_max_c_h": 0.8, # |lutning| över => vädring/kamin pausar lärandet
        "netfault_drop_c": 5.0,     # T1-dipp under timmedian => nätfel pausar lärandet
        # v1.4.0: kamin-/sol-episod på NIVÅ, inte lutning (se _kamin_episode).
        # Lutningsvakten ser bara flanken; en brasa håller rummet 1,5-2 K över
        # börvärde i 12 h medan lutningen är ~0. Mätt 12-13/12: vakten pausade
        # 3 av 62 lärticks, bias lärde -3,00 C (klippet). Med episoden: 46
        # pausade, bias -0,32. Ingen toggle: episoden öppnas och släpps av
        # rumstemperaturen själv.
        "kamin_lift_c": 0.6,        # rum över börvärde + dödband => utanför var kontroll
        "kamin_confirm_s": 1800,    # måste hålla 30 min innan episoden öppnas (brus)
        "kamin_release_s": 1800,    # släpps först när rummet legat i dödbandet 30 min
        "kamin_max_s": 43200,       # 12 h tak: en riktig överhettning ska läras ned
        "kamin_solar_wm2": 15.0,    # solprognos över detta => etiketten "sol?" i loggen
        # v1.5.0: hur hårt vi backar UNDER en episod. Rumstemperaturen är inte
        # vår då, så vi ska inte smyga med k_p 0,5 - Ngenic tog 19 K
        # framledning under brasan 12/12 (TVw 38 -> 19 C, flöde 180 -> 14 l/h).
        # corr = -min(max_correction_c, gain * (rum - börvärde)): 1,7 K över
        # börvärde ger -8,5 K. Utslaget går UTANFÖR bias och kan inte läras in.
        "kamin_deflect_gain": 5.0,
        # v1.6.0: RVA:ns EGET läge - det kommissioneringsverktyget räknar mot.
        # S1 = rad 60 (3.15, lutning x10; 13 = 1,30), rad 64 = parallell-
        # förskjutning i K. Rör regulatorn inte; det är vad DU ställer på
        # enheten, och verktyget säger hur mycket det ska ändras.
        "rva_s1": 13.0,
        "rva_shift_k": 0.0,
        "rva_shift_max_k": 4.5,
        "rva_s1_min": 2.5,
        "rva_s1_max": 40.0,
        # v0.22 (efter 12°-testet 1/12): bias-frys i shadow + settle-frys,
        # flödesgaterad nätfelsvakt, delad tapp-backup (se changelog ovan).
        "learn_in_shadow": "off",   # "off" = bias lär inte i shadow (felet kan inte stängas)
        # v0.26 granskningspunkt #7: k_upp lärs online per band (bara active)
        "k_upp_learn": "on",        # "off" = använd bara frötabellen
        "k_upp_learn_rate": 0.2,    # EMA-vikt för nya mätningar
        "k_upp_min_meas_c_h": 0.02, # minsta uppmätta stigning för att lära
        "settle_s": 7200,           # bias lär inte inom 2 h efter setpoint-byte
        # v1.1: boost vid börvärdesbyte (ingen effekttarifa) med prediktiv
        # broms: full korrigering tills err <= k_upp*boost_coast_s/3600 + dödband
        "boost_on_setpoint_change": "off",   # "on" = full fräs eco->comfort
        "boost_coast_s": 1800,               # antagen eftersläpningstid (lärs vid behov)
        "netfault_flow_lh": 20.0,    # T1-dipp = nätfel bara vid flöde över detta (stagnation annars)
        # v1.3.0: power_backup_kw läses bara som bakåtkompatibel fallback för
        # power_tap_kw (så en handjusterad 12:a inte tappas). Nyckeln är kvar
        # för att gamla config.json ska laddas utan varning.
        "power_backup_kw": 12.0,     # (deprecated) fallback för power_tap_kw
        # v0.23 (eco-läge): schema i MRH, optimal start, felsäker fallback
        "next_target": None,       # {"target_c", "at": "HH:MM"} dagligen | {"target_c", "deadline": ISO} engång
        "fallback_target_c": 23.0, # passerad engångs-deadline utan nytt mål => detta mål (varmt hus)
        "fallback_grace_s": 7200,  # ...med högst 2 h försening
        "prewarm_margin_s": 900,   # 15 min säkerhetsmarginal på eta vid optimal start
        "k_upp": {"5": 0.7, "0": 0.6, "-5": 0.5, "-10": 0.4, "-15": 0.35,
                  "-20": 0.3},     # K/h per köldfaktorband (frö ur 12°-testet; lärs i v0.24)
        # Frön från årsdata (5 552 h dec25-nov26, Tin ~21,4 C): matad effekt
        # per köldfaktorband, justerat ~+2,5 C (kold är vindkylt vs ute),
        # inkl varmvatten ~1,2 kW som golv. EMA (0.9/0.1) rätar fröna mot
        # det verkliga värdet inom några dagar; band utan frö lär från nuet.
        "p_bal": {"25": 1.2, "20": 1.2, "15": 1.1, "10": 1.3, "5": 1.6,
                  "0": 2.2, "-5": 3.3, "-10": 4.6, "-15": 5.5, "-20": 5.9,
                  "-25": 7.0},   # band -> balanserad effekt (kW)
        # v1.4.1: TAKET ÄR AUKTORITETEN, INTE GAINEN. `corr` är hur många grader
        # vi fejkar om utetemperaturen (influence = inject - ute). Genom
        # kurvan blir det: 10 K inject * 0,75 (¾-blenden, rad 70=1) * 1,30
        # (S1=13) = +/-9,75 K framledning. Det är den hävstång vi har mot RVA:n.
        # Med 3,0 K (gamla värdet) var hela auktoriteten +/-2,9 K framledning -
        # medan Ngenic flyttade 19 K under en brasa 12/12 (TVw 38 -> 19 C,
        # primärflödet 180 -> 14 l/h). 3 K kunde inte stänga en radiator.
        # OBS: taket är inte detsamma som styrkan. Med k_p 0,5 ger ett fel på
        # 2 K bara 1 K korrigering; det är bias (den långsamma inlärningen)
        # som får korrigeringen att nå taket. Se docs/How-it-works.md.
        "max_correction_c": 10.0,
        # Inner effektslinga (minuter, inte timmar) ska INTE ha 10 K. Den får
        # behålla sin gamla auktoritet, som tidigare råkade ärva
        # max_correction_c.
        "max_power_correction_c": 3.0,
        "sample_max_age_s": 1800,
        "bands": {},             # minnet: band -> inlärd korrigering (POSITIVT = mer värmebehov)
    },
}


# v0.24: ett lås för all mutation och skrivning av CONFIG. MQTT-tråden
# (handle_cmd), webbtrådarna och control_loop ändrar alla i konfigurationen;
# utan lås kan json.dumps krocka med en samtidig ändring och två trådar
# skriva samma .tmp-fil. RLock: save_config får anropas med låset taget.


def load_config() -> dict:
    """Läs config.json; är den oläsbar (t.ex. tom efter strömavbrott på
    SD-kort) används config.bak, annars standardvärdena."""
    cfg = None
    for path in (state.CONFIG_PATH, state.CONFIG_BAK):
        if not path.exists():
            continue
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(cfg, dict):
                raise ValueError("inte ett JSON-objekt")
            if path != state.CONFIG_PATH:
                log(f"VARNING: {state.CONFIG_PATH.name} oläsbar - använder {path.name}")
            break
        except (ValueError, OSError) as exc:
            log(f"VARNING: kunde inte läsa {path.name}: {exc}")
            cfg = None
    if cfg is None:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))   # ny installation
    # fyll saknade nycklar (framåtkompatibelt)
    def merge(dst, src):
        for k, v in src.items():
            if k not in dst:
                dst[k] = json.loads(json.dumps(v))
            elif isinstance(v, dict) and isinstance(dst[k], dict):
                merge(dst[k], v)
    # v1.3.0: power_tap_kw ersatter power_backup_kw som huvudtroskel. Har nagon
    # handjusterat den gamla nyckeln ska vardet folja med - merge() hinner
    # annars fylla power_tap_kw med default och da ar det gamla vardet borta.
    if isinstance(cfg.get("auto"), dict) and "power_tap_kw" not in cfg["auto"]:
        old_kw = cfg["auto"].get("power_backup_kw")
        if old_kw is not None:
            cfg["auto"]["power_tap_kw"] = old_kw
    # v1.4.1: den gamla defaulten 3,0 K var rena rama vantan. Genom kurvan
    # blev det +/-2,9 K framledning - Ngenic flyttade 19 K under brasan 12/12.
    # Star det exakt 3,0 i en befintlig config.json ar det den gamla defaulten
    # (inte ett handjusterat varde), sa da hojer vi den och sager till. Har
    # nagon satt nagot annat lamnar vi det i fred.
    # v1.7.2: merge() fyller bara SAKNADE nycklar - en befintlig config.json
    # behaller sina gamla varden for alltid. Nya defaultvarden nar alltsa
    # aldrig en befintlig installation. De tre nedan ar exakt de gamla
    # defaultsen, sa vi hojer dem och sager till; allt annat lämnas i fred.
    # (Upptackt pa Eriks config 14/12: avg_window_s 1800 och
    # learn_slope_max_c_h 0,3 lag kvar trots att v1.7.0 andrade defaultsen.)
    migrated = False
    if isinstance(cfg.get("auto"), dict):
        for key, old, new, why in (
                ("max_correction_c", 3.0, 10.0,
                 "gammal default var +/-2,9 K framledning, nu +/-9,75 K"),
                ("avg_window_s", 1800, 10800,
                 "30 min rymde 0-1 prov av en givare som rapporterar var 50:e "
                 "minut; 3 h rymmer 3-4"),
                ("learn_slope_max_c_h", 0.3, 0.8,
                 "0,3 K/h gick inte att skilja fran givarens 0,2 C-"
                 "kvantisering")):
            cur = cfg["auto"].get(key)
            if cur is None:
                continue
            try:
                if abs(float(cur) - old) < 1e-9:
                    cfg["auto"][key] = new
                    migrated = True
                    log(f"{key} {old:g} -> {new:g} ({why})")
            except (TypeError, ValueError):
                pass
    merge(cfg, DEFAULT_CONFIG)
    # v1.2.1: gallra rollkopplingar som inte längre finns i ROLES.
    if prune_stale_roles(cfg) or migrated:
        try:
            save_config(cfg)
        except OSError as exc:
            log(f"VARNING: kunde inte skriva tillbaka städad config: {exc}")
    return cfg


def prune_stale_roles(cfg) -> list:
    """Ta bort topics-nycklar som inte finns i ROLES; returnera de borttagna.

    v1.2.1: en roll som döpts om (fjv_energy_kwh -> fjv_energy_mwh) lämnade
    annars kvar sin koppling i config.json för alltid. Den var OSYNLIG i
    /setup (som renderas ur ROLES) men prenumererades på, loggades i stdout
    och räknades i "N rollkopplingar" - och eftersom save_config skriver hela
    diktet skrevs den tillbaka nästa gång regulatorn lärde något. En manuell
    städning var alltså verkningslös; gallringen måste ske här vid inläsning.
    """
    topics = cfg.get("topics")
    if not isinstance(topics, dict):
        return []
    stale = [k for k in topics if k not in ROLES]
    for k in stale:
        log(f"VARNING: okänd rollkoppling '{k}' = '{topics.pop(k)}' tas bort "
            "(rollen finns inte längre i ROLES)")
    return stale


def save_config(cfg) -> None:
    """Atomisk, strömavbrottssäker skrivning: tmp + fsync, föregående
    version sparas som config.bak, sedan byts filen. Under _cfg_lock."""
    with _cfg_lock:
        text = None
        for _ in range(5):   # en tråd som muterar utan lås kan störa dumps
            try:
                text = json.dumps(cfg, indent=2, ensure_ascii=False)
                break
            except RuntimeError:
                time.sleep(0.01)
        if text is None:
            log("VARNING: config kunde inte serialiseras - inte sparad")
            return
        tmp = state.CONFIG_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if state.CONFIG_PATH.exists():
            os.replace(state.CONFIG_PATH, state.CONFIG_BAK)
        os.replace(tmp, state.CONFIG_PATH)

