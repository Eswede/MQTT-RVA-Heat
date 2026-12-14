"""MQTT: klient, prenumerationer, kommandon, discovery, publicering."""
import json
import time

import paho.mqtt.client as mqtt

from state import (CONFIG, T, _state, _lock, _topic_to_role,
                   _role_json_key, _NOISE_KEYS, _mqtt_rebuild, _cfg_lock, _retained_warned, _log_first, log, log_change, CYCLE_S, sec_expire_s)
from store import record_seen
from config import save_config
from regulator import (parse_esp32_status, _parse_next_target)

def parse_value(payload: bytes, key: str = None):
    """Tal, tal-i-JSON eller strängsiffra -> float, annars None.
    key: hämta en viss nyckel ur ett JSON-objekt (t.ex. 'temp1')."""
    try:
        return float(payload)
    except (TypeError, ValueError):
        pass
    try:
        obj = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if isinstance(obj, dict):
        if key:
            v = obj.get(key)
            if isinstance(v, (int, float)):
                return float(v)
            if isinstance(v, str):
                try:
                    return float(v)   # "72.18" som sträng i JSON
                except ValueError:
                    return None
            return None
        for k in ("state", "value", "temperature"):
            if k in obj and isinstance(obj[k], (int, float)):
                return float(obj[k])
        for k, v in obj.items():
            if k not in _NOISE_KEYS and isinstance(v, (int, float)):
                return float(v)  # rätt mätvärde, inte rssi/battery/linkquality
    if isinstance(obj, (int, float)):
        return float(obj)
    return None


def discovery_cfg(unique_id, name, state_topic, uom, device_class=None,
                  expire_after=None):
    cfg = {
        "name": name, "unique_id": unique_id, "object_id": unique_id,
        "state_topic": state_topic,
        "unit_of_measurement": uom, "state_class": "measurement",
        "device": {"identifiers": ["mqtt-rva-heat"], "name": "MQTT RVA Heat",
                   "model": "ESP32-S3 injector", "manufacturer": "(open source)"},
    }
    if device_class:
        cfg["device_class"] = device_class
    if expire_after:
        cfg["expire_after"] = int(expire_after)
    return json.dumps(cfg)


# v1.1: Inject/Influence publiceras bara när publish.inject = "on"
# (control_loop). Stängs publiceringen av ligger deras retained-meddelanden
# kvar och HA visar ett fruset värde som ser levande ut - det var sista
# siffran före avstängningen. expire_after gör entiteten "unavailable" i
# stället, med SAMMA 3 x CYCLE_S som ESP32:ns valid_s i inject_payload och
# dess vakthund i firmware. Ett kontrakt, tre konsumenter.
# v1.2: sekundärsidans värden är observation med en producent som kan tystna
# (batterigivare i dag, ESP32:ns DS18B20 i morgon). De får samma behandling:
# expire_after => HA visar "unavailable" i stället för ett fruset värde som
# ser levande ut. Tiden är plant.expire_after_s (default 30 min), inte 180 s,
# eftersom givaren rapporterar glest med flit.
_SEC_EXPIRE_UIDS = ("mqtt_rva_heat_sec_fram_c", "mqtt_rva_heat_sec_retur_c",
                    "mqtt_rva_heat_sec_delta_k")
_EXPIRE_UIDS = ("mqtt_rva_heat_inject_temp_c", "mqtt_rva_heat_influence_c")


