"""Delad körningstillstånd: paths, konstanter, lås, CONFIG, _state, _seen, DB-handtag.

Alla andra moduler importerar från state - här bor det som flera moduler
behöver, så att ingen cirkelimport uppstår (state importerar config/store
först när alla egna namn är definierade)."""
import os
import threading
import time
from pathlib import Path

# --------------------------------------------------------------------------
# Konfiguration och beständighet
# --------------------------------------------------------------------------

DATA = Path(os.environ.get("MQTT_RVA_HEAT_DATA", "/data"))
DATA = Path(os.environ.get("MQTT_RVA_HEAT_DATA", "/data"))
CONFIG_PATH = DATA / "config.json"
DB_PATH = DATA / "samples.db"
HEARTBEAT_FILE = DATA / "heartbeat"
DATA.mkdir(parents=True, exist_ok=True)

WEB_PORT = int(os.environ.get("MQTT_RVA_HEAT_PORT", "8080"))
# v1.7.4: satts som ARG/ENV i Dockerfile fran taggnamnet (CI). Kor man ur
# kallkoden star det "dev". Utan det har gar det inte att svara pa "vilken
# version kor jag?" nar imagen heter :latest.
VERSION = os.environ.get("MRH_VERSION", "dev")
CYCLE_S = 60  # injektionsberäkning/publicering/logging

# ---- logg rakt till stdout: `docker logs mqtt-rva-heat` -----------------------------
_log_states: dict = {}    # nyckel -> senaste meddelandet (endast ändringar loggas)
_log_first: set = set()  # roller som redan loggats första gången
_retained_warned: set = set()  # topics dar vi varnat for retained skrap
_log_lock = threading.Lock()  # _log_states/_log_first nås från flera trådar


def log(msg: str) -> None:
    """Tidsstämplad rad till stdout (python -u, docker logs)."""
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


def log_change(key: str, msg: str) -> None:
    """Logga bara om tillståndet ändrats sedan förra raden för nyckeln."""
    with _log_lock:
        if _log_states.get(key) != msg:
            _log_states[key] = msg
            log(msg)


# v0.24: lås för all mutation/skrivning av CONFIG (se config.py)
_cfg_lock = threading.RLock()
CONFIG_BAK = CONFIG_PATH.with_suffix(".bak")

# --------------------------------------------------------------------------
# Körningstillstånd
# --------------------------------------------------------------------------

_lock = threading.Lock()
_state = {
    "samples": {},        # roll -> {"ts", "value", "topic"}
    "weather": {},        # se poll_weather
    "mqtt_connected": False,
    "mqtt_error": "",
    "inject_c": None,
    "influence_c": None,
    "inject_parts": None,
    "last_calc": 0,
    "last_weather_ok": 0,
    "weather_stale": False,
    "esp32": {},          # v0.26: senast mottagna mqtt-rva-heat/esp32/status (+lwt, ts)
    "injector_stale": False,  # v0.26: ESP32 svarar inte / offline -> frys inlärning
    "last_learn": 0,      # regulatorn: senaste lärtillfället (bands-minnet)
    "last_reg": None,     # senaste reglersvar (dashboarden)
    "last_prune": 0,      # senaste gallringen av samples.db
    "sec_mirror": {},     # v1.2: roll -> sample-ts vi senast speglade till sec/...
    "boot_ts": time.time(),
}


# MQTT-bokföring som delas mellan mqtt_bus, store och web
_topic_to_role: dict = {}
_role_json_key: dict = {}
_seen: dict = {}
_NOISE_KEYS = {"rssi", "linkquality", "lqi", "battery", "voltage",
               "last_seen", "elapsed", "strength"}
_mqtt_rebuild = threading.Event()
_db_lock = threading.Lock()  # delas med store.py (definieras här, före store-importen)

# config.py behöver bara state-namn vid anropstid -> säker cirkel
from config import load_config

CONFIG = load_config()

PREFIX = str(CONFIG["mqtt"].get("topic_prefix") or "mqtt-rva-heat")


def T(suffix: str) -> str:
    """Bygg ett eget MQTT-topic under det konfigurerade prefixet."""
    return f"{PREFIX}/{suffix}"

# store öppnar databasen när state är klar


def sec_expire_s() -> int:
    """Hur länge ett sekundärvärde får vara tyst innan det räknas som dött."""
    try:
        return max(60, int(CONFIG["plant"].get("expire_after_s") or 1800))
    except (TypeError, ValueError):
        return 1800

from store import _db, _db_lock, log_sample, log_samples, read_series, prune_samples, record_seen  # noqa: F401 - re-export
