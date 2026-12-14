"""SQLite-lagring: samples.db (marsregressionen) + minnestabell for sedda topics."""
import json
import sqlite3
import time

from state import DB_PATH, _db_lock, T, _seen, _lock, CONFIG
from regulator import prune_seen

# --------------------------------------------------------------------------
# SQLite: underlaget för marsregressionen I = c + d*T_ute
# --------------------------------------------------------------------------

# Anslutningen delas av flera trådar (control_loop skriver, webtrådar läser
# i dashboarden) => ett lås krävs: check_same_thread=False stänger bara av
# pysqlites trådkontroll, den skyddar inte mot samtidig access.
_db = sqlite3.connect(DB_PATH, check_same_thread=False)
with _db_lock:
    _db.execute("CREATE TABLE IF NOT EXISTS samples ("
                " ts INTEGER NOT NULL, key TEXT NOT NULL, value REAL NOT NULL,"
                " PRIMARY KEY (ts, key))")
    _db.execute("CREATE INDEX IF NOT EXISTS idx_samples_key ON samples(key, ts)")
    try:
        _db.execute("PRAGMA journal_mode=WAL")  # låser mindre vid läs/skriv samtidigt
    except sqlite3.Error:
        pass   # journal-läget är en optimering, inte ett krav
    _db.commit()


def log_sample(key: str, value: float) -> None:
    with _db_lock:
        _db.execute("INSERT OR REPLACE INTO samples VALUES (?,?,?)",
                    (int(time.time()), key, float(value)))
        _db.commit()


def log_samples(values: dict) -> None:
    """v0.24: hela cykelns mätvärden i EN transaktion (en commit per minut
    i stället för ~12): färre fsync mot Pi:ns SD-kort."""
    if not values:
        return
    ts = int(time.time())
    rows = [(ts, k, float(v)) for k, v in values.items() if v is not None]
    with _db_lock:
        _db.executemany("INSERT OR REPLACE INTO samples VALUES (?,?,?)", rows)
        _db.commit()


def read_series(key: str, seconds: int):
    since = int(time.time() - seconds)
    with _db_lock:
        return _db.execute(
            "SELECT ts, value FROM samples WHERE key=? AND ts>=? ORDER BY ts",
            (key, since)).fetchall()


def prune_samples(retention_days: int) -> int:
    """Gallra gamla rader ur samples.db (körs ~dagligen från control_loop).
    ~10 rader/min utan rensning = flera miljoner rader per år."""
    if retention_days and int(retention_days) > 0:
        cutoff = int(time.time() - int(retention_days) * 86400)
        with _db_lock:
            cur = _db.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
            _db.commit()
            return cur.rowcount
    return 0



def record_seen(msg) -> None:
    """Minnestabell över allt som publicerats (topicutforskaren i webb-UI:t).
    JSON-objekt med numeriska värden bryts ut per nyckel i 'fields'.
    Eget/styrtopic (mqtt-rva-heat/) loggas inte: det ar bokföring av egna
    utmatningar, inte ingangar."""
    if msg.topic.startswith(T("")):
        return
    try:
        payload = msg.payload.decode("utf-8", "replace")[:80]
    except Exception:
        payload = ""
    fields = {}
    try:
        obj = json.loads(msg.payload)
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, (int, float)):
                    fields[k] = v
                elif isinstance(v, str):
                    try:
                        fields[k] = float(v)  # siffror som strängar
                    except ValueError:
                        pass
    except (TypeError, ValueError):
        pass
    with _lock:
        _seen[msg.topic] = {"payload": payload, "ts": time.time(),
                            "fields": fields}
        if len(_seen) > 3000:  # kapa: släpp de äldsta
            for t in sorted(_seen, key=lambda k: _seen[k]["ts"])[:1000]:
                del _seen[t]
        # v0.26 (#8): tidsfönster - gallra äldre än explorer_window_s
        # (amorterat: bara när tabellen växer, inte varje meddelande)
        if len(_seen) > 500:
            prune_seen(_seen, time.time(),
                       CONFIG["mqtt"].get("explorer_window_s", 86400))