def publish_discovery(client):
    if CONFIG["publish"].get("discovery") != "on":
        return
    ph = max(1, int(CONFIG["injector"].get("pre_hours", 6)))
    pre = "homeassistant/sensor"
    items = [
        ("mqtt_rva_heat_inject_temp_c", "Injected Outdoor",
         T("inject/temp_c"), "°C", "temperature"),
        ("mqtt_rva_heat_influence_c", "Influence",
         T("influence/c"), "°C", "temperature"),
        ("mqtt_rva_heat_koldfaktor_c", "Köldfaktor",
         T("koldfaktor/c"), "°C", "temperature"),
        ("mqtt_rva_heat_solar_wm2", "Solinstrålning",
         T("solar/wm2"), "W/m²", "irradiance"),
        ("mqtt_rva_heat_forecast_solar_wm2",
         f"Solinstrålningprognos ({ph} h)",
         T("forecast/solar_wm2"), "W/m²", "irradiance"),
        ("mqtt_rva_heat_forecast_temp_c",
         f"Prognostemp ({ph} h)",
         T("forecast/temp_c"), "°C", "temperature"),
        ("mqtt_rva_heat_forecast_drop_c",
         f"Prognosändring ({ph} h)",
         T("forecast/drop_c"), "°C", None),
        ("mqtt_rva_heat_forecast_koldfaktor_c",
         f"Köldfaktorprognos ({ph} h)",
         T("forecast/koldfaktor_c"), "°C", "temperature"),
        ("mqtt_rva_heat_mode", "Mode",
         T("mode"), None, None),
        ("mqtt_rva_heat_ute_temp_c", "Utetemperatur",
         T("ute/temp_c"), "°C", "temperature"),
        ("mqtt_rva_heat_room_temp_c", "Rumstemperatur",
         T("room/temp_c"), "°C", "temperature"),
        ("mqtt_rva_heat_room_ar_c", "Rumstemp filtrerad",
         T("room/ar_c"), "°C", "temperature"),
        ("mqtt_rva_heat_room_bor_c", "Börvärde",
         T("room/bor_c"), "°C", "temperature"),
        ("mqtt_rva_heat_next_target_c", "Nästa mål",
         T("next_target/json"), "°C", None),
        # v1.2: sekundärsidan (husets egen krets). Fram/retur matas in av
        # givaren (HA/Zigbee i dag, ESP32:ns DS18B20 i morgon); ΔT härleds.
        ("mqtt_rva_heat_sec_fram_c", "Sekundär framledning",
         T("sec/fram_c"), "°C", "temperature"),
        ("mqtt_rva_heat_sec_retur_c", "Sekundär returledning",
         T("sec/retur_c"), "°C", "temperature"),
        # ΔT är en differens, inte en temperatur: enhet K och ingen
        # device_class, så HA inte enhetsomvandlar skillnaden.
        ("mqtt_rva_heat_sec_delta_k", "Sekundärt ΔT (fram − retur)",
         T("sec/delta_k"), "K", None),
    ]
    for uid, name, topic, uom, dc in items:
        cfg = json.loads(discovery_cfg(uid, name, topic, uom, dc))
        if uid == "mqtt_rva_heat_next_target_c":
            # v0.23: payloaden är JSON => plocka målet + allt som attribut
            cfg["value_template"] = "{{ value_json.target_c }}"
            cfg["json_attributes_topic"] = topic
        if uid in _EXPIRE_UIDS:
            cfg["expire_after"] = 3 * CYCLE_S   # = ESP32:ns valid_s
        if uid in _SEC_EXPIRE_UIDS:
            cfg["expire_after"] = sec_expire_s()
        if uom is None:  # mode: bara en etikett, ingen enhet
            cfg.pop("unit_of_measurement")
            cfg.pop("state_class", None)
            cfg.pop("device_class", None)
        client.publish(f"{pre}/{uid}/config", json.dumps(cfg),
                       retain=True, qos=1)
    # Number-entitet: HA-slider som sätter offset (Påverkan) via MQTT
    num = {
        "name": "Påverkan", "unique_id": "mqtt_rva_heat_offset", "object_id": "mqtt_rva_heat_offset",
        "state_topic": T("offset/c"),
        "command_topic": T("cmd/offset"),
        "min": -10.0, "max": 10.0, "step": 0.1, "mode": "slider",
        "unit_of_measurement": "°C",
        "device": {"identifiers": ["mqtt-rva-heat"], "name": "MQTT RVA Heat",
                   "model": "ESP32-S3 injector", "manufacturer": "(open source)"},
    }
    client.publish("homeassistant/number/mqtt_rva_heat_offset/config",
                   json.dumps(num), retain=True, qos=1)
    # Number-entitet: Bör-värdet (mål-rumstemperatur), styrbar från HA
    num2 = dict(num)
    num2.update({"name": "Börvärde",
                 "unique_id": "mqtt_rva_heat_borvarde", "object_id": "mqtt_rva_heat_borvarde",
                 "device_class": "temperature",
                 "min": 10.0, "max": 30.0, "step": 0.5,
                 "state_topic": T("setpoint/c"),
                 "command_topic": T("cmd/setpoint")})
    client.publish("homeassistant/number/mqtt_rva_heat_borvarde/config",
                   json.dumps(num2), retain=True, qos=1)


def handle_cmd(client, msg) -> None:
    """MQTT-kommandon (t.ex. från HA): cmd/offset <- tal, cmd/mode <- shadow|active."""
    payload = msg.payload.decode("utf-8", "replace").strip()
    sub = msg.topic[len(T("cmd/")):]
    with _cfg_lock:          # v0.24: MQTT-tråden muterar CONFIG under lås
        changed = _apply_cmd(sub, payload)
        if changed:
            save_config(CONFIG)
    if changed:
        publish_state(client)
        log(f"MQTT-kommando: {sub} = {payload}")


