"""
MQTT RVA Heat: fristående värmeregulator (FastAPI + MQTT + SQLite).

Koden är uppdelad i moduler (v1.7.7):
  state.py    - delad körningsstate: paths, lås, CONFIG, _state, _seen, DB
  config.py   - ROLES, DEFAULT_CONFIG, load/save/prune av config.json
  store.py    - SQLite: samples.db + minnestabell över sedda topics
  mqtt_bus.py - MQTT-klient, prenumerationer, kommandon, discovery
  weather.py  - Open-Meteo + EC-köldfaktor + prognos
  control.py  - control_loop: injektionsberäkning, publicering, loggning
  regulator.py- rena reglerfunktioner (auto_regulate, compute_inject, ...)
  web.py      - FastAPI-app, CSS, Jinja-mallar, alla routes

Denna fil är bara en fasad: den re-exporterar alla publika namn så att
`import app; app.CONFIG` m.m. fungerar precis som tidigare (testerna
bygger på det), plus entrypointen.

Kör:  python app.py   (se Dockerfile)
Ändringslogg: se CHANGELOG.md.
"""
import threading

import state  # noqa: F401 - app.state.* (tester byter CONFIG_PATH via state)

import uvicorn
from markupsafe import Markup

from state import (DATA, CONFIG_PATH, DB_PATH, HEARTBEAT_FILE, WEB_PORT,
                   VERSION, CYCLE_S, _log_states, _log_first, _retained_warned,
                   _log_lock, log, log_change, _cfg_lock, CONFIG_BAK, _lock,
                   _state, _topic_to_role, _role_json_key, _seen, _NOISE_KEYS,
                   _mqtt_rebuild, CONFIG, PREFIX, T, _db, _db_lock)
from config import ROLES, DEFAULT_CONFIG, load_config, save_config, prune_stale_roles
from store import log_sample, log_samples, read_series, prune_samples, record_seen
from mqtt_bus import (parse_value, discovery_cfg, publish_discovery,
                      handle_cmd, _apply_cmd, publish_state, on_connect, client,
                      on_disconnect, on_message, build_client, mqtt_manager)
from weather import ec_koldfaktor, _now_label, poll_weather, weather_loop, OM_URL
from control import (get_sample, sec_expire_s, sample_max_age, role_topic,
                     publish_secondary, log_energy_hour, current_ute,
                     weather_max_age_s, run_schedule, inject_payload,
                     control_loop, _SEC_ROLES, tap_gate_msg)
from regulator import (  # noqa: F401 - publika via app.*
                       QAC31_HW_MIN_C, QAC31_HW_MAX_C, prune_seen, interp_weather_temp, fresh_weather,
                       parse_esp32_status, ESP32_STATUS_MAX_AGE_S,
                       injector_stale, esp32_chip, clip_inject, _slope_c_h,
                       _t1_netfault, _parse_next_target, _next_deadline_ts,
                       _bias_at, _band_key, _band_value, commission_curve,
                       compute_inject_parts,
                       _k_upp_for, learn_k_upp, evaluate_next_target,
                       auto_regulate, apply_regulation)
from regulator import compute_inject as _compute_inject
from web import (app, same_origin, csrf_guard, CSS, BASE_T, DASH_T, SETUP_T,
                 TUNE_T, TOPICS_T, GEO_T, GEO_URL, render, fmt_age, topic_diag,
                ingangar_rows, dashboard, setup_get, setup_post, _setup_apply,
                 _form_to_config_ports, _tune_apply, topics, topics_use,
                 topics_save, tune_get, api_state, static_file, geo_search,
                 geo_set, healthz, _UNSAFE_GET, _STATIC_DIR, _STATIC_TYPES, _influence_parts_html)


# v0.26 (#9): rena funktioner ligger i regulator.py; app.py wrappar bara det
# som behöver CONFIG-defaults.
def compute_inject(ute, w=None, p=None):
    """Som regulator.compute_inject, men p defaultar till CONFIG["injector"]."""
    return _compute_inject(ute, w, p if p is not None else CONFIG["injector"])


if __name__ == "__main__":
    log(f"startar: mqtt-rva-heat {VERSION} - webb på port "
        f"{WEB_PORT}, data i {DATA}, mqtt {CONFIG['mqtt']['host'] or 'ej satt'}"
        f" | mode {CONFIG['injector']['mode']}, reglering "
        f"{CONFIG['auto'].get('enabled', 'off')}")
    threading.Thread(target=mqtt_manager, daemon=True).start()
    threading.Thread(target=weather_loop, daemon=True).start()
    threading.Thread(target=control_loop, daemon=True).start()
    uvicorn.run(app, host="0.0.0.0", port=WEB_PORT, log_level="warning")
