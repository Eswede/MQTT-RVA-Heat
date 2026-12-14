"""Control loop: injektionsberakning, publicering, loggning, sekundarsidan."""
import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from state import (CONFIG, _state, _lock, _cfg_lock, T, sec_expire_s,
                   _log_states, _log_lock,
                   HEARTBEAT_FILE, CYCLE_S, log, log_change)
from store import log_sample, log_samples, read_series, prune_samples
from config import ROLES, save_config
import mqtt_bus
from regulator import (QAC31_HW_MIN_C, QAC31_HW_MAX_C, interp_weather_temp, auto_regulate, apply_regulation, compute_inject_parts,
                       evaluate_next_target, injector_stale)

# --------------------------------------------------------------------------
# Injektionshjärnan
# --------------------------------------------------------------------------

def get_sample(role, max_age_s=3600):
    with _lock:
        s = _state["samples"].get(role)
    if s and time.time() - s["ts"] < max_age_s:
        return s["value"]
    return None


# --------------------------------------------------------------------------
# v1.2: sekundärsidan (husets egen krets, RVA -> radiatorerna)
# --------------------------------------------------------------------------
# Primärsidan är fjärrvärmenätet (t1_c/t2_c från Kamstrup-mätaren). Sekundär-
# sidan är det vatten RVA skickar ut i radiatorerna - det är DEN temperaturen
# som avslöjar om radiatorerna orkar avge effekten (returen stiger => systemet
# går i mättnad). Två givare behövs: fram och retur.
#
# Givarna finns ännu inte på ESP32:n. Fram till dess matas de in på valfri
# topic (Zigbee2MQTT/HA) och speglas hit till vårt EGET kontrakt:
#     mqtt-rva-heat/sec/fram_c    sekundär framledning, °C
#     mqtt-rva-heat/sec/retur_c   sekundär returledning, °C
#     mqtt-rva-heat/sec/delta_k   fram - retur, K (HÄRLEDS här, aldrig matad)
# Samma topics i dag och i morgon: när ESP32:n får sina DS18B20 pekar rollerna
# om till den i stället, och HA-entiteterna/loggen är oförändrade.
#
# Viktigt: de här rollerna är OBSERVATION. De går inte in i compute_inject/
# auto_regulate - regulatorn är orörd.
_SEC_ROLES = {"sec_fram_c": "sec/fram_c", "sec_retur_c": "sec/retur_c"}


def sample_max_age(role: str) -> int:
    """Max ålder på ett rollvärde innan det inte längre får loggas."""
    return sec_expire_s() if role in _SEC_ROLES else 3600


def role_topic(role: str) -> str:
    """Topic-delen av en rollkoppling ('topic|jsonnyckel' -> 'topic')."""
    return (CONFIG["topics"].get(role) or "").partition("|")[0].strip()


def publish_secondary(client) -> dict:
    """Sekundärsidan ut på MQTT. Returnerar värden för SQLite-loggen.

    - Källan speglas till vårt eget kontrakt sec/... men BARA när ett NYTT
      värde anlänt. En tyst upprepning varje cykel skulle göra ett dött värde
      evigt "färskt" - exakt den fällan expire_after är till för att täppa.
    - Pekar rollen redan på kontraktet (ESP32:ns DS18B20 kommer att göra det)
      speglas ingenting: då är producenten redan rätt och en spegel skulle
      skriva till en topic vi själva prenumererar på.
    - ΔT publiceras bara när BÅDA givarna är färska.
    """
    now = time.time()
    exp = sec_expire_s()
    vals = {}
    out = {}
    for role, suffix in _SEC_ROLES.items():
        with _lock:
            rec = dict(_state["samples"].get(role) or {})
        if not rec or now - rec["ts"] >= exp:
            out[role] = None          # död givare: logga inget, HA får timeout
            continue
        vals[role] = float(rec["value"])
        out[role] = vals[role]
        if role_topic(role) == T(suffix):
            continue                  # redan på kontraktet, inget att spegla
        with _lock:
            if _state["sec_mirror"].get(role) == rec["ts"]:
                continue              # samma värde: spegla inte om
            _state["sec_mirror"][role] = rec["ts"]
        mqtt_bus.client.publish(T(suffix), round(vals[role], 2), retain=True, qos=1)
    fram, retur = vals.get("sec_fram_c"), vals.get("sec_retur_c")
    if fram is not None and retur is not None:
        delta = round(fram - retur, 2)
        mqtt_bus.client.publish(T("sec/delta_k"), delta, retain=True, qos=1)
        out["sec_delta_k"] = delta
    return out