def _apply_cmd(sub: str, payload: str) -> bool:
    """Tillämpa ett cmd/-kommando på CONFIG. True om något ändrades.
    Anropas med _cfg_lock taget."""
    changed = False
    if sub == "offset":
        try:
            CONFIG["injector"]["offset_c"] = round(float(payload), 2)
            changed = True
        except ValueError:
            pass
    elif sub == "mode" and payload in ("shadow", "active"):
        CONFIG["injector"]["mode"] = payload
        changed = True
    elif sub == "setpoint":
        try:
            v = round(float(payload), 1)
            if 5 <= v <= 30:
                old = CONFIG["auto"]["setpoint_c"]
                CONFIG["auto"]["setpoint_c"] = v
                if v != old:      # v0.22: settle-klocka för bias-frysen
                    CONFIG["auto"]["setpoint_ts"] = int(time.time())
                # v0.23: setpoint UTANföljande next_target = manuellt val
                # (slider, "borta") => schemat rensas. Schemalagda byten
                # sänder BÅDE cmd/setpoint och cmd/next_target (i den
                # ordningen), så dagsschemat överlever.
                if v != old and CONFIG["auto"].get("next_target"):
                    CONFIG["auto"]["next_target"] = None
                    log("MQTT-kommando: setpoint utan next_target -> "
                        "schemat rensat (manuellt läge vinner)")
                changed = True
        except ValueError:
            pass
    elif sub == "next_target":
        # v0.23: avsikt från HA - mål + klockslag. Ogiltig payload => inget
        # ändras (föregående schema består).
        spec = _parse_next_target(payload)
        if spec is None:
            log(f"MQTT-kommando: ogiltig next_target ignorerad: "
                f"{payload[:80]!r}")
        else:
            CONFIG["auto"]["next_target"] = spec
            log(f"MQTT-kommando: next_target {spec}")
            changed = True
    return changed


def publish_state(client=None) -> None:
    """Offset + mode som retained state, så HA-slidern dashboarden hänger med."""
    if client is None:
        client = globals().get("client")
    if client is None:
        return
    client.publish(T("offset/c"), CONFIG["injector"]["offset_c"],
                   retain=True, qos=1)
    client.publish(T("mode"), CONFIG["injector"]["mode"],
                   retain=True, qos=1)
    client.publish(T("setpoint/c"), CONFIG["auto"]["setpoint_c"],
                   retain=True, qos=1)


def on_connect(client, userdata, flags, reason_code, properties):
    if not getattr(reason_code, "is_failure", True):
        client.publish(T("heartbeat"), "online", retain=True, qos=1)
        with _lock:
            _state["mqtt_connected"] = True
            _state["mqtt_error"] = ""
        client.subscribe(T("cmd/#"), qos=1)
        # v0.27.3: ESP32-injektorns status/LWT alltid, oberoende av utforskaren
        # (utforskaren prenumererar bara på # när den är på; utan den skulle
        # esp32/status aldrig nå hjärnan och chipen blev "ESP32: -")
        client.subscribe(T("esp32/status"), qos=1)
        client.subscribe(T("esp32/lwt"), qos=1)
        if CONFIG["mqtt"].get("explorer", "on") == "on":
            client.subscribe("#", qos=0)  # topicutforskaren: se allt på busen
        for role, spec in CONFIG["topics"].items():
            if spec:
                base, _, key = spec.partition("|")  # topic|json-nyckel
                client.subscribe(base, qos=1)
                with _lock:
                    lst = _topic_to_role.setdefault(base, [])
                    if role not in lst:      # samma topic kan mata flera roller
                        lst.append(role)
                    _role_json_key[role] = key or ""
        publish_discovery(client)
        n = sum(1 for s in CONFIG["topics"].values() if s)
        log(f"MQTT ansluten {CONFIG['mqtt']['host']}:{CONFIG['mqtt']['port']}"
            f" ({n} rollkopplingar, utforskare "
            f"{'på' if CONFIG['mqtt'].get('explorer', 'on') == 'on' else 'av'})")
    else:
        with _lock:
            _state["mqtt_error"] = f"connect misslyckades: {reason_code}"
        log_change("conn", f"MQTT connect misslyckades: {reason_code}")


def on_disconnect(client, userdata, flags, reason_code, properties):
    with _lock:
        _state["mqtt_connected"] = False
        _state["mqtt_error"] = f"frånkopplad: {reason_code}"
    log_change("disc", f"MQTT frånkopplad: {reason_code}")