def log_energy_hour():
    """Tim-delta av den ACKUMULERADE fjv-energin (Kamstrup 'energy', MWh).

    Mätarens räknare är sanningen: inga integrationsfel som vid
    effektsampling, och differensen per timme är marsregressionens
    renaste beroendevariabel. Fältet kommer i MWh (123.456 = 1 kWh
    upplösning): tim-deltat konverteras och loggas som kWh i
    'fjv_energy_h_kwh'. Räknarbyte/nollställning (val < start) loggar
    inget Tim-delta, bara en rad i loggen."""
    with _lock:
        rec = _state["samples"].get("fjv_energy_mwh")
        e_hour = _state.get("energy_hour") or {}
    if not rec or time.time() - rec["ts"] > 7200:
        return
    val = float(rec["value"])
    hour = int(time.time() // 3600)
    if not e_hour:
        with _lock:
            _state["energy_hour"] = {"hour": hour, "start": val}
        return
    if hour == e_hour["hour"]:
        return
    delta_kwh = (val - e_hour["start"]) * 1000.0   # MWh -> kWh
    if delta_kwh >= 0:
        log_sample("fjv_energy_h_kwh", round(delta_kwh, 3))
    else:
        log_change("energy_reset",
                   f"fjv-energiräknare minskade ({e_hour['start']} -> {val} MWh): "
                   "nollställd/utbytt, tim-delta hoppas över")
    with _lock:
        _state["energy_hour"] = {"hour": hour, "start": val}



def current_ute():
    """Föredrar MQTT-ute; faller tillbaka på väder-APIts nu-prognos."""
    ute = get_sample("ute_temp_c")
    if ute is not None:
        return ute
    with _lock:
        w = _state["weather"]
    if w and time.time() - w["ts"] < 4000:
        return interp_weather_temp(w, time.time())
    return None


def weather_max_age_s():
    """Konfigurerad åldersgräns för väderdata; default 2 x pollintervallet."""
    wcfg = CONFIG["weather"]
    v = wcfg.get("max_age_s")
    return float(v) if v else 2.0 * float(wcfg.get("poll_interval_s", 1800))


def run_schedule(a, kold, room_c, now, tz_name):
    """v0.23-schemat utfört på auto-config a (MUTERAS; sparas vid ändring).
    Returnerar (deadline_ts, eta_s) för publiceringen.
    v0.24: ett engångsschema släpps vid "switch" ÄVEN när setpointen redan
    är målet - annars låg det kvar och gav falsk fallback efter grace."""
    nt = a.get("next_target")
    if not nt:
        return None, None
    action, nt_ts, nt_eta = evaluate_next_target(a, nt, kold, room_c, now,
                                                 tz_name)
    changed = False
    if action == "switch":
        if abs(float(a["setpoint_c"]) - float(nt["target_c"])) > 0.05:
            old_sp = a["setpoint_c"]
            a["setpoint_c"] = float(nt["target_c"])
            a["setpoint_ts"] = int(now)
            changed = True
            log(f"schemabyte: setpoint {old_sp} -> {a['setpoint_c']} "
                f"(mål {nt.get('target_c')} @ "
                f"{nt.get('at') or nt.get('deadline')}, eta "
                f"{int((nt_eta or 0) / 60)} min)")
        if "deadline" in nt:
            a["next_target"] = None   # engång: släppt efter bruk
            changed = True
    elif action == "fallback":
        a["next_target"] = None
        fb = float(a.get("fallback_target_c", 23.0))
        if float(a["setpoint_c"]) < fb - 0.5:
            a["setpoint_c"] = fb
            a["setpoint_ts"] = int(now)
        log("FELSAKER FALLBACK: engångs-deadline passerad utan "
            f"nytt mål - schemat släppt, setpoint "
            f"{a['setpoint_c']} (fallback_target_c {fb}). "
            "Kolla HA/automationen!")
        changed = True
    elif action == "drop":
        a["next_target"] = None
        log("next_target släppt: ogiltigt schema i config")
        changed = True
    if changed:
        save_config(CONFIG)               # schema + mål består omstart
    return nt_ts, nt_eta


def inject_payload(inject_c, influence_c, mode, now, seq, publish_on=True):
    """REN FUNKTION (v0.24): ESP32-kontraktet på mqtt-rva-heat/inject/json.
    temp_c = None betyder "styr inte" (ingen ute-temp, eller publicering
    av): ESP32:n släpper reläet direkt. valid_s = hur länge värdet gäller;
    ESP32:n ska behandla ts + valid_s < nu som utgånget (vakthund)."""
    ok = publish_on and inject_c is not None
    return {"temp_c": inject_c if ok else None,
            "influence_c": influence_c if ok else None,
            "mode": mode, "ts": int(now), "seq": int(seq),
            "valid_s": 3 * CYCLE_S,
            "hw_min_c": QAC31_HW_MIN_C,   # v1.0: hårdkodat QAC31-område
            "hw_max_c": QAC31_HW_MAX_C}


def control_loop():
    seq = 0
    while True:
        try:
            with _lock:
                w = dict(_state["weather"] or {})
                samples = dict(_state["samples"])   # skalet kopieras; posterna ersätts aldrig
                last_learn = _state["last_learn"]
                last_prune = _state["last_prune"]
                now = time.time()
                max_age = weather_max_age_s()
                # v0.26: injector-stale (ingen färsk esp32/status / LWT offline)
                _state["injector_stale"] = injector_stale(_state["esp32"], now)
                stale = bool(w) and (now - float(w.get("ts") or 0)) > max_age
                if stale:
                    w = {}   # v0.25: gammal väderdata -> alla vädertermer 0
                    _state["weather_stale"] = True
                    log_change("weather_stale",
                               f"väderdata för gammal (> {int(max_age)} s): "
                               "köldfaktor/sol/prognos sätts till 0")
                else:
                    _state["weather_stale"] = False
                    _log_states.pop("weather_stale", None)

            # gallra samples.db ~en gång per dygn (logging.retention_days)
            if time.time() - last_prune >= 86400:
                removed = prune_samples(int(CONFIG["logging"].get("retention_days", 400)))
                with _lock:
                    _state["last_prune"] = time.time()
                if removed:
                    log(f"samples.db: gallrade {removed} rader (äldre än "
                        f"{CONFIG['logging'].get('retention_days')} dagar)")

            ute_now = current_ute()
            p = CONFIG["injector"]
            inject_c, influence_c, inject_parts = compute_inject_parts(
                ute_now, w, p)

            # Regulatorn: ren funktion, all historik skickas som argument.
            a = CONFIG["auto"]
            # samples-post {"ts","value"}: auto_regulate vill ha tupel
            # (ts, value). v0.18 skickade dicten rakt av -> KeyError: 0
            # så fort självlärande reglering slogs på (allt annat körde ok).
            indoor = samples.get("indoor_temp_c")
            indoor = (indoor["ts"], indoor["value"]) if indoor else None
            pwrec = samples.get("fjv_power_kw")
            flrec = samples.get("fjv_flow_lh")
            tfrec = samples.get("tapwater_flow_m3h")
            tapflow = (tfrec["value"] if tfrec and
                       time.time() - tfrec["ts"] <= int(a["power_max_age_s"])
                       else None)
            pw = (pwrec["value"] if pwrec and
                  time.time() - pwrec["ts"] <= int(a["power_max_age_s"]) else None)
            flow_lh = (flrec["value"] if flrec and
                       time.time() - flrec["ts"] <= int(a["power_max_age_s"])
                       else None)
            kold = w.get("koldfaktor_c")
            if kold is None:
                kold = w.get("temp_c")   # fallboll: prognostemp som bandindex
            # v1.7.1: bandminnet ska indexeras på det som FAKTISKT driver
            # kurvan. Är vindtermen avstängd (koldfaktor_gain = 0, vilket är
            # din konfig) får RVA:n bara `ute`, och då är köldfaktorn ett
            # index på något anläggningen aldrig ser: två dagar med samma ute
            # men olika vind hamnade i olika band och lärde olika saker.
            band_ref = None
            try:
                if float(CONFIG["injector"].get("koldfaktor_gain") or 0.0) <= 0:
                    band_ref = ute_now
            except (TypeError, ValueError):
                band_ref = None
            # RÅ rumstemp ur databasen (inte ar_c: rekursivt filter i v0.17);
            # lutningsvakten vill ha slope_window_s, nätfelsvakten T1-serien.
            hist_win = max(int(a["avg_window_s"]),
                           int(a.get("slope_window_s", 2700)))
            ar_hist = read_series("indoor_temp_c", hist_win)
            t1_hist = read_series("t1_c", 3600)
            # v0.24: schemat och regulatorn muterar CONFIG["auto"] => under
            # _cfg_lock, så att MQTT-/webbtrådar inte ändrar samtidigt.
            with _cfg_lock:
                # v0.23: eco-schemat körs FÖRE regulatorn (den ska se nya
                # målet) och före settle-beräkningen (bytet slår på klockan).
                room_now = indoor[1] if indoor else None
                nt_ts, nt_eta = run_schedule(a, kold, room_now, time.time(),
                                             CONFIG["location"].get("tz"))
                # v0.22: shadow-/settle-frysen behöver veta (a) vilket läge
                # MRH kör i och (b) hur länge sedan börvärdet ändrades.
                sp_ts = a.get("setpoint_ts")
                setpoint_age_s = (time.time() - sp_ts) if sp_ts else None
                reg, dirty = auto_regulate(a, indoor, ar_hist, kold, pw,
                                           flow_lh, time.time(), last_learn,
                                           tapflow=tapflow, t1_hist=t1_hist,
                                           mode=CONFIG["injector"].get("mode"),
                                           setpoint_age_s=setpoint_age_s,
                                           injector_stale=bool(
                                               _state["injector_stale"]),
                                           solar_wm2=w.get("solar_wm2"),
                                           band_ref=band_ref)
            if reg is not None:
                with _lock:
                    _state["last_learn"] = reg["learn_ts"]
                if reg["learned"]:
                    log(f"regulatorn lär: band {reg['band']}, "
                        f"fel {reg['err']:+.2f} C"
                        f" -> bias {reg['new_bias']:+.2f} C"
                        + (f", effekt {reg['pw']} kW"
                           if reg["pw"] is not None else ""))
                # v1.2.9: EN rad per tappstopp, inte en per cykel. Meddelandet
                # inneholl tidigare live-siffror, och log_change dedupar pa hela
                # strangen - sa dedupen slog aldrig till: ~51 handelser blev 116
                # rader i en 26-timmarslogg. Nu loggas overgangen, och raden
                # visar bada sidorna med sin egen alder (se tap_gate_msg).
                with _log_lock:
                    tap_was = _log_states.get("tap_prev")
                    _log_states["tap_prev"] = bool(reg["pw_tap"])
                # v1.4.0: kamin-/sol-episoden loggas utanför elif-kedjan -
                # övergången finns bara i EN cykel, så ett samtidigt tappstopp
                # får inte svälja raden. EN rad när episoden öppnas, EN när den
                # släpps. Ingen toggle: regulatorn känner igen episoden själv.
                if reg.get("kamin_changed"):
                    st = reg.get("kamin_st") or {}
                    if reg.get("kamin_active"):
                        # råvärdet: episoden döms på det momentana rummet
                        room = reg.get("kamin_room_c", reg["ar_c"])
                        over = float(room) - float(reg["bor_c"])
                        sol = reg.get("solar_wm2")
                        sunny = False
                        if sol is not None:
                            try:
                                sunny = float(sol) >= float(
                                    a.get("kamin_solar_wm2", 15.0))
                            except (TypeError, ValueError):
                                sunny = False
                        log("inlärning pausad: "
                            + ("sol eller kamin/ugn? " if sunny
                               else "kamin/ugn? ")
                            + f"rum {room:.1f} C, {over:+.1f} K över "
                            "börvärde"
                            + (f" (sol {float(sol):.0f} W/m2)"
                               if sunny else "")
                            + " - pausar tills rummet är tillbaka inom "
                            f"dödbandet ({a.get('deadband_c', 0.3)} C)")
                    else:
                        dur = 0.0
                        t0 = st.get("t0")
                        if t0:
                            dur = max(0.0, now - float(t0)) / 3600.0
                        peak = st.get("peak")
                        log("inlärning återupptagen: rum "
                            f"{reg['ar_c']:.1f} C efter {dur:.1f} h"
                            + (f" (topp {float(peak):.1f} C)"
                               if peak is not None else "")
                            + " - bandminnet orört")
                if reg["pw_tap"]:
                    if not tap_was:
                        log(tap_gate_msg(reg, samples, now))
                elif reg.get("net_hold"):
                    # VÄRDESTABILT meddelande (t1_dip varierar varje cykel;
                    # log_change dedupar på strängen => EN rad per fel).
                    log_change("net",
                               "inlärning pausad: fjv-nätfel? T1 mer än "
                               f"{a.get('netfault_drop_c', 5.0)} C under "
                               "timmedian - bias och balanseffekt lär inte "
                               "under felet")
                elif reg.get("kamin"):
                    # v1.6.2: episoden har en egen rad (öppnas/släpps). Den
                    # gamla lutningsraden får inte skriva över den - i v1.3.0
                    # kunde den logga "kamin/ugn?" tre gånger på 53 minuter
                    # (14/12 06:47, 07:30, 07:40) eftersom nyckeln "slope"
                    # rensas varje gång vakten släpper. Ren loggbrus. Vi
                    # nollar nyckeln så nästa riktiga lutningshändelse loggas.
                    with _log_lock:
                        _log_states.pop("slope", None)
                elif reg.get("slope_hold"):
                    # VÄRDESTABILT meddelande (slope varierar varje cykel);
                    # ny rad först om riktningen växlar fallande/stigande.
                    log_change("slope",
                               "inlärning pausad: "
                               + ("vädring? rumstemp faller"
                                  if (reg.get("slope") or 0) < 0
                                  else "kamin/ugn? rumstemp stiger")
                               + " mer än "
                               f"{reg.get('slope_max_c_h') or a.get('learn_slope_max_c_h')}"
                               " C/h (golv för rumsgivarens kvantisering) - "
                               "bias och balanseffekt lär inte under händelsen")
                elif reg.get("frozen") and reg.get("would_learn"):
                    # v0.22: värdetabilt meddelande per orsak; log_change
                    # dedupar => EN rad per frysepisode.
                    if reg["frozen"] == "shadow":
                        log_change("frozen",
                                   "inlärning fryst: shadow-läge - bias lär "
                                   "inte när MRH inte styr (felet kan inte "
                                   "stängas), balanseffekten lär vidare")
                    else:
                        log_change("frozen",
                                   "inlärning fryst: börvärdesbyte för "
                                   f"mindre än {int(a.get('settle_s', 7200)) // 3600} h "
                                   "sedan - bias lär inte under "
                                   "återhämtningstransienten")
                else:
                    with _log_lock:
                        for k in ("tap", "net", "slope", "frozen"):
                            _log_states.pop(k, None)   # lägena läkta

            # v0.19: råa givare ut på MQTT (HA-discovery). ute är temperaturen
            # regleringen FAKTISKT använder (MQTT-topic el. Open-Meteo-fallboll),
            # inne är den konfigurerade inne-rollens senaste värde. Publiceras
            # varje cykel oavsett om auto/inject är på, så HA-graferna syns alltid.
            if ute_now is not None:
                mqtt_bus.client.publish(T("ute/temp_c"), round(ute_now, 2),
                               retain=True, qos=1)
            if indoor is not None:
                mqtt_bus.client.publish(T("room/temp_c"), indoor[1],
                               retain=True, qos=1)
            # v0.23: schemat ut på MQTT (discovery-sensor "Nästa
            # mål"); tomt retained-meddelande töcker sensorn vid inget schema.
            if a.get("next_target"):
                ntp = dict(a["next_target"])
                ntp["eta_s"] = int(nt_eta) if nt_eta is not None else None
                if nt_ts:
                    try:
                        ntp["deadline_iso"] = datetime.fromtimestamp(
                            nt_ts, ZoneInfo(CONFIG["location"].get(
                                "tz", "Europe/Stockholm"))).isoformat()
                    except Exception:
                        ntp["deadline_iso"] = None
                payload = json.dumps(ntp)
            else:
                # v1.7.10: tom sträng är ogiltig JSON och spammar HA-loggen
                # ("Erroneous JSON" + value_json undefined varje minut) -
                # publicera ett tomt objekt istället.
                payload = "{}"
            # v1.7.10: publicera bara vid ändring - retained ligger kvar på
            # brokern, så HA behöver inte få samma payload varje minut.
            with _lock:
                if _state.get("last_next_target") == payload:
                    payload = None
                else:
                    _state["last_next_target"] = payload
            if payload is not None:
                mqtt_bus.client.publish(T("next_target/json"), payload,
                               retain=True, qos=1)

            batch = {}   # v0.24: cykelns mätvärden, EN commit i slutet
            # v1.2: sekundärsidan (husets egen krets) - observation, aldrig ett
            # regleringsingång. Speglar källan till sec/... och härleder ΔT.
            batch.update(publish_secondary(mqtt_bus.client))
            if inject_c is not None and reg is not None:
                inject_c, influence_c = apply_regulation(
                    inject_c, reg, ute_now, p)
                mqtt_bus.client.publish(T("room/ar_c"), reg["ar_c"],
                               retain=True, qos=1)
                mqtt_bus.client.publish(T("room/bor_c"), reg["bor_c"],
                               retain=True, qos=1)
                batch["ar_c"] = reg["ar_c"]    # display/marsdata; regulatorn
                batch["err_c"] = reg["err"]    # läser RÅ indoor_temp_c
                if dirty:   # bands/p_bal uppdaterat: minnet består omstarten
                    save_config(CONFIG)
                with _lock:
                    _state["last_reg"] = reg
            publish_on = CONFIG["publish"].get("inject") == "on"
            if inject_c is not None:
                with _lock:
                    _state["inject_c"] = inject_c
                    _state["influence_c"] = influence_c
                    _state["inject_parts"] = inject_parts
                    _state["last_calc"] = time.time()
                if publish_on:
                    mqtt_bus.client.publish(T("inject/temp_c"), inject_c,
                                   retain=True, qos=1)
                    # v1.6.1: delposterna ut som JSON sa de gar att grafa i HA
                    # (influence sjalv sager inget om VILKEN term som drog).
                    if inject_parts:
                        mqtt_bus.client.publish(T("inject/parts"), json.dumps(
                            inject_parts, ensure_ascii=False),
                            retain=True, qos=1)
                    mqtt_bus.client.publish(T("influence/c"), influence_c,
                                   retain=True, qos=1)
                mqtt_bus.client.publish(T("mode"), CONFIG["injector"]["mode"],
                               retain=True, qos=1)
                mqtt_bus.client.publish(T("offset/c"),
                               CONFIG["injector"]["offset_c"],
                               retain=True, qos=1)
                batch["inject_c"] = inject_c
                batch["influence_c"] = influence_c
            # v0.24: ESP32-kontraktet varje cykel, även utan värde (temp_c
            # null => ESP32 släpper reläet), med tidsstämpel och löpnummer.
            seq += 1
            mqtt_bus.client.publish(T("inject/json"), json.dumps(inject_payload(
                inject_c, influence_c, CONFIG["injector"]["mode"],
                time.time(), seq, publish_on)), retain=True, qos=1)
            mqtt_bus.client.publish(T("heartbeat"), "online", retain=True, qos=1)
            for role in ROLES:
                val = get_sample(role, sample_max_age(role))
                if val is not None:
                    batch[role] = val
            log_samples(batch)
            log_energy_hour()
            HEARTBEAT_FILE.write_text(str(int(time.time())))
        except Exception:
            import traceback
            traceback.print_exc()
        time.sleep(CYCLE_S)


def tap_gate_msg(reg, samples, now) -> str:
    """En rad for DHW-grinden - UTAN att peka ut en orsak.

    Tappmataren (wmbus) sander var ~100 s, Multical 402 var 16:e. Vardena ar
    alltsa aldrig samtidiga, och pausen kan komma fran endera grenen i
    regulatorn. Darfor visas bada sidorna med sin egen alder, i stallet for att
    app.py gissar vilken som utloste den - den logiken bor i regulatorn, och en
    gissning har blir fel just nar tappmataren ar stendod.

    Aldern ar poangen: ett tappvarde som ar 95 s gammalt ar inte en matning av
    samma sekund som effekten, och det ska synas pa raden.
    """
    def age(role):
        rec = samples.get(role) or {}
        ts = rec.get("ts")
        return f" ({int(now - ts)} s)" if ts else ""

    parts = []
    prim = []
    if reg.get("pw") is not None:
        prim.append(f"{float(reg['pw']):.1f} kW")
    if reg.get("flow_lh") is not None:
        prim.append(f"{float(reg['flow_lh']):.0f} l/h")
    if prim:
        parts.append("prim\u00e4rsida " + " / ".join(prim) + age("fjv_power_kw"))
    if reg.get("tapflow") is not None:
        parts.append(f"tappvatten {float(reg['tapflow']):.2f} m3/h"
                     + age("tapwater_flow_m3h"))
    if not parts:
        parts.append("ok\u00e4nd orsak")
    return ("tappstopp: " + " \u00b7 ".join(parts)
            + " \u2014 balansinl\u00e4rning och effektkorrigering pausad")