def on_message(client, userdata, msg):
    if msg.topic.startswith(T("cmd/")):
        handle_cmd(client, msg)  # kommandon från HA (setpoint, mode)
        return
    # v0.26: ESP32-injektorns status/LWT konsumeras direkt (inte som roll):
    # granskningspunkt #5 - hjärnan ska veta vad injectorn gör.
    if msg.topic == T("esp32/status"):
        data = parse_esp32_status(msg.payload)
        if data is not None:
            with _lock:
                data["ts"] = time.time()
                prev = _state["esp32"]
                if "lwt" in prev:
                    data["lwt"] = prev["lwt"]
                _state["esp32"] = data
        return
    if msg.topic == T("esp32/lwt"):
        txt = msg.payload.decode("utf-8", "replace").strip()
        with _lock:
            esp = dict(_state["esp32"])
            esp["lwt"] = txt
            _state["esp32"] = esp
        return
    record_seen(msg)          # minnestabellen: ALLA topics, aven rollkopplade
    with _lock:               # mqtt_manager kan tömma maparna parallellt
        roles = list(_topic_to_role.get(msg.topic) or [])
        jkeys = {r: _role_json_key.get(r) for r in roles}
    if not roles:
        return
    # v1.2.6: ett retained-meddelande som levereras vid prenumerationen ar ett
    # MINNE, inte en matning. Utan den har vakten blev ett kvarglomt
    # retain-varde en levande givare: det levereras om vid varje ateranslutning,
    # stemplas med ankomsttiden och ser farskt ut i plant.expire_after_s
    # sekunder (30 min) - och dyker upp igen vid nasta omstart. Precis den
    # fallan expire_after finns for att tappa, fast pa vara egna indata.
    #
    # MQTT 3.1.1 [MQTT-3.3.1-8/-9]: retain-flaggan pa en LEVERANS ar 1 bara
    # nar meddelandet skickas ut pa nytt for en ny prenumeration. En vanlig
    # publicering till en befintlig prenumerant kommer alltid med retain=0.
    # Alltsa: retain=1 har betyder "gammalt minne", aldrig "ny matning".
    if getattr(msg, "retain", 0):
        with _lock:
            first_warn = msg.topic not in _retained_warned
            if first_warn:
                _retained_warned.add(msg.topic)
        if first_warn:
            log(f"VARNING: retained meddelande pa {msg.topic} ignoreras - "
                "det ar ett minne, inte en matning. Rensa med: mosquitto_pub "
                f"-t '{msg.topic}' -r -n")
        return
    for role in roles:  # en topic kan mata flera roller (t1_c + t2_c)
        val = parse_value(msg.payload, jkeys.get(role) or None)
        if val is None:
            continue
        with _lock:
            _state["samples"][role] = {"ts": time.time(), "value": val,
                                       "topic": msg.topic}
            first = role not in _log_first
            _log_first.add(role)
        if first:
            # v1.2.9: {:g} i stallet for ra float - "37.050000000000004"
            # och 37.05 ar samma tal, men bara det ena gar att lasa.
            shown = f"{val:g}" if isinstance(val, float) else val
            log(f"roll {role} = {shown} ({msg.topic})   [första värdet]")


def build_client():
    c = CONFIG["mqtt"]
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=c["client_id"])
    client.will_set(T("heartbeat"), "offline", qos=1, retain=True)
    if c["user"]:
        client.username_pw_set(c["user"], c["pass"])
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    return client


client = build_client()
_loop_started = False


def mqtt_manager():
    """Håller kopplingen vid liv; bygger om klienten vid konfigurationsändring.
    connect_async + loop_start återansluter automatiskt vid driftstörningar."""
    global client, _loop_started
    while True:
        if _mqtt_rebuild.is_set():
            _mqtt_rebuild.clear()
            log("MQTT-klient byggs om (ny konfiguration)")
            try:
                client.loop_stop()
                client.disconnect()
            except Exception:
                pass
            with _lock:
                _topic_to_role.clear()
                _role_json_key.clear()
            client = build_client()
            _loop_started = False
        host, port = CONFIG["mqtt"]["host"], int(CONFIG["mqtt"]["port"])
        if host and not _loop_started:
            try:
                client.connect_async(host, port, keepalive=60)
                client.loop_start()
                _loop_started = True
            except Exception as exc:
                with _lock:
                    _state["mqtt_error"] = f"connect-fel: {exc}"
                log_change("conn", f"MQTT connect-fel: {exc}")
        time.sleep(5)

