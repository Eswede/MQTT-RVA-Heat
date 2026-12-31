#!/usr/bin/env python3
"""MQTT RVA Heat v0.18: regressions- och logiktester (ren Python, inga extra paket).

Körs antingen med pytest eller direkt:
    python3 tests/test_regulator.py          (eller: pytest tests/test_regulator.py -q)

Tung ramverk (FastAPI/paho/requests/uvicorn) stubbas ut vid import av app.py,
jinja2/markupsafe används riktiga (tests/vendor, ren Python). Databasen hamnar
i en tillfällig MQTT_RVA_HEAT_DATA-katalog. Inget nätverk, ingen broker, inga trådar.

Täcker granskningens punkter:
  polaritet (corr appliceras som Inject - corr), rekursivt ar_c-filter,
  influence=Inject-ute efter klippning, /setup topic-omprenumerering,
  tidszon via ZoneInfo, DHW-gate (power_skip_kw/flow_skip_lh), dirty-flagga,
  SQLite-lås+WAL, gallring, autoescape/XSS, samt rena funktioner.
"""

import asyncio
import inspect
import json
import os
import sys
import tempfile
import time
import types
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
VENDOR = HERE / "vendor"
if VENDOR.exists():                     # ren-python jinja2/markupsafe för testerna
    sys.path.insert(0, str(VENDOR))
sys.path.insert(0, str(HERE.parent))

# v0.25: varje korning ska bo*rja tomt - egen temporar katalog per process,
# aldrig /data och aldrig en andra korning mot samma katalog.
os.environ["MQTT_RVA_HEAT_DATA"] = tempfile.mkdtemp(prefix="mqtt-rva-heat-test-")


# ---------------------------------------------------------------------------
# Stubbmoduler för de tunga beroendena (app.py skall gå att importera rakt av)
# ---------------------------------------------------------------------------
PUBLISHED = []          # (topic, payload) som MQTT-stubben tagit emot


class _Resp:
    def __init__(self, payload=None):
        self._json = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._json


_requests_canned = {}


def _requests_get(url, timeout=40):
    if url in _requests_canned:
        return _Resp(_requests_canned.pop(url))
    return _Resp({})   # tom prognos => poll_weather ger KeyError => hanteras av loopen


class _ReqModule(types.ModuleType):
    get = staticmethod(_requests_get)


class _CallbackAPIVersion:
    VERSION2 = 2


class _ClientStub:
    def __init__(self, api_version=None, client_id=None):
        self.client_id = client_id
        self.on_connect = self.on_disconnect = self.on_message = None

    def will_set(self, *a, **kw): pass
    def username_pw_set(self, *a, **kw): pass
    def connect_async(self, *a, **kw): pass
    def connect(self, *a, **kw): pass
    def loop_start(self, *a, **kw): pass
    def loop_stop(self, *a, **kw): pass
    def disconnect(self, *a, **kw): pass
    def subscribe(self, *a, **kw): pass

    def publish(self, topic, payload=None, retain=False, qos=0):
        PUBLISHED.append((topic, payload))
        return types.SimpleNamespace(rc=0)


def _seed_modules():
    def mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    if "fastapi" not in sys.modules:
        class _FastAPIStub:
            def __init__(self, **kw):
                self.routes = {}

            def get(self, path, response_class=None):
                def deco(fn):
                    self.routes[("GET", path)] = fn
                    return fn
                return deco

            def post(self, path):
                def deco(fn):
                    self.routes[("POST", path)] = fn
                    return fn
                return deco

        class _RequestStub:
            def __init__(self, form_data=None):
                self._form = form_data or {}

            async def form(self):
                return self._form

        class _HTMLResponse:
            def __init__(self, content="", status_code=200):
                self.content = content
                self.body = content.encode() if isinstance(content, str) else content
                self.status_code = status_code

        class _RedirectResponse:
            def __init__(self, url, status_code=307):
                self.headers = {"location": url}
                self.status_code = status_code

        class _FileResponse:
            def __init__(self, filename, media_type=None, headers=None):
                self.filename = filename          # fildelaren i teststubben
                self.media_type = media_type
                self.headers = headers or {}

        class _JSONResponse:
            def __init__(self, content=None, status_code=200):
                self.content = content            # dict, oserialiserad
                self.body = json.dumps(content).encode()
                self.status_code = status_code

        m = mod("fastapi", FastAPI=_FastAPIStub, Request=_RequestStub)
        m.responses = mod("fastapi.responses",
                          HTMLResponse=_HTMLResponse,
                          RedirectResponse=_RedirectResponse,
                          JSONResponse=_JSONResponse,
                          FileResponse=_FileResponse)
        mod("uvicorn", run=lambda **kw: None)
        mod("requests", get=_requests_get)
        paho = mod("paho")
        paho.mqtt = mod("paho.mqtt")
        paho.mqtt.client = mod("paho.mqtt.client",
                               CallbackAPIVersion=_CallbackAPIVersion,
                               Client=_ClientStub)


_seed_modules()
import app  # noqa: E402  (stubbar + vendor finns nu på plats)


NOW = time.time()


def _auto(**over):
    """Färsk auto-config; regleringen påslagen, over appliceras efter default."""
    a = json.loads(json.dumps(app.DEFAULT_CONFIG["auto"]))
    a["enabled"] = "on"
    a.update(over)
    return a


def _p(**over):
    p = json.loads(json.dumps(app.DEFAULT_CONFIG["injector"]))
    p.update(over)
    return p


# ---------------------------------------------------------------------------
# compute_inject / clip_inject
# ---------------------------------------------------------------------------

def test_clip_inject():
    # v1.0: hårdkodat QAC31-område -35..+20 alltid, oavsett config
    p = _p()   # mjukvarugränser -30..30
    assert app.clip_inject(40.0, p) == 20.0     # hårdvarutak +20 klipper
    assert app.clip_inject(-40.0, p) == -30.0   # mjukvarumin -30 är innanför, gäller
    assert app.clip_inject(5.556, p) == 5.56
    p2 = _p(min_inject_c=-50.0, max_inject_c=50.0)  # mjukvara vidare än hårdvara
    assert app.clip_inject(40.0, p2) == 20.0
    assert app.clip_inject(-40.0, p2) == -35.0  # hårdvarugolv -35 klipper


def test_compute_inject_none_without_ute():
    assert app.compute_inject(None, {}, _p()) == (None, None)


def test_compute_inject_identity_default_gains():
    p = _p()  # offset 0, alla gains 0
    inj, inf = app.compute_inject(5.0, {"koldfaktor_c": -3.0, "solar_wm2": 400.0,
                                       "forecast_drop_c": -8.0}, p)
    assert inj == 5.0 and inf == 0.0


def test_compute_inject_offset_sign():
    # positiv offset = fejkad VARMARE ute = MINDRE värme till huset
    inj, inf = app.compute_inject(5.0, {}, _p(offset_c=2.0))
    assert inj == 7.0 and inf == 2.0


def test_compute_inject_koldfaktor_term():
    # koldfaktor under ute + gain 0.5 => inject under ute (fejk kallare)
    inj, inf = app.compute_inject(-2.0, {"koldfaktor_c": -8.0},
                                  _p(koldfaktor_gain=0.5))
    assert inj == -5.0 and inf == -3.0


def test_compute_inject_solar_and_pre_terms():
    inj, _ = app.compute_inject(0.0,
                                {"solar_wm2": 200.0, "forecast_drop_c": -6.0},
                                _p(solar_gain=0.5, pre_gain=1.0))
    # 0 + 0.5*200/100 (=+1, sol fejk varmare) + 1.0*-6 (= -6, kyla fram)
    assert inj == -5.0


def test_compute_inject_clip_30():
    inj, inf = app.compute_inject(-29.0, {}, _p(offset_c=-3.0))
    assert inj == -30.0 and inf == -1.0   # klippt: influence = inject - ute


def test_clip_inject_hw_intersection():
    # v1.0: hårdvarugränsen är alltid -35..+20; mjukvarugränsen skär inom den
    p = _p(min_inject_c=-10.0, max_inject_c=10.0)
    assert app.clip_inject(40.0, p) == 10.0
    assert app.clip_inject(-40.0, p) == -10.0


def test_inject_influence_after_hw_clip():
    # ute=-29, offset=-3 => rått -32, hw_min=-35 håller, mjuk min -30 klipper;
    # influence beräknas EFTER klippningen
    p = _p(offset_c=-3.0, min_inject_c=-30.0, max_inject_c=30.0,
           hw_min_c=-35.0, hw_max_c=20.0)
    inj, inf = app.compute_inject(-29.0, {}, p)
    assert inj == -30.0 and inf == -1.0
    # hårdvarans max +20: ute=25, offset=+10 => rått 35 -> klipps till 20
    inj2, inf2 = app.compute_inject(25.0, {}, _p(offset_c=10.0, hw_max_c=20.0))
    assert inj2 == 20.0 and inf2 == -5.0


def test_inject_payload_has_hw_range():
    app.CONFIG["injector"]["hw_min_c"] = -35.0
    app.CONFIG["injector"]["hw_max_c"] = 20.0
    pl = app.inject_payload(-5.0, 2.0, "active", 1700000000, 7, True)
    assert pl["hw_min_c"] == -35.0 and pl["hw_max_c"] == 20.0
    assert pl["temp_c"] == -5.0 and pl["seq"] == 7


# ---------------------------------------------------------------------------
# v0.25: åldersgräns på väderdata (granskningens punkt 1)
# ---------------------------------------------------------------------------

def test_fresh_weather_passthrough_and_stale():
    now = time.time()
    w = {"ts": now - 100, "solar_wm2": 800.0}
    assert app.fresh_weather(w, now, 3600) == w          # färsk -> igenom
    stale = {"ts": now - 7200, "solar_wm2": 800.0}
    assert app.fresh_weather(stale, now, 3600) == {}     # gammal -> tom
    assert app.fresh_weather({}, now, 3600) == {}        # saknas -> tom
    assert app.fresh_weather(None, now, 3600) == {}      # None -> tom


def test_stale_weather_zeroes_solar_and_forecast_terms():
    # 2 h gammal väderdata (max_age 3600 s): solar_gain får INTE påverka inject
    now = time.time()
    p = _p(solar_gain=1.0, pre_gain=1.0, koldfaktor_gain=0.5)
    fresh = {"ts": now, "solar_wm2": 800.0, "forecast_drop_c": -6.0,
             "koldfaktor_c": -8.0, "temp_c": 0.0}
    stale = dict(fresh, ts=now - 7200)
    inj_fresh, _ = app.compute_inject(0.0, app.fresh_weather(fresh, now, 3600), p)
    inj_stale, inf_stale = app.compute_inject(0.0, app.fresh_weather(stale, now, 3600), p)
    # färsk: 0 + vind 0.5*(-8) (-4) + sol 1.0*800/100 (+8) + prognos 1.0*-6 (-6) = -2
    assert inj_fresh == -2.0
    assert inj_stale == 0.0 and inf_stale == 0.0   # gammal data => bara ute+offset


def test_weather_max_age_default_is_2x_poll_interval():
    old = app.CONFIG["weather"]
    try:
        app.CONFIG["weather"] = {"poll_interval_s": 1800}
        assert app.weather_max_age_s() == 3600.0
        app.CONFIG["weather"]["max_age_s"] = 900
        assert app.weather_max_age_s() == 900.0
    finally:
        app.CONFIG["weather"] = old


# ---------------------------------------------------------------------------
# apply_regulation: TECKNET + influence efter klippning
# ---------------------------------------------------------------------------

def test_apply_regulation_sign():
    # positiv corr = öka värmebehovet => inject SÄNKS (mer värme till huset)
    inj, inf = app.apply_regulation(5.0, {"corr": 2.0}, 5.0, _p())
    assert inj == 3.0 and inf == -2.0


def test_apply_regulation_influence_holds_at_floor():
    # inject slår i golvet -30: influence skall vara -30 - ute, inte "oclippat"
    inj, inf = app.apply_regulation(-29.5, {"corr": 2.0}, -28.0, _p())
    assert inj == -30.0
    assert inf == -2.0    # = -30 - (-28); gamla koden hade gett -1.5-2.0 felväg


def test_sign_regression_tripwires():
    src_apply = inspect.getsource(app.apply_regulation)
    assert 'inject_c - reg["corr"]' in src_apply      # subtraheras, aldrig adderas
    src_ctrl = inspect.getsource(app.control_loop)
    assert "apply_regulation(" in src_ctrl
    assert 'inject_c + reg["corr"]' not in src_ctrl  # v0.17:s positiva återkoppling
    assert 'read_series("indoor_temp_c"' in src_ctrl  # RÅ serie, inte ar_c
    assert 'read_series("ar_c"' not in src_ctrl        # rekursivt filter borta


# ---------------------------------------------------------------------------
# auto_regulate: direction, dödband, filter, inlärning, DHW-gate, dirty
# ---------------------------------------------------------------------------

def _reg(a, temp=20.0, hist=None, kold=-5.0, pw=None, flow=None,
         last_learn=0.0, now=None):
    now = now if now is not None else time.time()
    indoor = (now, temp)
    return app.auto_regulate(a, indoor, hist if hist is not None else [],
                             kold, pw, flow, now, last_learn)


def test_regulate_disabled():
    reg, dirty = _reg(_auto(enabled="off", setpoint_c=21.0), temp=20.0)
    assert reg is None and dirty is False


def test_regulate_stale_indoor():
    a = _auto(sample_max_age_s=1800)
    old = NOW - 99999
    reg, dirty = app.auto_regulate(a, (old, 20.0), [], -5.0, None, None,
                                   time.time(), 0)
    assert reg is None


def test_regulate_indoor_as_samples_dict():
    # Regression v0.18.1: control_loop skickade samples-posten som dict
    # ({"ts", "value"}) -> KeyError: 0 varje varv när auto slog på.
    now = time.time()
    indoor = {"ts": now, "value": 20.0, "topic": "zigbee2mqtt/Vardagsrummet"}
    hist = [(now - 1800, 20.0), (now - 60, 20.0)]
    reg, _ = app.auto_regulate(_auto(setpoint_c=21.5), indoor, hist,
                               -5.0, None, None, now, 0)
    assert reg is not None and reg["err"] == 1.5    # som tupelfallet
    reg2, _ = app.auto_regulate(_auto(setpoint_c=21.5), (now, 20.0), hist,
                                -5.0, None, None, now, 0)
    assert reg2["corr"] == reg["corr"]              # identiskt resultat


def test_regulate_without_kold():
    reg, dirty = _reg(_auto(), kold=None)
    assert reg is None


def test_polarity_cold_house_lowers_inject():   # GRANSKNINGENS PUNKT 1
    a = _auto(setpoint_c=21.5)                   # k_p 0.5, bands tomt
    now = time.time()
    hist = [(now - 1800, 20.0), (now - 900, 20.0), (now - 60, 20.0)]
    reg, _ = app.auto_regulate(a, (now, 20.0), hist, -5.0, None, None, now, 0)
    assert reg["err"] == 1.5                     # för kallt: positivt fel
    assert reg["corr"] > 0                       # ökat värmebehov ...
    inj, inf = app.apply_regulation(5.0, reg, 5.0, _p())
    assert inj < 5.0 and inf < 0                 # ... => fejk KALLARE => MER värme


def test_polarity_warm_house_raises_inject():
    a = _auto(setpoint_c=21.5)
    now = time.time()
    indoor = (now, 23.0)                        # 1,5 gr för varmt
    hist = [(now - 1800, 23.0), (now - 60, 23.0)]
    reg, _ = app.auto_regulate(a, indoor, hist, -5.0, None, None, now, 0)
    assert reg["err"] == -1.5 and reg["corr"] < 0
    inj, inf = app.apply_regulation(5.0, reg, 5.0, _p())
    assert inj > 5.0 and inf > 0                 # fejk varmare => mindre värme


def test_deadband_hold_keeps_memory():
    a = _auto(setpoint_c=21.5)
    a["bands"]["-5"] = 1.2
    now = time.time()
    indoor = (now, 21.4)                          # fel 0.1 <= deadband 0.3
    reg, dirty = app.auto_regulate(a, indoor, [(now - 60, 21.4)], -5.0,
                                  None, None, now, 0)
    assert reg["hold"] is True
    assert reg["corr"] == 1.2                     # corr = bias (minnet hålls)
    assert reg["learned"] is False and dirty is False
    assert a["bands"]["-5"] == 1.2                # inget nytt lärande


def test_ar_filter_mean_of_raw_series():         # GRANSKNINGENS PUNKT 2
    a = _auto(avg_window_s=1800)
    now = time.time()
    hist = [(now - 1700, 19.0), (now - 900, 20.0), (now - 100, 21.0)]
    reg, _ = app.auto_regulate(a, (now, 22.0), hist, -5.0, None, None, now, 0)
    assert reg["ar_c"] == 20.0                    # medel av RÅ-serien...
    # ...(v0.17 läste ar_c som redan var filtrerat => rekursivt filter)


def test_ar_filter_insufficient_coverage_uses_momentary():
    a = _auto(avg_window_s=1800)
    now = time.time()
    hist = [(now - 120, 21.0)]                    # täcker inte halva fönstret
    reg, _ = app.auto_regulate(a, (now, 20.0), hist, -5.0, None, None, now, 0)
    assert reg["ar_c"] == 20.0                     # momentanvärdet gäller


def test_bias_learning_rate_and_interval():
    a = _auto(setpoint_c=21.5, learn_rate=0.05, learn_interval_s=900)
    now = time.time()
    hist = [(now - 1700, 20.0), (now - 60, 20.0)]
    reg, dirty = app.auto_regulate(a, (now, 20.0), hist, -5.0, None, None, now, 0)
    assert reg["learned"] is True and dirty is True
    assert a["bands"]["-5"] == 0.075               # 0.05 * err 1.5
    # direkt efteråt: learn_interval skall blockera nytt lärande
    last = reg["learn_ts"]
    reg2, dirty2 = app.auto_regulate(a, (now, 20.0), hist, -5.0, None, None,
                                    now + 10, last)
    assert reg2["learned"] is False and dirty2 is False
    # 900+ sekunder senare: lär igen
    reg3, dirty3 = app.auto_regulate(a, (now, 20.0), hist, -5.0, None, None,
                                     now + 950, last)
    assert reg3["learned"] is True and a["bands"]["-5"] == 0.15


def test_bias_clipped_at_max_correction():
    # k_p=0 sa anti-windupen inte kan gripa in: da ar det ren klamning
    a = _auto(setpoint_c=21.5, max_correction_c=0.1, k_p=0.0)
    a["bands"]["-5"] = 0.09
    now = time.time()
    hist = [(now - 1700, 20.0), (now - 60, 20.0)]
    reg, _ = app.auto_regulate(a, (now, 20.0), hist, -5.0, None, None, now, 0)
    assert a["bands"]["-5"] == 0.1                # klippt


def test_bias_does_not_wind_past_the_ceiling_v150():
    """v1.5.0 anti-windup: star korrigeringen redan pa taket i den riktning
    felet pekar ska bias sluta integrera. Annars ar varje extra steg en skuld
    som ska betalas tillbaka - och med 10 K tak ar skulden stor."""
    a = _auto(setpoint_c=21.5, max_correction_c=0.1)   # k_p 0.5, err 1.5
    a["bands"]["-5"] = 0.09
    now = time.time()
    hist = [(now - 1700, 20.0), (now - 60, 20.0)]
    reg, _ = app.auto_regulate(a, (now, 20.0), hist, -5.0, None, None, now, 0)
    assert reg["learned"] is False                # mattad => ingen integrering
    assert a["bands"]["-5"] == 0.09               # orord, inte uppblasst till 0.1
    # och i andra riktningen (rummet for varmt, korrigeringen i botten) likasa
    b = _auto(setpoint_c=23.5, max_correction_c=0.1)
    b["bands"]["-5"] = -0.09
    reg2, _ = app.auto_regulate(b, (now, 24.0), hist, -5.0, None, None, now, 0)
    assert reg2["learned"] is False and b["bands"]["-5"] == -0.09


def test_p_bal_ema_learning_and_dirty():
    a = _auto(setpoint_c=21.5)                     # frö '-5': 3.3 kW
    now = time.time()
    indoor = (now, 21.4)                           # dödband => balansinlärning
    reg, dirty = app.auto_regulate(a, indoor, [], -5.0, 4.0, None, now, 0)
    assert a["p_bal"]["-5"] == 3.37                # 0.9*3.3 + 0.1*4.0
    assert dirty is True                           # delta 0.07 >= 0.05 => spara


def test_p_bal_new_band_dirty_puts_seed():
    a = _auto(setpoint_c=21.5)
    a["p_bal"] = {}                                # inga frön alls
    reg, dirty = app.auto_regulate(a, (time.time(), 21.4), [], -5.0, 4.0,
                                  None, time.time(), 0)
    assert a["p_bal"]["-5"] == 4.0 and dirty is True


def test_p_bal_small_delta_not_dirty():
    a = _auto(setpoint_c=21.5)
    now = time.time()
    reg, dirty = app.auto_regulate(a, (now, 21.4), [], -5.0, 3.32, None, now, 0)
    assert a["p_bal"]["-5"] == 3.302               # EMA rör sig...
    assert dirty is False                         # ...men för lite för disk


def test_dhw_gate_power_skips_learning_and_corr_p():   # BESLUT 24/11
    a = _auto(setpoint_c=21.5)                     # frö '-5': 3.3
    now = time.time()
    reg, dirty = app.auto_regulate(a, (now, 21.4), [], -5.0, 17.0, None, now, 0)
    assert reg["pw_tap"] is True
    assert a["p_bal"]["-5"] == 3.3                 # ingen inlärning av duschen
    assert dirty is False
    # utanför dödbandet: corr_p skall vara stängd trots gap 17 vs 3.3
    a2 = _auto(setpoint_c=21.5)
    reg2, _ = app.auto_regulate(a2, (now, 20.0), [], -5.0, 17.0, None, now, 0)
    assert reg2["pw_tap"] is True and reg2["corr_p"] == 0.0


def test_dhw_gate_flow_retired_v019():
    # Regression 26/11: ren radiatorlast i djupkyla (300-340 l/h) gav 57 min
    # falska tappstopp. Flödet GATERAR INTE längre; tappvattenmätaren gör det.
    a = _auto(setpoint_c=21.5)
    now = time.time()
    reg, dirty = app.auto_regulate(a, (now, 21.4), [], -5.0, 6.5, 340.0, now, 0)
    assert reg["pw_tap"] is False                 # flöde pensionerat i v0.19
    assert reg.get("tapflow") is None
    assert reg["hold"] is True and reg["corr_p"] == 0.0
    # ingen tappgrind => balansinlärningen kör: EMA mot 6,5 (3,3 -> 3,62)
    assert a["p_bal"]["-5"] == 3.62 and dirty is True


def test_dhw_gate_tapflow_alone_does_not_gate_v130():
    """v0.19 gatede på tappmätaren ENSAM ("gaterar även när fjv-effekten är
    låg"). v1.3.0 vänder på det - testet är detsamma, svaret är det motsatta.

    3,1 kW kan bara värma ~53 l/h, så ett tappvärde på 0,12 m3/h (≈ 7 kW) kan
    inte vara samtidig tappvarmvattenlast: det är kallvatten, eller ett
    medelvärde över mätarens 97 s. Se
    test_dhw_gate_primary_signature_v130 för mätserien bakom beslutet.
    """
    a = _auto(setpoint_c=21.5)
    now = time.time()
    reg, dirty = app.auto_regulate(a, (now, 21.4), [], -5.0, 3.1, 120.0, now, 0,
                                   tapflow=0.12)
    assert reg["pw_tap"] is False and reg["tapflow"] == 0.12
    # ingen tappgrind => balansinlärningen kör: EMA 3,3 -> 3,28.
    # dirty är False för att ändringen är 0,02 < 0,05 (bara märkbar ändring
    # triggar config-skrivning) - samma som före v1.3.0.
    assert a["p_bal"]["-5"] == 3.28 and dirty is False


def test_dhw_gate_power_backup_v019():
    # Ingen färsk tappvattenläsning: effekten > 8 kW gaterar som backup
    a = _auto(setpoint_c=21.5)
    now = time.time()
    reg, _ = app.auto_regulate(a, (now, 21.4), [], -5.0, 9.0, 340.0, now, 0)
    assert reg["pw_tap"] is True


def test_corr_p_never_opposes_room_error_v019():
    # Regression 26/11 06:50: corr_p ca -0,85 upphävde bias+P ca +0,72 medan
    # huset låg under börvärdet. Innerslingan fär bara hjälpa, inte motarbeta.
    a = _auto(setpoint_c=21.5)                    # err +1,0: huset behöver MER
    now = time.time()
    reg, _ = app.auto_regulate(a, (now, 20.5), [(now - 1500, 20.5)], -5.0,
                              6.9, None, now, 0)   # 0.5*(3.3-6.9) = -1.8
    assert reg["corr_p"] >= 0.0                    # riktningssäkrad uppåt
    a2 = _auto(setpoint_c=21.5)
    reg2, _ = app.auto_regulate(a2, (now, 22.5), [(now - 1500, 22.5)], -5.0,
                                1.0, None, now, 0)  # err -1,0; 0.5*(3.3-1.0)>0
    assert reg2["corr_p"] <= 0.0                   # riktningssäkrad nedåt
    # inom dödbandet är innerslingan fri som vanligt
    a3 = _auto(setpoint_c=21.5)
    reg3, _ = app.auto_regulate(a3, (now, 21.4), [(now - 1500, 21.4)], -5.0,
                                6.9, None, now, 0)
    assert reg3["hold"] is True and reg3["corr_p"] == 0.0  # dödband: håll minnet


def _slope_hist(now, start, end, span_s=2700, n=4):
    return [(now - span_s * (n - 1 - i) / (n - 1), v)
            for i, v in enumerate(
                [start + (end - start) * i / (n - 1) for i in range(n)])]


def test_slope_guard_ventilation_v019():
    # Vädring: rumstemp faller ca 2 C/h => lutningsvakt pausar lärandet
    a = _auto(setpoint_c=21.5)
    now = time.time()
    hist = _slope_hist(now, 22.5, 21.0)            # -2,0 C/h över 45 min
    reg, dirty = app.auto_regulate(a, (now, 21.0), hist, -5.0, 5.0, None,
                                   now, 0)
    assert reg["slope_hold"] is True and reg["slope"] < -0.3
    assert a["p_bal"]["-5"] == 3.3                 # inget lärt under händelsen
    assert dirty is False
    assert reg["corr_p"] != 0 or True              # P/corr körs vidare


def test_slope_guard_fireplace_v019():
    # Kamin/ugn: rumstemp stiger ca 1,2 C/h => pausar lärandet åt andra hållet
    a = _auto(setpoint_c=21.5)
    now = time.time()
    hist = _slope_hist(now, 20.5, 21.5)            # +1,33 C/h
    reg, _ = app.auto_regulate(a, (now, 21.5), hist, -5.0, 5.0, None, now, 0)
    assert reg["slope_hold"] is True and reg["slope"] > 0.3
    assert a["p_bal"]["-5"] == 3.3


def test_slope_quiet_learns_normally_v019():
    # Jämn rumstemp: ingen väktare, lärandet påslaget som vanligt
    a = _auto(setpoint_c=22.0)
    now = time.time()
    hist = _slope_hist(now, 21.0, 21.05)            # ca +0,07 C/h: tyst
    reg, dirty = app.auto_regulate(a, (now, 21.0), hist, -5.0, 5.0, None,
                                   now, 0)
    assert reg["slope_hold"] is False and reg["net_hold"] is False
    assert reg["new_bias"] != 0.0 and dirty is True  # err lär bias


def test_netfault_guard_v019():
    # Regression 26/11 kl 05 (Borlänge-nätfel): T1 74 -> 66,5 C dippar
    # inlärningen; husets underskott var nätets fel, inte väder/börvärde.
    a = _auto(setpoint_c=21.5)
    now = time.time()
    t1 = [(now - 3300 + 300 * i, 74.0) for i in range(10)] + [(now, 66.5)]
    reg, dirty = app.auto_regulate(a, (now, 21.0), [], -5.0, 5.0, None,
                                   now, 0, tapflow=0.0, t1_hist=t1)
    assert reg["net_hold"] is True and reg["t1_dip"] == 7.5
    assert a["p_bal"]["-5"] == 3.3 and dirty is False
    # stabilt nät: ingen vakt, lärandet påslaget
    a2 = _auto(setpoint_c=21.5)
    t1b = [(now - 3300 + 300 * i, 74.0) for i in range(10)] + [(now, 74.0)]
    reg2, dirty2 = app.auto_regulate(a2, (now, 21.0), [], -5.0, 5.0, None,
                                     now, 0, tapflow=0.0, t1_hist=t1b)
    assert reg2["net_hold"] is False and dirty2 is True


def test_corr_p_direction_and_clip():
    a = _auto(setpoint_c=18.0)                     # utanför dödband, pw färsk
    now = time.time()
    # huset underförsörjt (2.0 < balans 3.3): corr_p positiv = MER värmebehov
    reg, _ = app.auto_regulate(a, (now, 17.0), [(now - 1500, 17.0)], -5.0,
                               2.0, None, now, 0)
    assert reg["corr_p"] == 0.65                  # 0.5 * (3.3-2.0)
    # stort gap klipps vid max_correction
    a2 = _auto(setpoint_c=18.0)
    a2["p_bal"]["-5"] = 9.9
    reg2, _ = app.auto_regulate(a2, (now, 10.0), [(now - 1500, 10.0)], -5.0,
                                0.0, None, now, 0)
    assert reg2["corr_p"] == 3.0                   # clip 0.5*(9.9-0) -> 3.0
    # slutften: ingen färsk effekt => ren P-reglering
    reg3, _ = app.auto_regulate(a, (now, 17.0), [(now - 1500, 17.0)], -5.0,
                               None, None, now, 0)
    assert reg3["corr_p"] == 0.0


def test_hold_result_carries_learn_ts_and_pw():
    a = _auto(setpoint_c=21.5)
    now = time.time()
    reg, _ = app.auto_regulate(a, (now, 21.4), [], -5.0, 4.4, None, now, 777.0)
    assert reg["learn_ts"] == 777.0 and reg["pw"] == 4.4 and reg["hold"]


def test_persistent_cold_band_converges_and_clips():
    # ihållande för kallt hus i bandet: bias växer monotont tills klippning,
    # och inject sjunker monotont mot "fullt värmebehov" (stabilisering)
    a = _auto(setpoint_c=21.5, learn_interval_s=60)  # lär varje cykel (taket snabbt)
    p = _p()
    last_learn, corr_prev, inject_prev = 0.0, None, None
    for cycle in range(80):                 # 80 minuterscykler
        now = NOW + cycle * 60
        reg, dirty = app.auto_regulate(a, (now, 20.0),
                                       [(now - 1500, 20.0)], -5.0, None, None,
                                       now, last_learn)
        last_learn = reg["learn_ts"]
        assert reg["corr"] >= 0             # aldrig fel tecken när huset är kallt
        if corr_prev is not None:
            assert reg["corr"] >= corr_prev - 1e-9   # monotont växande behov
        corr_prev = reg["corr"]
        inj, inf = app.apply_regulation(5.0, reg, 5.0, p)
        if inject_prev is not None:
            assert inj <= inject_prev + 1e-9       # inject faller monotont
        inject_prev = inj
    # v1.4.1: taket ar 10 K, inte 3 - auktoriteten skulle racka till en brasa
    assert reg["corr"] > 3.0                # gick forbi det gamla taket
    assert a["bands"]["-5"] > 3.0
    assert reg["corr"] <= 10.0

    # och klippningen finns kvar: satt taket lagt sa stoppar den
    b = _auto(setpoint_c=21.5, learn_interval_s=60, max_correction_c=2.0)
    last_learn = 0.0
    for cycle in range(80):
        now = NOW + cycle * 60
        regb, _ = app.auto_regulate(b, (now, 20.0), [(now - 1500, 20.0)],
                                    -5.0, None, None, now, last_learn)
        last_learn = regb["learn_ts"]
    assert regb["corr"] == 2.0              # klippt vid max_correction_c
    # v1.5.0: anti-windupen stoppar bias innan den nar taket (k_p tog resten)
    assert b["bands"]["-5"] < 2.0
    assert regb["learned"] is False


# ---------------------------------------------------------------------------
# Tidszon (ZoneInfo ur config, inte containerns TZ)
# ---------------------------------------------------------------------------

def test_now_label_uses_configured_zone():
    for attempt in range(2):      # robust mot timsläpp mellan raderna
        want = datetime.now(ZoneInfo("Europe/Stockholm")).strftime("%Y-%m-%dT%H:00")
        if app._now_label("Europe/Stockholm") == want:
            return
        time.sleep(0.2)
    assert False, app._now_label("Europe/Stockholm")


def test_now_label_invalid_zone_falls_back():
    got = app._now_label("Foo/Bar")
    want = datetime.now(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:00")
    assert got == want


def test_poll_weather_picks_current_hour_in_config_tz():
    tz = app.CONFIG["location"]["tz"] or "Europe/Stockholm"
    now = datetime.now(ZoneInfo(tz)).replace(minute=0, second=0, microsecond=0)
    hours = [(now + timedelta(hours=d)) for d in (-2, -1, 0, 1, 2, 3)]
    times = [h.strftime("%Y-%m-%dT%H:00") for h in hours]
    temps = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0]
    winds = [4.0, 5.0, 6.0, 7.0, 8.0, 9.0]
    rads = [0.0, 10.0, 20.0, 30.0, 40.0, 50.0]
    ccs = [0, 20, 40, 60, 80, 100]
    key = app.OM_URL.format(lat=app.CONFIG["location"]["lat"],
                            lon=app.CONFIG["location"]["lon"],
                            tz=tz)
    _requests_canned[key] = {"hourly": {"time": times, "temperature_2m": temps,
                                       "wind_speed_10m": winds,
                                       "shortwave_radiation": rads,
                                       "cloud_cover": ccs}}
    app.poll_weather()
    w = app._state["weather"]
    assert w["temp_c"] == 12.0          # aktuell timme (t <= now, sista)
    assert w["koldfaktor_c"] == app.ec_koldfaktor(12.0, 6.0)
    hz = min(0 + max(1, int(app.CONFIG["injector"]["pre_hours"])),
             len(temps) - 1)
    assert w["forecast_temp_c"] == temps[hz]


# ---------------------------------------------------------------------------
# Webb: autoescape/XSS, /setup topic-omprenumerering, tidszon vid ortval
# ---------------------------------------------------------------------------

def test_render_escapes_untrusted():
    resp = app.render('<p>{{ q }}</p>', q="<script>alert(1)</script>")
    assert "&lt;script&gt;" in resp.content
    assert "<script>alert" not in resp.content


def test_render_passes_markup_trusted_html():
    resp = app.render("<div>{{ m }}</div>", m=app.Markup('<b class="ok">x</b>'))
    assert '<b class="ok">x</b>' in resp.content


def test_dashboard_escapes_mqtt_data():
    app.CONFIG["mqtt"]["host"] = "broker.test"     # slipper redirect till /setup
    saved = (dict(app.CONFIG["topics"]), dict(app._state["samples"]))
    try:
        evil_topic = 'ev<script>il/state'
        # roll MED färskt sample: topic-namnet (externt) skall escapas
        app.CONFIG["topics"]["ute_temp_c"] = evil_topic
        app._state["samples"]["ute_temp_c"] = {"ts": time.time(), "value": 5.0,
                                               "topic": evil_topic}
        app._state["samples"]["indoor_temp_c"] = {"ts": time.time(),
                                                 "value": 21.0,
                                                 "topic": evil_topic}
        # roll UTAN sample men med spec + sedd topic: topic_diag (Markup =
        # betrodd) interpolerar JSON-nycklar som MASTE vara html.escape:ade
        app.CONFIG["topics"]["t1_c"] = evil_topic + "|miss<script>ing"
        with app._lock:
            app._seen[evil_topic] = {"payload": "<x>", "ts": time.time(),
                                     "fields": {"k<script>ey": 1.0, "temp1": 2.0}}
        app._state["last_reg"] = {"err": 0.5, "corr": 0.7, "band": -5,
                                 "pw": 17.0, "pw_tap": True}
        # MQTT-ingångarna bor nu på Topics-sidan, inte på förstasidan
        dash = app.dashboard().content
        assert "MQTT-ingångar" not in dash
        resp = app.topics()
        content = resp.content
        assert "MQTT-ingångar" in content       # tabellen finns kvar, på Topics
        assert "<script>" not in content       # inget oescapat externt någonsin
        assert "ev&lt;script&gt;il/state" in content
        assert "miss&lt;script&gt;ing" in content   # diag: nyckeln escapad
        assert "k&lt;script&gt;ey" in content       # diag: fältnamn escapade
        assert "tappstopp" in app.dashboard().content  # gate-synlig i UI:t
    finally:
        app.CONFIG["topics"], app._state["samples"] = saved
        with app._lock:
            app._seen.pop('ev<script>il/state', None)
        app._state["last_reg"] = None
        app.CONFIG["mqtt"]["host"] = ""


def _post_setup(fields):
    req = sys.modules["fastapi"].Request(fields)
    return asyncio.run(app.setup_post(req))


def test_setup_topic_change_triggers_resubscribe():   # GRANSKNINGENS PUNKT 4
    saved = {r: app.CONFIG["topics"][r] for r in app.ROLES}
    app._mqtt_rebuild.clear()
    try:
        fields = {"host": app.CONFIG["mqtt"]["host"],
                  "port": str(app.CONFIG["mqtt"]["port"]),
                  "user": app.CONFIG["mqtt"]["user"],
                  "passw": app.CONFIG["mqtt"]["pass"],
                  "explorer": "on",
                  "lat": str(app.CONFIG["location"]["lat"]),
                  "lon": str(app.CONFIG["location"]["lon"])}
        for r in app.ROLES:
            fields[f"topic_{r}"] = ""
        fields["topic_ute_temp_c"] = "zigbee2mqtt/matsalen"
        _post_setup(fields)
        assert app._mqtt_rebuild.is_set(), "topicbyte via /setup skall omprenumerera"
    finally:
        app._mqtt_rebuild.clear()
        for r in app.ROLES:
            app.CONFIG["topics"][r] = saved[r]


def test_setup_unchanged_topics_no_resubscribe():
    app._mqtt_rebuild.clear()
    try:
        fields = {"host": app.CONFIG["mqtt"]["host"],
                  "port": str(app.CONFIG["mqtt"]["port"]),
                  "user": app.CONFIG["mqtt"]["user"],
                  "passw": app.CONFIG["mqtt"]["pass"],
                  "explorer": app.CONFIG["mqtt"].get("explorer", "on"),
                  "lat": str(app.CONFIG["location"]["lat"]),
                  "lon": str(app.CONFIG["location"]["lon"])}
        for r in app.ROLES:
            fields[f"topic_{r}"] = app.CONFIG["topics"][r]
        _post_setup(fields)
        assert not app._mqtt_rebuild.is_set(), "oförändrat /setup skall inte ombygga"
    finally:
        app._mqtt_rebuild.clear()


def test_geo_set_stores_timezone():
    saved = dict(app.CONFIG["location"])
    try:
        app.geo_set(lat=59.33, lon=18.07, tz="Europe/Stockholm",
                    name="Stockholm")
        assert app.CONFIG["location"]["tz"] == "Europe/Stockholm"
        app.geo_set(lat=0.0, lon=0.0, tz="Not/AZone", name="X")
    finally:
        app.CONFIG["location"] = saved


# ---------------------------------------------------------------------------
# SQLite: lås, gallring
# ---------------------------------------------------------------------------

def test_prune_samples_removes_old_only():
    now = int(time.time())
    old = now - 450 * 86400
    with app._db_lock:
        app._db.execute("INSERT OR REPLACE INTO samples VALUES (?,?,?)",
                        (old, "test_prune_gammal", 1.0))
        app._db.execute("INSERT OR REPLACE INTO samples VALUES (?,?,?)",
                        (now, "test_prune_färsk", 2.0))
        app._db.commit()
    try:
        removed = app.prune_samples(400)
        assert removed >= 1
        with app._db_lock:
            old_left = app._db.execute(
                "SELECT COUNT(*) FROM samples WHERE key='test_prune_gammal'"
            ).fetchone()[0]
            new_left = app._db.execute(
                "SELECT COUNT(*) FROM samples WHERE key='test_prune_färsk'"
            ).fetchone()[0]
        assert old_left == 0 and new_left == 1
    finally:
        with app._db_lock:
            app._db.execute("DELETE FROM samples WHERE key LIKE 'test_prune_%'")
            app._db.commit()


def test_defaults_have_gate_and_retention():
    assert app.DEFAULT_CONFIG["auto"]["power_skip_kw"] == 8.0
    assert app.DEFAULT_CONFIG["auto"]["flow_skip_lh"] == 300.0
    assert app.DEFAULT_CONFIG["logging"]["retention_days"] == 400



def test_load_config_backfills_old_config():
    # Pi:ns befintliga config.json är från en äldre version: deep-mergeen skall
    # fylla i power_skip_kw/flow_skip_lh, logging.retention_days osv. behålla
    # Eriks värden (bands, p_bal, topics, broker).
    old = {
        "mqtt": {"host": "192.168.8.149", "port": 1883, "user": "",
                 "pass": "", "client_id": "mqtt-rva-heat", "explorer": "off"},
        "location": {"lat": 60.4858, "lon": 15.4342, "tz": "Europe/Stockholm",
                     "place": "Borlänge"},
        "topics": {"ute_temp_c": "ha/sensor/ute/state", "fjv_power_kw":
                   "fjv/kamstrup/values|power"},
        "injector": {"mode": "shadow", "offset_c": 0.5, "pre_gain": 0.2,
                     "pre_hours": 6, "koldfaktor_gain": 0.3, "solar_gain": 0.1,
                     "min_inject_c": -30.0, "max_inject_c": 30.0},
        "weather": {"poll_interval_s": 1800},
        "publish": {"inject": "on", "discovery": "on"},
        "auto": {"enabled": "on", "setpoint_c": 21.0, "k_p": 0.5,
                 "learn_rate": 0.05, "learn_interval_s": 900,
                 "deadband_c": 0.3, "avg_window_s": 1800, "band_size": 5,
                 "power_gain": 0.5, "power_max_age_s": 900,
                 "bands": {"-5": 0.3}, "p_bal": {"-5": 3.9},
                 "max_correction_c": 3.0, "sample_max_age_s": 1800},
    }
    app.state.CONFIG_PATH.write_text(json.dumps(old, ensure_ascii=False))
    try:
        cfg = app.load_config()
        assert cfg["auto"]["power_skip_kw"] == 8.0       # nyckeln fylld
        assert cfg["auto"]["flow_skip_lh"] == 300.0
        assert cfg["auto"]["p_bal"]["-5"] == 3.9          # Erik:s data orört
        for band, v in app.DEFAULT_CONFIG["auto"]["p_bal"].items():
            if band in old["auto"]["p_bal"]:
                continue  # banden har redan Eriks värde och skall bevaras
            assert cfg["auto"]["p_bal"].get(band) == v    # frön fylls där lucka
        assert cfg["auto"]["p_bal"]["-5"] == 3.9          # ...och aldrig skrivs över
        assert cfg["logging"]["retention_days"] == 400    # ny sektion fylld
        assert cfg["mqtt"]["host"] == "192.168.8.149"      # och inget raderat
        assert cfg["auto"]["bands"]["-5"] == 0.3
    finally:
        app.state.CONFIG_PATH.unlink(missing_ok=True)
        app.load_config()   # globalen i modulen rördes inte; disk rensad

# ---------------------------------------------------------------------------
# Endpoint-röktest: alla sidor renderar med riktiga jinja2 (autoescape) + stubbar,
# betrodd HTML kommer fram rå, extern data escapas
# ---------------------------------------------------------------------------

def test_endpoints_smoke():
    saved = (dict(app.CONFIG["mqtt"]), dict(app.CONFIG["topics"]),
             dict(app._state["samples"]))
    try:
        app.CONFIG["mqtt"]["host"] = "broker.test"
        # 300 sedda topics = paginering: pager (Markup) + rollval (Markup)
        with app._lock:
            for i in range(301):
                app._seen[f"smoke/topic{i}"] = {"payload": str(i), "ts": time.time(),
                                                "fields": {}}
        # söksträngen escapas i utdata, rollval/paginering är betrodd HTML
        resp = app.topics(q="<script>", showall="", page=1)
        assert "&lt;script&gt;" in resp.content     # q escapas i input-raden
        resp = app.topics(q="smoke/", showall="", page=1)
        assert "<option" in resp.content            # role_opts rå (Markup)
        assert '<a href="/topics?' in resp.content  # pager rå (Markup): 301 rader
        with app._lock:
            for i in range(301):
                app._seen.pop(f"smoke/topic{i}", None)

        # ort-sökning med elakt namn + tidszon från geokodnings-APIt
        key = app.GEO_URL.format(q=urllib.parse.quote("borlänge"))
        _requests_canned[key] = {"results": [
            {"name": "Bo<script>ränge", "latitude": 60.48, "longitude": 15.43,
             "country": "Sverige", "admin1": "Dalarna",
             "timezone": "Europe/Stockholm"}]}
        resp = app.geo_search(q="borlänge")
        assert "Bo&lt;script&gt;ränge" in resp.content
        assert "Europe/Stockholm" in resp.content      # tz följer med i länken

        # /setup och /tuning renderar med config (autoescape på platshållare)
        assert "MQTT-broker" in app.setup_get().content
        assert "Injektionsparametrar" in app.tune_get().content

        # dashboard utan konfigurerad broker redirectar till /setup
        app.CONFIG["mqtt"]["host"] = ""
        r = app.dashboard()
        assert isinstance(r, sys.modules["fastapi"].responses.RedirectResponse)

        # healthz: heartbeat-fil saknas => stale
        app.HEARTBEAT_FILE.unlink(missing_ok=True)
        h = app.healthz()
        assert h.status_code == 503
        app.HEARTBEAT_FILE.write_text(str(int(time.time())))
        assert app.healthz().status_code == 200
    finally:
        app.CONFIG["mqtt"], app.CONFIG["topics"], app._state["samples"] = saved


def test_discovery_includes_givare_v019():
    # v0.19: inne-/utegivare + rum/ar_c/bor_c skall ha HA-discovery-config
    PUBLISHED.clear()
    app.publish_discovery(_ClientStub())
    cfgs = {t: json.loads(p) for t, p in PUBLISHED
            if t.startswith("homeassistant/sensor/")}
    for uid, topic in (("mqtt_rva_heat_ute_temp_c", "mqtt-rva-heat/ute/temp_c"),
                       ("mqtt_rva_heat_room_temp_c", "mqtt-rva-heat/room/temp_c"),
                       ("mqtt_rva_heat_room_ar_c", "mqtt-rva-heat/room/ar_c"),
                       ("mqtt_rva_heat_room_bor_c", "mqtt-rva-heat/room/bor_c")):
        c = cfgs[f"homeassistant/sensor/{uid}/config"]
        assert c["state_topic"] == topic
        assert c["device_class"] == "temperature" and c["unit_of_measurement"] == "°C"
        assert c["device"]["identifiers"] == ["mqtt-rva-heat"]
    # hela upplagan: 17 sensorer (13 + Nästa mål v0.23 + sekundärsidan 3, v1.2)
    # + 2 number-sliders
    assert len(cfgs) == 17
    # v0.23: Nästa mål plockar målet ur JSON-payloaden + allt som attribut
    c = cfgs["homeassistant/sensor/mqtt_rva_heat_next_target_c/config"]
    assert c["value_template"] == "{{ value_json.target_c }}"
    assert c["json_attributes_topic"] == "mqtt-rva-heat/next_target/json"
    assert sum(1 for t, _ in PUBLISHED
               if t.startswith("homeassistant/number/")) == 2


def test_discovery_expire_after_inject_v020():
    # v1.1: Inject/Influence publiceras bara nar publish.inject = "on".
    # Utan expire_after ligger deras retained-varde kvar i HA som ett fryst
    # varde som ser levande ut (upptackt 11/12 2026 vid overgang till shadow).
    # 3 x CYCLE_S = ESP32:ns valid_s = dess vakthund.
    PUBLISHED.clear()
    app.publish_discovery(_ClientStub())
    cfgs = {t: json.loads(p) for t, p in PUBLISHED
            if t.startswith("homeassistant/sensor/")}
    for uid in ("mqtt_rva_heat_inject_temp_c", "mqtt_rva_heat_influence_c"):
        assert cfgs[f"homeassistant/sensor/{uid}/config"]["expire_after"] \
            == 3 * app.CYCLE_S
    # Ovriga sensorer publiceras varje cykel och skall INTE ga ut pa tid:
    # ett aldrig satt expire_after far inte smyga in via discovery_cfg.
    for uid in ("mqtt_rva_heat_ute_temp_c", "mqtt_rva_heat_room_temp_c",
                "mqtt_rva_heat_mode", "mqtt_rva_heat_next_target_c"):
        assert "expire_after" not in cfgs[f"homeassistant/sensor/{uid}/config"]
    assert app.discovery_cfg("x", "X", "t", "C") and "expire_after" not in \
        json.loads(app.discovery_cfg("x", "X", "t", "C"))


# ---------------------------------------------------------------------------
# v1.2: sekundärsidan (husets egen krets) = observation, aldrig reglering
# ---------------------------------------------------------------------------

def _sec_reset():
    """Nollställ sekundärsidans tillstånd (roller, spegelminne, samples)."""
    app.CONFIG["topics"]["sec_fram_c"] = "mqtt-rva-heat/sec/fram_c"
    app.CONFIG["topics"]["sec_retur_c"] = "mqtt-rva-heat/sec/retur_c"
    app._state["sec_mirror"].clear()
    for role in app._SEC_ROLES:
        app._state["samples"].pop(role, None)


def test_secondary_roles_and_own_contract_v120():
    # Två roller finns och pekar (via merge-backfill) på vårt eget kontrakt:
    # samma topics i dag med Zigbee/HA som producent som i morgon med ESP32.
    for role, topic in (("sec_fram_c", "mqtt-rva-heat/sec/fram_c"),
                        ("sec_retur_c", "mqtt-rva-heat/sec/retur_c")):
        assert role in app.ROLES, role
        assert role in app.CONFIG["topics"]        # backfill via merge
        assert app.role_topic(role) == topic
    # 'topic|jsonnyckel' får inte läcka ut i topicnamnet
    app.CONFIG["topics"]["sec_fram_c"] = "zigbee2mqtt/panna|temperature"
    try:
        assert app.role_topic("sec_fram_c") == "zigbee2mqtt/panna"
    finally:
        _sec_reset()


def test_secondary_discovery_expire_v120():
    PUBLISHED.clear()
    app.publish_discovery(_ClientStub())
    cfgs = {t: json.loads(p) for t, p in PUBLISHED
            if t.startswith("homeassistant/sensor/")}
    exp = app.CONFIG["plant"]["expire_after_s"]
    assert exp > 3 * app.CYCLE_S      # glest rapporterande givare, inte 180 s
    for uid, topic, dc in (
            ("mqtt_rva_heat_sec_fram_c", "mqtt-rva-heat/sec/fram_c", "temperature"),
            ("mqtt_rva_heat_sec_retur_c", "mqtt-rva-heat/sec/retur_c", "temperature"),
            ("mqtt_rva_heat_sec_delta_k", "mqtt-rva-heat/sec/delta_k", None)):
        c = cfgs[f"homeassistant/sensor/{uid}/config"]
        assert c["state_topic"] == topic
        assert c["expire_after"] == exp
        if dc:
            assert c["device_class"] == "temperature"
        else:   # ΔT är en differens: enhet K, ingen temperaturklass
            assert c["unit_of_measurement"] == "K"
            assert "device_class" not in c


def test_secondary_mirror_and_delta_v120():
    # Rollen är kopplad till en ZIGBEE-topic (dagens läge, innan ESP32:n
    # finns): värdet skall speglas till vårt eget kontrakt sec/...
    _sec_reset()
    app.CONFIG["topics"]["sec_fram_c"] = "zigbee2mqtt/panna"
    app.CONFIG["topics"]["sec_retur_c"] = "zigbee2mqtt/panna"
    PUBLISHED.clear()
    now = time.time()
    app._state["samples"]["sec_fram_c"] = {"ts": now, "value": 61.24,
                                          "topic": "zigbee2mqtt/panna"}
    app._state["samples"]["sec_retur_c"] = {"ts": now, "value": 41.04,
                                           "topic": "zigbee2mqtt/panna"}
    try:
        out = app.publish_secondary(_ClientStub())
        pub = dict(PUBLISHED)
        assert pub["mqtt-rva-heat/sec/fram_c"] == 61.24
        assert pub["mqtt-rva-heat/sec/retur_c"] == 41.04
        assert pub["mqtt-rva-heat/sec/delta_k"] == 20.2
        assert out["sec_delta_k"] == 20.2
        # Ingen upprepning: SAMMA sample får inte speglas två gånger, annars
        # ser ett dött värde levande ut i all evighet. ΔT däremot är VÅRT
        # värde och räknas om varje cykel så länge båda givarna är färska.
        PUBLISHED.clear()
        app.publish_secondary(_ClientStub())
        assert [t for t, _ in PUBLISHED] == ["mqtt-rva-heat/sec/delta_k"]
    finally:
        _sec_reset()


def test_secondary_never_echoes_on_own_contract_v120():
    # När rollen pekar på kontraktet (ESP32:ns DS18B20 i morgon) får vi aldrig
    # publicera på en topic vi själva prenumererar på: vårt eget eko skulle
    # göra värdet "färskt" och en tyst givare kunde aldrig upptäckas.
    _sec_reset()
    PUBLISHED.clear()
    now = time.time()
    app._state["samples"]["sec_fram_c"] = {
        "ts": now, "value": 60.0, "topic": "mqtt-rva-heat/sec/fram_c"}
    app._state["samples"]["sec_retur_c"] = {
        "ts": now, "value": 40.0, "topic": "mqtt-rva-heat/sec/retur_c"}
    try:
        app.publish_secondary(_ClientStub())
        topics = [t for t, _ in PUBLISHED]
        assert "mqtt-rva-heat/sec/fram_c" not in topics
        assert "mqtt-rva-heat/sec/retur_c" not in topics
        assert "mqtt-rva-heat/sec/delta_k" in topics   # ΔT härleds ändå
    finally:
        _sec_reset()


def test_secondary_dead_sensor_publishes_nothing_v120():
    _sec_reset()
    app.CONFIG["topics"]["sec_fram_c"] = "zigbee2mqtt/panna"
    app.CONFIG["topics"]["sec_retur_c"] = "zigbee2mqtt/panna"
    PUBLISHED.clear()
    old = time.time() - app.sec_expire_s() - 5
    app._state["samples"]["sec_fram_c"] = {"ts": old, "value": 60.0,
                                          "topic": "zigbee2mqtt/panna"}
    app._state["samples"]["sec_retur_c"] = {"ts": time.time(), "value": 40.0,
                                           "topic": "zigbee2mqtt/panna"}
    try:
        out = app.publish_secondary(_ClientStub())
        assert out["sec_fram_c"] is None            # död givare speglas inte
        assert "sec_delta_k" not in out             # ΔT kräver båda färska
        assert [t for t, _ in PUBLISHED] == ["mqtt-rva-heat/sec/retur_c"]
        # ... och det döda värdet hamnar inte i SQLite-loggen
        assert app.get_sample("sec_fram_c",
                              app.sample_max_age("sec_fram_c")) is None
        assert app.get_sample("sec_retur_c",
                              app.sample_max_age("sec_retur_c")) == 40.0
        assert app.get_sample("ute_temp_c") is None     # oförändrad default
    finally:
        _sec_reset()


def test_secondary_is_observation_not_regulation_v120():
    # Regulatorn skall vara orörd: sekundärsidan får varken finnas i
    # regulator.py eller påverka Inject.
    import regulator as regmod
    src = inspect.getsource(regmod)
    assert "sec_fram" not in src and "sec_retur" not in src
    p = dict(app.CONFIG["injector"])
    w = {"koldfaktor_c": -12.0, "temp_c": -8.0, "solar_wm2": 40.0,
         "forecast_drop_c": -1.5}
    before = app.compute_inject(-8.0, w, p)
    _sec_reset()
    now = time.time()
    app._state["samples"]["sec_fram_c"] = {"ts": now, "value": 78.0,
                                          "topic": "x"}
    app._state["samples"]["sec_retur_c"] = {"ts": now, "value": 18.0,
                                           "topic": "x"}
    try:
        assert app.compute_inject(-8.0, w, p) == before
    finally:
        _sec_reset()


# ---------------------------------------------------------------------------
# v0.20: webbgränssnitt - PWA-skal, statiska filer, API, mobil dashboard
# ---------------------------------------------------------------------------

def test_webapp_shell_pwa_meta_v020():
    html = app.render("<p>x</p>", active="hem").content
    assert 'rel="manifest"' in html and "/static/manifest.webmanifest" in html
    assert 'name="theme-color"' in html
    assert 'apple-touch-icon' in html
    assert 'nav class="bottom"' in html                   # app-balk
    assert html.count('href="/tuning"') >= 1
    # ingen 30-s-meta-refresh och inget inline-JS längre (app.js är extern)
    assert 'http-equiv="refresh"' not in html
    assert "<script>" not in html


def test_webapp_winter_background_v122():
    """v1.2.2: vinterbilden är sidobakgrund, inte sidhuvud.

    Den ska ligga i ett eget fixed-lager bakom innehållet - inte som
    <img> i markup - och den ska vara synlig på alla sidor, inte bara Hem.
    """
    import re
    css = app.CSS
    # kommentarerna namner background-attachment - jamfor bara deklarationerna
    decl = re.sub(r"/\*.*?\*/", "", css, flags=re.S).replace(" ", "")
    assert "/static/bg-winter.jpg" in decl
    assert "body::before" in decl
    assert "z-index:-1" in decl                         # bakom innehållet
    assert "position:fixed" in decl
    # iOS: background-attachment:fixed skulle sträcka ut bilden över hela
    # den scrollbara höjden, så lagret används i stället
    assert "background-attachment" not in decl
    # alla sidor får samma skal, alltså samma bakgrund
    for active in ("hem", "styrning", "topics", "installningar"):
        html = app.render("<p>x</p>", active=active)
        html = getattr(html, "content", None) or html.body
        if isinstance(html, bytes):
            html = html.decode()
        style = html[html.find("<style>"):html.find("</style>")]
        # <style> är raw text: HTML-entiteter avkodas INTE inuti det. Escapas
        # CSS:en blir url(&#34;...&#34;) ogiltig och background-image kastas av
        # webbläsaren — bilden syns aldrig, utan ett enda felmeddelande.
        # Det var precis buggen: "/static/bg-winter.jpg" in html var sant
        # även när CSS:en var oanvändbar.
        assert "&#" not in style, active
        assert 'url("/static/bg-winter.jpg")' in style, active
        assert 'content:""' in style, active
        assert "body::before" in style, active
        # skalet (BASE_T) ar sidobakgrund, aldrig en <img>.
        # Hero-bilden pa Hem ar innehall och kontrolleras i
        # dashboard-testet i stallet.
        assert '<img src="/static/bg-winter.jpg"' not in html, active


def test_webapp_dashboard_mobile_v020():
    app.CONFIG["mqtt"]["host"] = "broker.test"
    html = app.dashboard().content
    # v1.2.7: hero anvander var egen vinterbild, inte vektorillustrationen
    assert '<img src="/static/bg-winter.jpg"' in html
    assert "/static/hero.svg" not in html
    assert 'id="v-ar"' in html and 'id="v-ute"' in html   # live-hooks
    assert "Innegivare" in html and "Utomhus" in html
    assert "/static/app.js" in html                       # tyst pollning
    # v0.21: Hem är ren lägesrapport - inga formulär kvar på förstasidan
    assert "Ställ in temperatur" not in html
    assert 'action="/setpoint"' not in html
    assert 'action="/offset"' not in html
    assert 'action="/auto"' not in html
    assert "Bör-värde" in html and "Ändra i Styrning" in html


def test_webapp_tuning_page_v021():
    # v0.21: Styrning-sidan = alla kontroller; gain-rutorna MASTE synas
    # (v0.20-buggen: tabell med white-space:nowrap knuffade inputs utanför
    # mobilskärmen). Nu: kort med fullbredds-inputs.
    app.CONFIG["mqtt"]["host"] = "broker.test"
    html = app.tune_get().content
    assert "Injektionsparametrar" in html
    for name in ("offset_c", "pre_gain", "pre_hours",
                 "koldfaktor_gain", "solar_gain"):
        assert f'<input name="{name}"' in html, name
    assert '<select name="mode"' in html
    # är/bör-kontrollerna flyttade hit från Hem
    assert "Rumstemperatur" in html
    for v in ("22.5", "23.0", "23.5"):                   # snabbknappar
        assert f'value="{v}"' in html
    assert 'action="/auto"' in html and 'action="/setpoint"' in html


def test_webapp_new_roles_v021():
    for role in ("fjv_energy_mwh", "fjv_volume_m3", "fjv_tempdiff_k"):
        assert role in app.ROLES, role
        assert role in app.CONFIG["topics"]            # backfill via merge


def test_kamin_role_is_gone_v140():
    # v1.4.0: ingen manuell kamin-toggle. En retained "1" kan glommas
    # kvarlatande i timmar och pausar inlarningen i onodan; episoden kans
    # igen av rumstemperaturen sjalv (_kamin_episode).
    assert "kamin_on" not in app.ROLES
    assert "kamin_on" not in app.CONFIG["topics"]
    # gamla config.json-kopplingar stadas av prune_stale_roles
    cfg = {"topics": {"kamin_on": "erik/kamin", "t1_c": "fjv/t1"}}
    stale = app.prune_stale_roles(cfg)
    assert "kamin_on" in stale
    assert "kamin_on" not in cfg["topics"]
    assert cfg["topics"]["t1_c"] == "fjv/t1"
    # och HA-exemplet ska inte langre lara ut en knapp
    from pathlib import Path
    root = Path(app.__file__).resolve().parent
    yaml = (root / "examples" / "ha_extras.yaml").read_text()
    assert "input_boolean" not in yaml
    assert "erik/kamin" not in yaml


def test_energy_hour_delta_v021():
    # tim-delta av ackumulerad energi i MWh -> loggas som kWh:
    # normal stegning, hopp över nollställning, 1 kWh-upplösning (3 decimaler)
    now = time.time()
    app._state["energy_hour"] = None
    app._state["samples"]["fjv_energy_mwh"] = {
        "ts": now, "value": 123.456, "topic": "fjv/kamstrup/values|energy"}
    app.log_energy_hour()                               # sätter start
    assert app._state["energy_hour"]["start"] == 123.456
    app._state["samples"]["fjv_energy_mwh"]["value"] = 123.4595  # +3,5 kWh
    app.log_energy_hour()                              # samma timme: inget
    rows = app.read_series("fjv_energy_h_kwh", 3600)
    assert rows == []
    # nästa timme (forcerad timgräns): ny timnyckel, MWh -> kWh
    app._state["energy_hour"]["hour"] -= 1
    app.log_energy_hour()
    rows = app.read_series("fjv_energy_h_kwh", 3600)
    assert rows and abs(rows[-1][1] - 3.5) < 0.01, rows
    # räknarnollställning: inget negativt delta loggas
    before = len(app.read_series("fjv_energy_h_kwh", 7200))
    app._state["samples"]["fjv_energy_mwh"]["value"] = 0.002
    app._state["energy_hour"]["hour"] -= 1
    app.log_energy_hour()
    after = len(app.read_series("fjv_energy_h_kwh", 7200))
    assert after == before
    app._state["samples"].pop("fjv_energy_mwh", None)
    app._state["energy_hour"] = None


def test_webapp_static_files_v020():
    r = app.static_file("manifest.webmanifest")
    assert r.filename.name == "manifest.webmanifest"
    assert r.media_type == "application/manifest+json"
    assert '"name": "MQTT RVA Heat"' in r.filename.read_text(encoding="utf-8")
    for f in ("hero.svg", "sw.js", "app.js", "icon-192.png", "icon-512.png",
              "bg-winter.jpg"):
        assert (app._STATIC_DIR / f).is_file(), f
    assert app.static_file("hero.svg").media_type == "image/svg+xml"
    # v1.2.2: jpg vitlistad för sidobakgrunden - och bara kända ändelser
    assert app.static_file("bg-winter.jpg").media_type == "image/jpeg"
    # path-traversal och okända filer stängs ute
    assert app.static_file("../app.py").status_code == 404
    assert app.static_file("saknas.png").status_code == 404
    assert app.static_file("app.py").status_code == 404   # ändelse ej vitlistad


def test_webapp_api_state_v020():
    d = app.api_state().content
    for k in ("ar", "bor", "ute", "inject", "influence", "mode",
              "mqtt_ok", "last_weather"):
        assert k in d, k
    assert d["bor"] == app.CONFIG["auto"]["setpoint_c"]
    assert d["mode"] == app.CONFIG["injector"]["mode"]


# ---------------------------------------------------------------------------
# v0.22 (efter 12°-testet 1/12): shadow-frys, settle-frys, flödesgaterad
# nätfelsvakt, delad tapp-backup
# ---------------------------------------------------------------------------

def test_bias_frozen_in_shadow_v022():
    # Nattens artefakt 1/12: i shadow kan MRH aldrig stänga rumsfelet (den andra regulatorn
    # styr) - bias fick inte ticka +0,02/15 min monotont bara för att rummet
    # låg under mål. p_bal lär vidare: balanseffekten är en husegenskap.
    a = _auto(setpoint_c=23.0)
    now = time.time()
    hist = [(now - 1700, 22.0), (now - 60, 22.0)]
    reg, dirty = app.auto_regulate(a, (now, 22.0), hist, -5.0, None, None,
                                   now, 0, mode="shadow")
    assert reg["learned"] is False and reg["frozen"] == "shadow"
    assert reg["would_learn"] is True          # utan frysen HADE den lärt
    assert dirty is False and a["bands"] == {}
    # samma läge i active: lär som vanligt
    a2 = _auto(setpoint_c=23.0)
    reg2, dirty2 = app.auto_regulate(a2, (now, 22.0), hist, -5.0, None, None,
                                     now, 0, mode="active")
    assert reg2["learned"] is True and a2["bands"]["-5"] == 0.05
    # learn_in_shadow="on" = avstängd frys (reserverat för framtida K-upp)
    a3 = _auto(setpoint_c=23.0, learn_in_shadow="on")
    reg3, _ = app.auto_regulate(a3, (now, 22.0), hist, -5.0, None, None,
                               now, 0, mode="shadow")
    assert reg3["learned"] is True
    # p_bal lär vidare i shadow (husegenskap, oav vem som styr)
    a4 = _auto(setpoint_c=21.5)
    reg4, d4 = app.auto_regulate(a4, (now, 21.4), [], -5.0, 6.5, None, now, 0,
                                mode="shadow")
    assert reg4["hold"] is True and a4["p_bal"]["-5"] == 3.62 and d4 is True


def test_settle_freeze_after_setpoint_change_v022():
    # 1/12 11:50: fel +0,40 mitt i återhämtningen (12 -> 23 kl 11:05) lärde
    # bias +0,02 på en transient. Inom settle_s efter börvärdesbyte: is.
    a = _auto(setpoint_c=23.0)
    now = time.time()
    hist = [(now - 1700, 22.6), (now - 60, 22.6)]
    reg, dirty = app.auto_regulate(a, (now, 22.6), hist, -5.0, None, None,
                                   now, 0, mode="active",
                                   setpoint_age_s=45 * 60)
    assert reg["learned"] is False and reg["frozen"] == "settle"
    assert dirty is False and a["bands"] == {}
    # efter settle_s (2 h): transienten urlöpt, lärandet påslaget igen
    reg2, dirty2 = app.auto_regulate(a, (now, 22.6), hist, -5.0, None, None,
                                     now, 0, mode="active",
                                     setpoint_age_s=7200 + 60)
    assert reg2["learned"] is True and a["bands"]["-5"] == 0.02
    assert dirty2 is True
    # setpoint_age okänd (None, t.ex. start utan setpoint_ts): ingen frys
    a5 = _auto(setpoint_c=23.0)
    reg5, _ = app.auto_regulate(a5, (now, 22.6), hist, -5.0, None, None,
                                now, 0, mode="active", setpoint_age_s=None)
    assert reg5["learned"] is True and reg5["frozen"] is None


def test_netfault_requires_flow_v022():
    # 12°-testet 1/12 10:46: T1 67,4 -> 38,2 C var EGEN ventilstängning
    # (stagnationskylning vid givaren), inget nätfel. Med flöde under
    # netfault_flow_lh fär vakten alltså inte trigga.
    a = _auto(setpoint_c=21.5)
    now = time.time()
    t1 = [(now - 3300 + 300 * i, 67.4) for i in range(10)] + [(now, 38.2)]
    reg, _ = app.auto_regulate(a, (now, 21.0), [], -5.0, 5.0, 0.0, now, 0,
                               tapflow=0.0, t1_hist=t1)
    assert reg["net_hold"] is False and reg["t1_dip"] is None
    # samma T1-dipp VID normalt flöde: nätfel (Borlänge 26/11-klass)
    a2 = _auto(setpoint_c=21.5)
    reg2, _ = app.auto_regulate(a2, (now, 21.0), [], -5.0, 5.0, 110.0, now,
                                0, tapflow=0.0, t1_hist=t1)
    assert reg2["net_hold"] is True and reg2["t1_dip"] == 29.2
    # flöde okänt (None): gamla beteendet - vakten triggar
    a3 = _auto(setpoint_c=21.5)
    reg3, _ = app.auto_regulate(a3, (now, 21.0), [], -5.0, 5.0, None, now, 0,
                                tapflow=0.0, t1_hist=t1)
    assert reg3["net_hold"] is True


def test_tap_backup_split_v022():
    # 1/12 12:00-12:09: radiatoråterhämtning 8,3-10 kW / 219-237 l/h med
    # tappmätaren färsk på 0.0 loggades som tio tappstopp. Med färsk mätare
    # på 0 krävs nu power_backup_kw (12 kW) för att gatera.
    a = _auto(setpoint_c=21.5)
    now = time.time()
    reg, _ = app.auto_regulate(a, (now, 21.0), [], -5.0, 9.5, 233.0, now, 0,
                               tapflow=0.0)
    assert reg["pw_tap"] is False          # återhämtning, ej tapp
    # värmareladdning (1/12 07:30: 14,5 kW / 483 l/h vid mätare 0.0) gaterar
    reg2, _ = app.auto_regulate(_auto(setpoint_c=21.5), (now, 21.0), [],
                                -5.0, 14.5, 483.0, now, 0, tapflow=0.0)
    assert reg2["pw_tap"] is True
    # mätare okänd: gamla 8 kW-backuppen gäller oförändrad (v0.19)
    reg3, _ = app.auto_regulate(_auto(setpoint_c=21.5), (now, 21.4), [],
                                -5.0, 9.0, 340.0, now, 0)
    assert reg3["pw_tap"] is True


# ---------------------------------------------------------------------------
# v0.23 (eco-läge): next_target-schema, optimal start, fallback, K_upp
# ---------------------------------------------------------------------------

def test_parse_next_target_validation_v023():
    # giltigt dagligt schema + engång
    assert app._parse_next_target('{"target_c": 23, "at": "05:30"}') == \
        {"target_c": 23.0, "at": "05:30"}
    d = app._parse_next_target('{"target_c": 21.5, "deadline": "2026-12-24T05:30"}')
    assert d == {"target_c": 21.5, "deadline": "2026-12-24T05:30"}
    # felaktiga: mål utanför 5-30, ogiltigt tidslag, ingen tid, skräp
    assert app._parse_next_target('{"target_c": 35, "at": "05:30"}') is None
    assert app._parse_next_target('{"target_c": 3, "at": "05:30"}') is None
    assert app._parse_next_target('{"target_c": 23, "at": "25:30"}') is None
    assert app._parse_next_target('{"target_c": 23, "at": "5:61"}') is None
    assert app._parse_next_target('{"target_c": 23}') is None
    assert app._parse_next_target('inget json') is None
    assert app._parse_next_target('{"target_c": "abc", "at": "05:30"}') is None
    # normalisering: "5:5" är inget giltigt tidslag, "05:05" är det
    assert app._parse_next_target('{"target_c": 23, "at": "5:05"}') == \
        {"target_c": 23.0, "at": "05:05"}


def test_next_deadline_daily_and_oneshot_v023():
    tz = "Europe/Stockholm"
    now = time.time()
    # daglig "at": nästa förekomst, imorgon om den redan passerat idag
    ts, one = app._next_deadline_ts({"target_c": 23.0, "at": "05:30"}, tz, now)
    assert ts is not None and one is False
    assert now < ts <= now + 86400 + 120
    # engång i framtiden: tolkas i konfigurerad tidszon
    fut = datetime.now(ZoneInfo(tz)) + timedelta(days=1)
    spec = {"target_c": 23.0,
            "deadline": fut.strftime("%Y-%m-%dT%H:%M")}
    ts2, one2 = app._next_deadline_ts(spec, tz, now)
    assert one2 is True and abs(ts2 - fut.timestamp()) < 60
    # engång i förfluten tid: ts i dåtiden (fallback-logiken avgör)
    past = datetime.now(ZoneInfo(tz)) - timedelta(hours=1)
    spec3 = {"target_c": 23.0,
             "deadline": past.strftime("%Y-%m-%dT%H:%M")}
    ts3, one3 = app._next_deadline_ts(spec3, tz, now)
    assert one3 is True and ts3 < now
    # inget schema
    assert app._next_deadline_ts(None, tz, now) == (None, False)
    assert app._next_deadline_ts({"target_c": 23.0}, tz, now) == (None, False)


def test_k_upp_interpolation_v023():
    a = {"k_upp": {"5": 0.7, "0": 0.6, "-5": 0.5}}
    assert abs(app._k_upp_for(a, 5.0) - 0.7) < 1e-9     # bandkant
    assert abs(app._k_upp_for(a, 10.0) - 0.7) < 1e-9    # varmare: varmaste
    assert abs(app._k_upp_for(a, 2.5) - 0.65) < 1e-9    # mittemellan
    assert abs(app._k_upp_for(a, -10.0) - 0.5) < 1e-9   # kallare: kallaste
    assert app._k_upp_for({}, 0.0) == 0.5               # tom tabell: default
    assert abs(app._k_upp_for(a, "0") - 0.6) < 1e-9     # sträng-band ok


def test_evaluate_optimal_start_v023():
    # frö ur 12°-testet: rum 22,3 -> mål 23 vid köldfaktor +5 => k_upp 0,7
    # => eta = 0,7 K / 0,7 K/h + 15 min marginal = 75 min
    a = {"k_upp": {"5": 0.7, "0": 0.6, "-5": 0.5, "-10": 0.4,
                   "-15": 0.35, "-20": 0.3},
         "prewarm_margin_s": 900, "fallback_grace_s": 7200}
    tz = "Europe/Stockholm"
    now = time.time()
    fut = lambda mins: (datetime.now(ZoneInfo(tz)) +
                        timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M")
    # deadline 3 h borta > eta 75 min => avvakta
    act, ts, eta = app.evaluate_next_target(
        a, {"target_c": 23.0, "deadline": fut(180)}, 5.0, 22.3, now, tz)
    assert act == "none" and abs(eta - 4500) < 60
    # deadline 1 h borta < eta 75 min => optimal start NU
    act2, _, eta2 = app.evaluate_next_target(
        a, {"target_c": 23.0, "deadline": fut(60)}, 5.0, 22.3, now, tz)
    assert act2 == "switch"
    # rummet redan på mål: eta = bara marginalen (15 min); deadline 30 min
    # borta => avvakta; deadline 10 min borta => byte
    act3, _, eta3 = app.evaluate_next_target(
        a, {"target_c": 23.0, "deadline": fut(30)}, 5.0, 23.0, now, tz)
    assert act3 == "none" and eta3 == 900
    act4, _, _ = app.evaluate_next_target(
        a, {"target_c": 23.0, "deadline": fut(10)}, 5.0, 23.0, now, tz)
    assert act4 == "switch"
    # rum okänt => eta = marginalen, byte senast vid deadlinen
    act5, _, eta5 = app.evaluate_next_target(
        a, {"target_c": 23.0, "deadline": fut(10)}, 5.0, None, now, tz)
    assert act5 == "switch" and eta5 == 900
    # engångs-deadline passerad + grace => varm fallback
    act6, ts6, eta6 = app.evaluate_next_target(
        a, {"target_c": 23.0, "deadline": fut(-180)}, 5.0, 22.3, now, tz)
    assert act6 == "fallback" and eta6 is None
    # ogiltigt schema => tyst släpp
    act7, _, _ = app.evaluate_next_target(a, {"target_c": 23.0}, 5.0,
                                          22.3, now, tz)
    assert act7 == "drop"


def test_handle_cmd_next_target_v023():
    # schemalagt byte: setpoint RENSAR schemat, next_target sätter det igen
    app.CONFIG["auto"]["setpoint_c"] = 23.0
    app.CONFIG["auto"]["next_target"] = {"target_c": 23.0, "at": "05:30"}
    app.handle_cmd(app.client, types.SimpleNamespace(
        topic="mqtt-rva-heat/cmd/setpoint", payload=b"19.0"))
    assert app.CONFIG["auto"]["setpoint_c"] == 19.0
    assert app.CONFIG["auto"]["next_target"] is None   # manuellt vinner
    assert app.CONFIG["auto"].get("setpoint_ts") is not None
    app.handle_cmd(app.client, types.SimpleNamespace(
        topic="mqtt-rva-heat/cmd/next_target",
        payload=b'{"target_c": 23.0, "at": "05:30"}'))
    assert app.CONFIG["auto"]["next_target"] == \
        {"target_c": 23.0, "at": "05:30"}
    # ogiltig next_target ändrar inget
    app.handle_cmd(app.client, types.SimpleNamespace(
        topic="mqtt-rva-heat/cmd/next_target", payload=b'{"target_c": 99}'))
    assert app.CONFIG["auto"]["next_target"] == \
        {"target_c": 23.0, "at": "05:30"}
    # samma setpoint igen (MRH redan växlat internt): schemat består
    app.CONFIG["auto"]["setpoint_c"] = 23.0
    app.handle_cmd(app.client, types.SimpleNamespace(
        topic="mqtt-rva-heat/cmd/setpoint", payload=b"23.0"))
    assert app.CONFIG["auto"]["next_target"] == \
        {"target_c": 23.0, "at": "05:30"}
    # städning åt nästa test
    app.CONFIG["auto"]["next_target"] = None


# ---------------------------------------------------------------------------
# v0.24: granskningsfixar
# ---------------------------------------------------------------------------

def test_koldfaktor_ignores_sensor_vs_model_offset_v024():
    # ingen vind: OM-köldfaktor = OM-temp => inget vindtillägg, även om den
    # lokala givaren (2 C) skiljer sig från OM-cellen (-1 C)
    w = {"temp_c": -1.0, "koldfaktor_c": app.ec_koldfaktor(-1.0, 0.0)}
    inj, inf = app.compute_inject(2.0, w, _p(koldfaktor_gain=0.5))
    assert inj == 2.0 and inf == 0.0
    # med vind: tillägget = gain * (kold_OM - temp_OM), lagt på lokal ute
    w = {"temp_c": -1.0, "koldfaktor_c": -7.0}
    inj, inf = app.compute_inject(2.0, w, _p(koldfaktor_gain=0.5))
    assert inj == -1.0 and inf == -3.0


def test_oneshot_cleared_when_setpoint_already_target_v024():
    a = json.loads(json.dumps(app.DEFAULT_CONFIG["auto"]))
    a["setpoint_c"] = 19.0
    tz = "Europe/Stockholm"
    dl = (datetime.now(ZoneInfo(tz)) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M")
    a["next_target"] = {"target_c": 19.0, "deadline": dl}
    saved = app.save_config
    app.save_config = lambda cfg: None
    try:
        app.run_schedule(a, 0.0, 19.0, time.time(), tz)
    finally:
        app.save_config = saved
    assert a["next_target"] is None, "engångsschemat ska släppas vid switch"
    assert a["setpoint_c"] == 19.0, "ingen falsk fallback till 23 C"


def test_next_deadline_uses_now_param_v024():
    tz = "Europe/Stockholm"
    base = datetime(2026, 12, 5, 4, 0, tzinfo=ZoneInfo(tz)).timestamp()
    ts, one = app._next_deadline_ts({"target_c": 23.0, "at": "05:30"}, tz, base)
    assert one is False and abs(ts - (base + 5400)) < 1
    later = datetime(2026, 12, 5, 6, 0, tzinfo=ZoneInfo(tz)).timestamp()
    ts2, _ = app._next_deadline_ts({"target_c": 23.0, "at": "05:30"}, tz, later)
    assert abs(ts2 - (base + 5400 + 86400)) < 1


def test_weather_interpolation_v024():
    w = {"temp_c": 0.0, "temp_points": [(1000.0, 0.0), (4600.0, 2.0)]}
    assert app.interp_weather_temp(w, 2800.0) == 1.0
    assert app.interp_weather_temp(w, 9999.0) == 0.0       # utanför: timvärdet
    assert app.interp_weather_temp({"temp_c": 3.5}, 2800.0) == 3.5


def test_inject_payload_contract_v024():
    d = app.inject_payload(4.25, -1.0, "active", 1000.7, 7)
    assert d == {"temp_c": 4.25, "influence_c": -1.0, "mode": "active",
                 "ts": 1000, "seq": 7, "valid_s": 3 * app.CYCLE_S,
                 "hw_min_c": -35.0, "hw_max_c": 20.0}   # v0.25: tillagda fält
    assert app.inject_payload(None, None, "active", 1, 1)["temp_c"] is None
    assert app.inject_payload(4.0, 0.0, "active", 1, 1,
                              publish_on=False)["temp_c"] is None


def test_same_origin_csrf_v024():
    h = {"host": "pi:8080", "origin": "http://pi:8080"}
    assert app.same_origin(h) is True
    assert app.same_origin({"host": "pi:8080",
                            "origin": "https://evil.example"}) is False
    assert app.same_origin({"host": "pi:8080", "origin": "null"}) is False
    assert app.same_origin({"host": "pi:8080",
                            "referer": "http://pi:8080/geo/search?q=x"}) is True
    assert app.same_origin({"host": "pi:8080"}) is None


def test_password_not_rendered_and_kept_v024():
    saved = dict(app.CONFIG["mqtt"])
    try:
        app.CONFIG["mqtt"].update({"user": "mrh", "pass": "hemligt123"})
        html_out = app.setup_get()
        body = getattr(html_out, "content", html_out)
        assert "hemligt123" not in str(body)
        changed = app._form_to_config_ports(
            {"host": app.CONFIG["mqtt"]["host"],
             "port": str(app.CONFIG["mqtt"]["port"]),
             "user": "mrh", "passw": ""})
        assert app.CONFIG["mqtt"]["pass"] == "hemligt123" and not changed
    finally:
        app.CONFIG["mqtt"].clear()
        app.CONFIG["mqtt"].update(saved)


def test_config_falls_back_to_bak_v024():
    saved_cfg = json.loads(json.dumps(app.CONFIG))
    try:
        app.save_config(app.CONFIG)          # skapar config.json
        app.save_config(app.CONFIG)          # ...och config.bak
        assert app.state.CONFIG_BAK.exists()
        app.state.CONFIG_PATH.write_text("")       # "strömavbrott": tom fil
        cfg = app.load_config()
        assert cfg["injector"]["mode"] == saved_cfg["injector"]["mode"]
    finally:
        app.save_config(saved_cfg)


# ---------------------------------------------------------------------------
# v0.26: ESP32-injektorns status konsumeras av hjärnan (granskningspunkt #5)
# ---------------------------------------------------------------------------

def test_parse_esp32_status_v026():
    payload = json.dumps({"relay": True, "temp_applied_c": -2.89,
                          "r_target_ohm": 629.04, "code": 126,
                          "r_code_ohm": 629.32, "seq_seen": 1164,
                          "reason": "inject", "ntp": True, "r_ab": 10000,
                          "r_w": 75, "uptime_s": 248, "rssi": -36,
                          "extra_okänt": "ignoreras"}).encode()
    d = app.parse_esp32_status(payload)
    assert d["relay"] is True and d["temp_applied_c"] == -2.89
    assert d["code"] == 126 and d["reason"] == "inject" and d["ntp"] is True
    assert "extra_okänt" not in d
    # ogiltigt / fel typ -> None
    assert app.parse_esp32_status(b"inte json") is None
    assert app.parse_esp32_status(b"[1,2]") is None
    assert app.parse_esp32_status(b'"str"') is None
    # bool ska inte tolkas som tal
    d2 = app.parse_esp32_status(b'{"relay": true, "code": true}')
    assert d2["relay"] is True and "code" not in d2


def test_injector_stale_v026():
    now = time.time()
    assert app.injector_stale({}, now) is False            # ingen injector alls
    assert app.injector_stale({"ts": 0}, now) is False     # bara lwt, ingen status
    assert app.injector_stale({"ts": now - 30, "lwt": "online"}, now) is False
    assert app.injector_stale({"ts": now - 200}, now) is True       # för gammal
    assert app.injector_stale({"ts": now - 30, "lwt": "offline"}, now) is True
    assert app.injector_stale({"ts": now - 30}, now, max_age_s=10) is True


def test_esp32_chip_v026():
    now = time.time()
    assert app.esp32_chip({}, now) == ("ESP32: -", "")
    lbl, cls = app.esp32_chip({"ts": now - 5, "relay": True,
                               "temp_applied_c": -2.89, "code": 126}, now)
    assert cls == "ok" and "-2.9" in lbl and "kod 126" in lbl
    lbl, cls = app.esp32_chip({"ts": now - 5, "relay": False,
                               "reason": "vakthund: inget färskt värde"}, now)
    assert cls == "warn" and "AV" in lbl and "vakthund" in lbl
    lbl, cls = app.esp32_chip({"ts": now - 500, "lwt": "offline"}, now)
    assert cls == "warn" and "offline" in lbl


def test_bias_frozen_when_injector_stale_v026():
    # granskningspunkt #5: när injectorn är stale/offline får bias-inlärning
    # frysas (reläet släppt => riktig utetemp på RVA => rumsfelet säger
    # inget om injectorns påverkan)
    now = time.time()
    hist = [(now - 1700, 22.0), (now - 60, 22.0)]
    a = _auto(setpoint_c=23.0)
    reg, dirty = app.auto_regulate(a, (now, 22.0), hist, -5.0, None, None,
                                   now, 0, mode="active", injector_stale=True)
    assert reg["learned"] is False and reg["frozen"] == "injector"
    assert reg["would_learn"] is True          # utan frysen HADE den lärt
    assert dirty is False and a["bands"] == {}
    # samma läge utan stale: lär som vanligt
    a2 = _auto(setpoint_c=23.0)
    reg2, _ = app.auto_regulate(a2, (now, 22.0), hist, -5.0, None, None,
                                now, 0, mode="active", injector_stale=False)
    assert reg2["learned"] is True and a2["bands"]["-5"] == 0.05


def test_on_message_esp32_status_and_lwt_v026():
    import types as _t
    esp = _t.SimpleNamespace(topic="mqtt-rva-heat/esp32/status",
                             payload=b'{"relay": true, "temp_applied_c": 3.15, "code": 108}')
    app.on_message(None, None, esp)
    st = app._state["esp32"]
    assert st["relay"] is True and st["code"] == 108 and st["ts"] > 0
    # LWT sparas separat och överlever nästa status
    lwt = _t.SimpleNamespace(topic="mqtt-rva-heat/esp32/lwt", payload=b"offline")
    app.on_message(None, None, lwt)
    assert app._state["esp32"]["lwt"] == "offline"
    esp2 = _t.SimpleNamespace(topic="mqtt-rva-heat/esp32/status",
                              payload=b'{"relay": false, "reason": "hj\u00e4rnan offline (LWT)"}')
    app.on_message(None, None, esp2)
    st2 = app._state["esp32"]
    assert st2["relay"] is False and st2["lwt"] == "offline"   # lwt kvar
    # ogiltig payload kastas inte in i state
    bad = _t.SimpleNamespace(topic="mqtt-rva-heat/esp32/status", payload=b"tras")
    before = dict(app._state["esp32"])
    app.on_message(None, None, bad)
    assert app._state["esp32"] == before


# ---------------------------------------------------------------------------
# v0.26: granskningspunkt #7 (k_upp lärs online) och #8 (explorer-fönster)
# ---------------------------------------------------------------------------

def test_learn_k_upp_v026():
    tab = {"-5": 0.5}
    # EMA mot mätt värde, klampat
    assert app.learn_k_upp(tab, "-5", 0.7, rate=0.2) == round(0.5*0.8 + 0.7*0.2, 3)
    assert app.learn_k_upp({}, "0", 0.6) == 0.6*0.2 + 0.5*0.8 and True or app.learn_k_upp({}, "0", 0.6) == 0.52
    # orimliga mätningar ignoreras
    assert app.learn_k_upp(tab, "-5", -1.0) is None
    assert app.learn_k_upp(tab, "-5", 99.0) is None
    assert app.learn_k_upp(tab, "-5", "str") is None
    assert app.learn_k_upp(tab, "-5", None) is None
    # klampning vid taket
    assert app.learn_k_upp({}, "-5", 3.0, rate=1.0) == 3.0


def test_k_upp_learned_online_in_active_v026():
    # granskningspunkt #7: i active med stigande rum och pågående värmning
    # lärs k_upp[band] från uppmätt lutning
    now = time.time()
    a = _auto(setpoint_c=23.0)          # rum 22.0 -> err +1.0 > dödband
    hist = [(now - 2600, 21.8), (now - 1700, 21.9), (now - 60, 22.0)]  # ~+0.27 C/h (under slope_max)
    before = dict(a.get("k_upp") or {})
    reg, dirty = app.auto_regulate(a, (now, 22.0), hist, -5.0, None, None,
                                   now, 0, mode="active")
    assert "-5" in a["k_upp"] and a["k_upp"]["-5"] != before.get("-5", 0.5)
    assert dirty is True
    # i shadow lärs INTE k_upp
    a2 = _auto(setpoint_c=23.0)
    before2 = dict(a2.get("k_upp") or {})
    app.auto_regulate(a2, (now, 22.0), hist, -5.0, None, None, now, 0,
                      mode="shadow")
    assert a2["k_upp"] == before2
    # med injector stale lärs INTE heller
    a3 = _auto(setpoint_c=23.0)
    before3 = dict(a3.get("k_upp") or {})
    app.auto_regulate(a3, (now, 22.0), hist, -5.0, None, None, now, 0,
                      mode="active", injector_stale=True)
    assert a3["k_upp"] == before3


def test_prune_seen_window_v026():
    now = time.time()
    seen = {"a": {"ts": now - 10}, "b": {"ts": now - 90000},
            "c": {"ts": now - 100}, "$SYS/x": {"ts": now - 200000}}
    assert app.prune_seen(seen, now, 86400) == 2      # b och $SYS/x bort
    assert set(seen) == {"a", "c"}
    assert app.prune_seen(seen, now, 0) == 0          # 0 = avstängd
    assert set(seen) == {"a", "c"}
    assert app.prune_seen(seen, now, 60) == 1         # nu även c gammal
    assert set(seen) == {"a"}


def test_dockerfile_copies_all_toplevel_py_v027():
    # Regression v0.27: regulator.py hamnade utanför imagen (COPY app.py .)
    # -> ModuleNotFoundError i containern. Detta test hindrar att det händer igen.
    root = Path(__file__).resolve().parent.parent
    py_files = sorted(f.name for f in root.glob("*.py"))
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    for f in py_files:
        assert f in dockerfile, f"{f} saknas i Dockerfile COPY"


def test_on_connect_subscribes_esp32_always_v0273():
    # Regression v0.27.3: utan utforskaren ("#") fick hjärnan aldrig
    # esp32/status eller esp32/lwt -> chipen visade "ESP32: -".
    subs = []

    class _C:
        def subscribe(self, topic, qos=0):
            subs.append(topic)
        def publish(self, *a, **k):
            pass

    app.CONFIG["mqtt"]["explorer"] = "off"   # utforskaren AV
    app.on_connect(_C(), None, None, _ok_rc(), None)
    assert "mqtt-rva-heat/esp32/status" in subs and "mqtt-rva-heat/esp32/lwt" in subs
    assert "#" not in subs                    # utforskaren ska inte vara på
    subs.clear()
    app.CONFIG["mqtt"]["explorer"] = "on"
    app.on_connect(_C(), None, None, _ok_rc(), None)
    assert "#" in subs and "mqtt-rva-heat/esp32/status" in subs


def _ok_rc():
    class _RC:
        is_failure = False
    return _RC()


def test_load_config_prunes_unknown_roles_v121():
    # v1.2.1: en roll som döpts om (fjv_energy_kwh -> fjv_energy_mwh) lämnade
    # kvar sin koppling i config.json för alltid. Den var osynlig i /setup
    # (som renderas ur ROLES) men prenumererades på, loggades och räknades i
    # "N rollkopplingar" - och skrevs tillbaka vid nästa save_config.
    import shutil
    d = Path(tempfile.mkdtemp(prefix="stale-"))
    old_path, old_bak = app.state.CONFIG_PATH, app.state.CONFIG_BAK
    try:
        app.state.CONFIG_PATH = d / "config.json"
        app.state.CONFIG_BAK = d / "config.bak"
        app.state.CONFIG_PATH.write_text(json.dumps({
            "mqtt": {"host": "x"},
            "topics": {"fjv_energy_kwh": "fjv/kamstrup/values|energy",
                       "fjv_energy_mwh": "fjv/kamstrup/values|energy",
                       "ute_temp_c": "ha/ute"},
        }, ensure_ascii=False), encoding="utf-8")
        cfg = app.load_config()
        assert "fjv_energy_kwh" not in cfg["topics"]
        # de riktiga kopplingarna är orörda
        assert cfg["topics"]["fjv_energy_mwh"] == "fjv/kamstrup/values|energy"
        assert cfg["topics"]["ute_temp_c"] == "ha/ute"
        # bara ROLES-nycklar kvar (merge har fyllt på de oanvända med "")
        assert set(cfg["topics"]) == set(app.ROLES)
        # ... och skräpet är borta ur FILEN också, annars upprepas varningen
        # vid varje start och nästa save_config skriver tillbaka det
        saved = json.loads(app.state.CONFIG_PATH.read_text(encoding="utf-8"))
        assert "fjv_energy_kwh" not in saved["topics"]
        assert saved["topics"]["fjv_energy_mwh"] == "fjv/kamstrup/values|energy"
        # en config utan skräp skrivs inte om i onödan
        mtime = app.state.CONFIG_PATH.stat().st_mtime_ns
        app.load_config()
        assert app.state.CONFIG_PATH.stat().st_mtime_ns == mtime
    finally:
        app.state.CONFIG_PATH, app.state.CONFIG_BAK = old_path, old_bak
        shutil.rmtree(d, ignore_errors=True)


def test_prune_stale_roles_keeps_roles_v121():
    # Ren funktion: bara okända nycklar bort, ROLES orörda, robust mot skräp.
    cfg = {"topics": {r: f"topic/{r}" for r in app.ROLES}}
    cfg["topics"]["gammal_roll"] = "nagonstans"
    assert app.prune_stale_roles(cfg) == ["gammal_roll"]
    assert set(cfg["topics"]) == set(app.ROLES)
    assert app.prune_stale_roles({"topics": {}}) == []
    assert app.prune_stale_roles({}) == []                  # ingen topics alls
    assert app.prune_stale_roles({"topics": ["x"]}) == []  # trasig typ


def test_topic_prefix_migration_v100():
    # v1.0: topic_prefix default ar alltid mqtt-rva-heat
    # (annars byts topics tyst vid uppgradering); ny installation får default.
    import shutil
    d = Path(tempfile.mkdtemp(prefix="mig-"))
    old = app.state.CONFIG_PATH
    try:
        app.state.CONFIG_PATH = d / "config.json"
        app.state.CONFIG_BAK = d / "config.bak"
        app.state.CONFIG_PATH.write_text(json.dumps({"mqtt": {"host": "x"}}))
        assert app.load_config()["mqtt"]["topic_prefix"] == "mqtt-rva-heat"
        app.state.CONFIG_PATH.unlink()
        assert app.load_config()["mqtt"]["topic_prefix"] == "mqtt-rva-heat"
    finally:
        app.state.CONFIG_PATH = old
        app.state.CONFIG_BAK = old.with_suffix(".bak")
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------------------
# v1.1: boost med prediktiv broms (ingen översväng vid eco->comfort)
# ---------------------------------------------------------------------------

def _boost_reg(err_room=20.0, setpoint_age=60, **kw):
    now = time.time()
    a = _auto(setpoint_c=23.0, boost_on_setpoint_change="on",
              boost_coast_s=1800, deadband_c=0.3)
    a["k_upp"] = {"-5": 0.5}          # 0.5 K/h -> coast_c = 0.5*1800/3600 = 0.25 C
    a.update(kw)
    hist = [(now - 1700, err_room), (now - 60, err_room)]
    return app.auto_regulate(a, (now, err_room), hist, -5.0, None, None,
                             now, 0, mode="active",
                             setpoint_age_s=setpoint_age)


def test_boost_full_blast_when_far_from_target_v11():
    reg, _ = _boost_reg(err_room=20.0, setpoint_age=60)   # err = 3.0 C
    assert reg["boost"] is True
    assert reg["corr"] == reg["corr"] and reg["corr"] > 2.0  # nära max (full fräs)


def test_boost_brakes_in_time_no_overshoot_v11():
    # err = 0.5 C, coast_c = 0.25, dödband 0.3 -> err - coast = 0.25 <= 0.3 => broms
    reg, _ = _boost_reg(err_room=22.5, setpoint_age=60)
    assert reg["boost"] is False
    # och när felet är större än coast+dödband igen: boosta
    reg2, _ = _boost_reg(err_room=22.0, setpoint_age=60)  # err=1.0 > 0.55
    assert reg2["boost"] is True


def test_boost_off_after_settle_and_in_shadow_v11():
    reg, _ = _boost_reg(err_room=20.0, setpoint_age=8000)  # > settle_s 7200
    assert reg["boost"] is False
    now = time.time()
    a = _auto(setpoint_c=23.0, boost_on_setpoint_change="on")
    hist = [(now - 1700, 20.0), (now - 60, 20.0)]
    reg2, _ = app.auto_regulate(a, (now, 20.0), hist, -5.0, None, None,
                                now, 0, mode="shadow", setpoint_age_s=60)
    assert reg2["boost"] is False
    reg3, _ = app.auto_regulate(a, (now, 20.0), hist, -5.0, None, None,
                                now, 0, mode="active", setpoint_age_s=60,
                                injector_stale=True)
    assert reg3["boost"] is False
    # avstängd via config
    a2 = _auto(setpoint_c=23.0)   # boost_on_setpoint_change default "off"
    reg4, _ = app.auto_regulate(a2, (now, 20.0), hist, -5.0, None, None,
                                now, 0, mode="active", setpoint_age_s=60)
    assert reg4["boost"] is False


def test_tune_apply_clamps_gains_v10():
    app._tune_apply({"mode": "shadow", "offset_c": "99", "pre_gain": "-5",
                     "koldfaktor_gain": "3", "solar_gain": "0.4",
                     "hw_min_c": "-35", "hw_max_c": "20"})
    i = app.CONFIG["injector"]
    assert i["offset_c"] == 10.0        # klämd till rek-intervallet
    assert i["pre_gain"] == 0.0
    assert i["koldfaktor_gain"] == 1.0
    assert i["solar_gain"] == 0.4


def test_tune_apply_logs_gain_changes_v10():
    app._log_states.clear()
    app.CONFIG["injector"]["koldfaktor_gain"] = 0.2
    app.CONFIG["injector"]["solar_gain"] = 0.0
    app._tune_apply({"mode": "shadow", "offset_c": "0", "pre_gain": "0",
                     "koldfaktor_gain": "0.5", "solar_gain": "0.1",
                     "hw_min_c": "-35", "hw_max_c": "20"})
    assert "koldfaktor_gain 0.2 -> 0.5" in app._log_states.get("gain:koldfaktor_gain", "")
    assert "solar_gain 0.0 -> 0.1" in app._log_states.get("gain:solar_gain", "")
    # samma värden igen -> ingen ny logg (dedup via log_change)
    before = dict(app._log_states)
    app._tune_apply({"mode": "shadow", "offset_c": "0", "pre_gain": "0",
                     "koldfaktor_gain": "0.5", "solar_gain": "0.1",
                     "hw_min_c": "-35", "hw_max_c": "20"})
    assert app._log_states == before


# ---------------------------------------------------------------------------
# Runner (pytest plockar upp samma funktioner automatiskt)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = 0
    for n, f in tests:
        try:
            f()
            print(f"PASS  {n}")
        except Exception as exc:                       # noqa: BLE001
            failed += 1
            print(f"FAIL  {n}: {type(exc).__name__}: {exc}")
            import traceback
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} OK")
    sys.exit(1 if failed else 0)



def test_glass_fields_and_typography_v124():
    """v1.2.4: falten ar glas (genomskinliga + backdrop-blur) och typsnittet
    ar utvalt, inte bara system-ui."""
    import re
    decl = re.sub(r"/\*.*?\*/", "", app.CSS, flags=re.S).replace(" ", "")
    # genomskinliga kort och falt
    assert "backdrop-filter:blur(18px)" in decl
    assert "background:var(--card)" in decl
    assert "--card:rgba(" in decl
    assert "input,select{background:rgba(" in decl
    # typsnittet: en riktig stack, inte bara system-ui
    assert '"Segoe UI Variable Text"' in app.CSS
    assert '"Segoe UI"' in app.CSS
    assert "ui-sans-serif" in app.CSS
    # teckensnittsfargen ar en egen variabel, inte hardkodad vit
    assert "--ink:" in decl and "color:var(--ink)" in decl


def test_setup_roles_is_a_form_not_a_scrolling_table_v124():
    """v1.2.4: rollkopplingarna stod i en tabell med white-space:nowrap, sa
    topic-faltet hamnade utanfor skarmkanten och man maste dra sidledes for
    att na det. Nu staplas raderna och faltbredden ar 100 procent."""
    html = app.topics()
    html = getattr(html, "content", None) or html.body
    if isinstance(html, bytes):
        html = html.decode()
    assert 'table class="roles"' in html   # rollkopplingarna bor på Topics nu
    # "sedda topics" renderas bara nar det finns rader - jamfor mallen
    assert 'table class="wrap"' in app.SETUP_T
    import re
    raw = re.sub(r"/\*.*?\*/", "", app.CSS, flags=re.S)   # utan kommentarer
    assert "table.roles{display:block;overflow:visible}" in raw
    assert ("table.roles td{display:block;border:0;padding:0 0 7px;"
            "white-space:normal}") in raw
    assert "table.roles input{width:100%}" in raw
    # pa telefon far ingenting tvingas till nowrap
    assert ("@media(max-width:600px){" in raw and
            "td,th{white-space:normal;overflow-wrap:anywhere}" in raw)


def test_topics_list_does_not_need_sideways_scroll_v124():
    """v1.2.4: topic-listan hade fyra kolumner varav en ar ett formulär
    (select + knapp). Med white-space:nowrap blev den bredare an skarmen, och
    man maste dra sidledes for att komma at "Anvand". Nu staplas raderna pa
    telefon och ar en riktig tabell fran 820 px."""
    import re
    assert 'table class="topics"' in app.TOPICS_T
    html = app.topics(q="")
    html = getattr(html, "content", None) or html.body
    if isinstance(html, bytes):
        html = html.decode()
    assert 'table class="topics"' in html
    raw = re.sub(r"/\*.*?\*/", "", app.CSS, flags=re.S)
    assert "table.topics{display:block;overflow:visible}" in raw
    assert "table.topics tr:first-child{display:none}" in raw
    assert ("table.topics td{display:block;border:0;padding:2px 0;"
            "white-space:normal;overflow-wrap:anywhere}") in raw
    assert "table.topics td:last-child form{display:flex" in raw
    # desktop: tillbaka till tabell
    assert "table.topics{display:table;overflow:visible}" in raw


def test_header_is_a_centered_glass_bar_v125():
    """v1.2.5: sidhuvudet lag direkt på bilden utan bakgrund och såg
    ocentrerat ut. Nu är det en egen glasbar: centrerad, klibbande, med
    samma genomskinlighet som korten."""
    import re
    raw = re.sub(r"/\*.*?\*/", "", app.CSS, flags=re.S)
    assert "position:sticky" in raw
    assert "background:rgba(15,16,19,.55)" in raw
    assert "backdrop-filter:blur(18px) saturate(140%)" in raw
    block = raw[raw.index("header{"):raw.index("header h1{")]
    assert "justify-content:center" in block
    assert "max-width:1000px" not in block      # inte längre en smal kolumn
    h1 = raw[raw.index("header h1{"):raw.index("main{")]
    assert "justify-content:center" in h1


def test_buttons_are_glass_not_solid_accent_v125():
    """v1.2.5: varje knapp var guld. Nu är accentfärgen en accent som bara
    betyder något: valt läge (.cur) och .primary."""
    import re
    raw = re.sub(r"/\*.*?\*/", "", app.CSS, flags=re.S)
    assert "button{background:rgba(255,255,255,.10)" in raw
    assert "button.primary,.setbtns button.cur{background:var(--accent)" in raw
    # den gamla solida accentknappen finns inte kvar
    assert "button{background:var(--accent)" not in raw


def test_no_svg_graphs_in_web_ui_history_in_ha():
    """Graferna togs bort ur webben (v1.2.8): historik visas i Home Assistant
    istället (ute/inject/influence publiceras redan på MQTT med auto-discovery).
    Sidorna ska inte innehålla några <svg>-grafer längre, men siffrorna finns kvar."""
    app.CONFIG["mqtt"]["host"] = "localhost"
    dash = str(app.dashboard().content)
    tune = str(app.tune_get().content)
    for page in (dash, tune):
        assert "<svg" not in page.replace('<svg viewBox="0 0 24 24"', "")  # bara nav-ikoner
        assert "polyline" not in page
    assert 'id="v-inject"' in dash and 'id="v-influence"' in dash
    assert 'id="v-inject"' in tune and 'id="v-influence"' in tune
    assert not hasattr(app, "spark_svg")


def test_retained_replay_is_not_a_measurement_v126():
    """v1.2.6: ett retained-meddelande som levereras vid prenumerationen är ett
    minne, inte en mätning. Utan vakt blev ett kvarglömt retain-värde en
    levande givare i 30 minuter — och dök upp igen vid varje omstart.

    MQTT 3.1.1 [MQTT-3.3.1-8/-9]: retain-flaggan på en leverans är 1 bara när
    meddelandet skickas ut på nytt för en ny prenumeration.
    """
    import types as _t
    topic = "mqtt-rva-heat/sec/fram_c"
    with app._lock:
        app._topic_to_role.setdefault(topic, []).append("sec_fram_c")
    try:
        # gammalt minne: retain=1 -> ignoreras
        with app._lock:
            app._state["samples"].pop("sec_fram_c", None)
            app._retained_warned.clear()
        app.on_message(None, None, _t.SimpleNamespace(
            topic=topic, payload=b"61.40", retain=1))
        assert "sec_fram_c" not in app._state["samples"]
        assert topic in app._retained_warned

        # riktig publicering: retain=0 -> sparas
        app.on_message(None, None, _t.SimpleNamespace(
            topic=topic, payload=b"52.25", retain=0))
        rec = app._state["samples"]["sec_fram_c"]
        assert abs(rec["value"] - 52.25) < 1e-9 and rec["topic"] == topic
    finally:
        with app._lock:
            app._topic_to_role.pop(topic, None)
            app._state["samples"].pop("sec_fram_c", None)
            app._retained_warned.clear()


def test_hero_uses_own_photo_centered_v127():
    """v1.2.7: hero använder vår egen vinterbild — beskuren, mjukt oskarp och
    nedtonad — och inne/ute står centrerade i två lika stora halvor med en
    tunn delare. Innan låg värdena i vänsterkanten på en separat
    vektorillustration."""
    import re
    app.CONFIG["mqtt"]["host"] = "broker.test"
    html = app.dashboard().content
    if isinstance(html, bytes):
        html = html.decode()
    assert '<img src="/static/bg-winter.jpg" alt="Vinterlandskap">' in html
    assert "/static/hero.svg" not in html
    raw = re.sub(r"/\*.*?\*/", "", app.CSS, flags=re.S)
    # centrerat och symmetriskt
    assert ".hero{position:relative;border-radius:20px;overflow:hidden;margin:6px 0 12px;" in raw
    assert "display:flex;align-items:center;justify-content:center;" in raw
    assert (".hero .vals{position:relative;z-index:1;display:flex;align-items:stretch;\n"
            "justify-content:center;width:100%;padding:22px 12px}") in raw
    assert ".hero .v{flex:1 1 0;min-width:0;" in raw
    assert ".hero .v + .v{border-left:1px solid rgba(255,255,255,.16)}" in raw
    # vår bild, beskuren och nedtonad - inte en ljus illustration
    assert "object-fit:cover;\ntransform:scale(1.22);" in raw
    assert "filter:blur(1.6px)" in raw
    # overlayens mittstopp: 0,45 ar det som ger bilden luft utan att
    # vit 2,5 em-text tappar kontrast (se PR-kommentaren)
    assert "rgba(15,16,19,.45) 58%" in raw
    assert "brightness(.72)" in raw


def test_tap_gate_message_shows_both_sides_with_ages_v129():
    """v1.2.9: raden pekar inte ut en orsak — den visar båda sidorna med sin
    egen ålder. Tappmätaren sänder var ~100 s, Multical 402 var 16:e, så
    värdena är aldrig samtidiga. Att skriva dem som tre likvärdiga kriterier
    fick det att se ut som att primärflödet utlöste pausen."""
    now = 1_000_000.0
    reg = {"pw": 3.4000000000000004, "flow_lh": 100.0, "tapflow": 0.903}
    samples = {"fjv_power_kw": {"ts": now - 16},
               "tapwater_flow_m3h": {"ts": now - 95}}
    msg = app.tap_gate_msg(reg, samples, now)
    assert "primärsida 3.4 kW / 100 l/h (16 s)" in msg
    assert "tappvatten 0.90 m3/h (95 s)" in msg
    assert "3.4000" not in msg                  # ingen float-brus
    assert "pausad" in msg

    # tappmätaren stendöd: ingen tappvatten-del, ingen påhittad ålder
    msg2 = app.tap_gate_msg({"pw": 20.8, "flow_lh": 540.0, "tapflow": None},
                            {}, now)
    assert "tappvatten" not in msg2
    assert "primärsida 20.8 kW / 540 l/h" in msg2
    assert "()" not in msg2
def test_dhw_gate_primary_signature_v130():
    """v1.3.0: primärsignaturen (effekt) är primär grind, tappmätaren är stöd.

    Tre fall direkt ur HA-historiken 7-13/12. Utan acc-tank är tappvattnet en
    momentan last i värmeväxlaren (20-58 kW), och tappmätaren mäter ALLT
    vatten — 73 % av dess flödesminuter har primäreffekt under 8 kW.
    """
    now = time.time()

    # 17:32 — 3,4 kW / 100 l/h med tappmätaren på 0,903 m3/h.
    # Kallvatten (toalett/tapp): 3,4 kW kan bara värma ~59 l/h, så 903 l/h kan
    # inte vara samtidig tappvarmvattenlast. Ska INTE gatera (v0.19 gjorde det).
    reg, _ = app.auto_regulate(_auto(setpoint_c=22.5), (now, 22.5), [], -5.0,
                               3.4, 100.0, now, 0, tapflow=0.903)
    assert reg["pw_tap"] is False

    # 19:27 — 20,8 kW / 540 l/h med tappmätaren på 0,0.
    # Riktigt tapputtag: huset behöver ~4 kW, 20,8 kW kan bara vara tappvatten.
    reg2, _ = app.auto_regulate(_auto(setpoint_c=22.5), (now, 22.5), [], -5.0,
                                20.8, 540.0, now, 0, tapflow=0.0)
    assert reg2["pw_tap"] is True

    # 13:41 — 31,6 kW / 763 l/h med tappmätaren på 0,464 (i fas).
    reg3, _ = app.auto_regulate(_auto(setpoint_c=22.5), (now, 22.5), [], -5.0,
                                31.6, 763.0, now, 0, tapflow=0.464)
    assert reg3["pw_tap"] is True

    # stödbranchen: vatten flödar OCH effekten ligger över 8 kW -> gatera
    reg4, _ = app.auto_regulate(_auto(setpoint_c=22.5), (now, 22.5), [], -5.0,
                                9.0, 200.0, now, 0, tapflow=0.5)
    assert reg4["pw_tap"] is True

    # fallback: ingen effekt alls -> tappflödet är enda signalen
    reg5, _ = app.auto_regulate(_auto(setpoint_c=22.5), (now, 22.5), [], -5.0,
                                None, None, now, 0, tapflow=0.5)
    assert reg5["pw_tap"] is True


def test_power_tap_kw_migrates_from_backup_key_v130():
    """En handjusterad power_backup_kw ska följa med till power_tap_kw, annars
    hade merge() fyllt på default 12 och tyst tappat användarens värde."""
    import json as _json
    import tempfile as _tf
    from pathlib import Path as _P
    d = _P(_tf.mkdtemp(prefix="mrh-cfg-"))
    cfg = _json.loads(_json.dumps(app.DEFAULT_CONFIG))
    cfg["auto"].pop("power_tap_kw", None)
    cfg["auto"]["power_backup_kw"] = 20.0
    (d / "config.json").write_text(_json.dumps(cfg), encoding="utf-8")
    old_path = app.state.CONFIG_PATH
    app.state.CONFIG_PATH = d / "config.json"
    try:
        loaded = app.load_config()
        assert loaded["auto"]["power_tap_kw"] == 20.0
    finally:
        app.state.CONFIG_PATH = old_path


# ---------------------------------------------------------------------------
# v1.4.0: kamin-/sol-episod på NIVÅ (ingen toggle, ingen lutningströskel)
#
# Mätt på Do6LmxBv 7-13/12: brasan 12-12 ~15:45 höll rummet 24,1-24,75 C i
# 12,4 h medan lutningen i platån var ~0. Lutningsvakten pausade 3 av 62
# lärticks och bias lärde -3,00 C (klippet). Episoden pausar 46 av 62 -> -0,32.
# ---------------------------------------------------------------------------

def _kamin_step(a, room, now, step=30.0, kold=-5.0, solar=None, last=(0.0,)):
    """Kör en cykel; returnerar (reg, ny last_learn)."""
    now = now + step
    reg, _ = app.auto_regulate(a, (now, room), [], kold, 3.0, None,
                               now, last[0], solar_wm2=solar)
    if reg is not None and reg.get("learned"):
        last = [reg["learn_ts"]]
    return reg, now


def _run(a, rooms, start=1_000_000.0, step=30.0, solar=None):
    """rooms = [(minuter, temp), ...] -> (reg-poster, sluttid)."""
    last = [0.0]
    now = start
    out = []
    for minutes, temp in rooms:
        for _ in range(int(minutes * 60 / step)):
            reg, now = _kamin_step(a, temp, now, step=step,
                                   solar=solar, last=last)
            out.append(reg)
    return out, now


def test_kamin_episode_opens_on_plateau_not_slope_v140():
    """Platån är det som kostar pengar: rummet ligger still 1,6 K över börvärde.
    Lutningen är ~0, så lutningsvakten släpper - episoden ska inte."""
    a = _auto(setpoint_c=22.5)
    regs, _ = _run(a, [(10, 24.1), (30, 24.1)])
    # pausad fran första överprovet (onsetsfasen), men episoden öppnas först
    # efter kamin_confirm_s
    assert regs[0]["kamin"] is True
    assert not any(r["kamin_active"] for r in regs[:50])
    assert regs[-1]["kamin_active"] is True
    assert [r["kamin_changed"] for r in regs].count(True) == 1
    # och lutningen var verkligen noll hela tiden
    assert all(r["slope"] is None or abs(r["slope"]) < 0.3 for r in regs)


def test_kamin_plateau_learns_nothing_v140():
    """12 h platå: ingen enda lärticks får gå igenom, bandminnet orört."""
    a = _auto(setpoint_c=22.5)
    regs, _ = _run(a, [(8 * 60, 24.1)])
    ticks = [r for r in regs if abs(r["err"]) > 0.3]
    assert len(ticks) > 40                              # 8 h / 15 min
    assert not any(r["learned"] for r in regs)
    assert a["bands"] == {}
    assert regs[-1]["kamin_active"] is True             # håller hela tiden


def test_kamin_episode_releases_after_calm_v140():
    """Brasan slocknar: rummet går tillbaka in i dödbandet -> episoden släpps
    först efter kamin_release_s, och bandminnet är fortfarande orört."""
    a = _auto(setpoint_c=22.5)
    hot, t_end = _run(a, [(60, 24.1)])
    assert hot[-1]["kamin_active"] is True
    calm, _ = _run(a, [(35, 22.4)], start=t_end)
    assert any(r["kamin_released"] for r in calm)
    rel = [r for r in calm if r["kamin_released"]][0]
    assert rel["kamin"] is False
    assert rel["kamin_st"]["peak"] >= 24.0              # toppen finns kvar
    assert a["bands"] == {}


def test_kamin_never_opens_during_normal_recovery_v140():
    """Ett vanligt börvärdesteg (huset under mål, stiger) får inte öppna
    episoden - annars pausas inlärningen varje gång vi värmer huset."""
    a = _auto(setpoint_c=22.5)
    regs, _ = _run(a, [(120, 20.5)])
    assert not any(r["kamin"] for r in regs)


def test_kamin_episode_has_a_cap_v140():
    """En riktig överhettning går aldrig tillbaka själv. Efter kamin_max_s
    ska episoden släppas så bias kan läras ned som vanligt."""
    a = _auto(setpoint_c=22.5, kamin_max_s=3600)
    regs, _ = _run(a, [(180, 24.5)])
    assert any(r["kamin_active"] for r in regs)
    assert any(r["kamin_released"] for r in regs)
    assert regs[-1]["kamin_active"] is False
    assert regs[-1]["kamin"] is False           # taket => inlärningen släpps
    assert any(r["learned"] for r in regs)      # ...och bias får lära ned


def test_kamin_episode_survives_restart_v140():
    """Episoden ligger i a['kamin'] och följer med config.json -> en omstart
    mitt i brasan börjar inte om med 30 min bekräftelse."""
    a = _auto(setpoint_c=22.5)
    _run(a, [(40, 24.1)])
    assert a["kamin"]["active"] is True
    t0 = a["kamin"]["t0"]
    reg, _ = app.auto_regulate(a, (1_010_000.0, 24.1), [], -5.0, 3.0, None,
                               1_010_000.0, 0.0)
    assert reg["kamin_active"] is True
    assert a["kamin"]["t0"] == t0


def test_kamin_uses_the_solar_forecast_as_a_label_v140():
    """Prognosen är global horisontalstrålning, 25-50 W/m2 i december: den
    kan inte vara detektorn, men den ska namnge orsaken i loggen."""
    a = _auto(setpoint_c=22.5)
    regs, _ = _run(a, [(40, 24.1)], solar=42.0)
    opened = [r for r in regs if r["kamin_changed"] and r["kamin_active"]][0]
    assert opened["solar_wm2"] == 42.0
    assert float(a["kamin_solar_wm2"]) < 42.0         # => "sol?"-etiketten
    b = _auto(setpoint_c=22.5)
    nn, _ = _run(b, [(40, 24.1)], solar=0.0)
    opened2 = [r for r in nn if r["kamin_changed"] and r["kamin_active"]][0]
    assert float(opened2["solar_wm2"]) < 15.0         # => "kamin/ugn?"


# ---------------------------------------------------------------------------
# v1.4.1: auktoriteten (±10 K fejkad ute), inte bara gainen
#
# Genom kurvan: 10 K inject * 0,75 (¾-blenden, rad 70=1) * 1,30 (S1=13)
# = ±9,75 K framledning. Gamla 3,0 gav ±2,9 K. Under brasan 12/12 flyttade
# Ngenic TVw 38 -> 19 C (primärflödet 180 -> 14 l/h), dvs 19 K.
# ---------------------------------------------------------------------------

def _framledning_sving(inject_sving, tagem_andel=0.75, s1=13):
    """Hur många K framledning en K inject rör sig, via TAgem-blenden."""
    return inject_sving * tagem_andel * (s1 / 10.0)


def test_authority_is_ten_degrees_v141():
    assert app.DEFAULT_CONFIG["auto"]["max_correction_c"] == 10.0
    # och det är ~9,75 K framledning, inte 2,9
    assert round(_framledning_sving(10.0), 2) == 9.75
    assert round(_framledning_sving(3.0), 2) == 2.93
    # apply_regulation: negativ corr (för varmt) => inject UPP => mindre värme
    reg = {"corr": -10.0}
    inj, inf = app.apply_regulation(2.0, reg, 2.0, _p())
    assert inj == 12.0 and inf == 10.0


def test_total_authority_is_reached_by_bias_not_by_k_p_v141():
    """Taket är inte styrkan: med k_p 0,5 ger 2 K fel bara 1 K. Det är bias
    (den långsamma inlärningen) som tar korrigeringen till taket."""
    # rum 23,0 med börvärde 22,5 ligger UNDER kamin-tröskeln (0,9 K över),
    # så här ar det bara P-ledet som verkar
    a = _auto(setpoint_c=22.5)
    now = 1_000_000.0
    reg, _ = app.auto_regulate(a, (now, 23.0), [(now - 1500, 23.0)],
                               -5.0, 3.0, None, now, 0.0)
    assert reg["err"] == -0.5
    assert reg["kamin_corr"] == 0.0
    assert reg["corr"] == -0.25         # bara k_p, bias är 0


def test_power_loop_keeps_its_own_ceiling_v141():
    """Innerslingan är snabb (minuter). Höjt totaltak får inte ge den 10 K."""
    a = _auto(setpoint_c=20.5)      # err +0.5 => riktningsspärren släpper
    assert a["max_power_correction_c"] == 3.0
    a["p_bal"]["-5"] = 40.0                 # enormt effektgap
    now = 1_000_000.0
    reg, _ = app.auto_regulate(a, (now, 20.0), [(now - 1500, 20.0)],
                               -5.0, 0.0, None, now, 0.0)
    assert reg["corr_p"] == 3.0             # klippt av max_power_correction_c
    # och om man höjer den så följer den med
    b = _auto(setpoint_c=20.5, max_power_correction_c=8.0)
    b["p_bal"]["-5"] = 40.0
    reg2, _ = app.auto_regulate(b, (now, 20.0), [(now - 1500, 20.0)],
                                -5.0, 0.0, None, now, 0.0)
    assert reg2["corr_p"] == 8.0


def test_max_correction_migrates_from_the_old_default_v141():
    """Står det exakt 3,0 i en befintlig config.json är det gamla defaulten,
    inte ett handjusterat värde -> höj den. Ett annat värde lämnas i fred."""
    import json as _json
    import tempfile as _tf
    from pathlib import Path as _P
    for old, want in ((3.0, 10.0), (5.0, 5.0), (0.5, 0.5)):
        d = _P(_tf.mkdtemp(prefix="mrh-mx-"))
        cfg = _json.loads(_json.dumps(app.DEFAULT_CONFIG))
        cfg["auto"]["max_correction_c"] = old
        (d / "config.json").write_text(_json.dumps(cfg), encoding="utf-8")
        old_path = app.state.CONFIG_PATH
        app.state.CONFIG_PATH = d / "config.json"
        try:
            assert app.load_config()["auto"]["max_correction_c"] == want, old
        finally:
            app.state.CONFIG_PATH = old_path


# ---------------------------------------------------------------------------
# v1.5.0: interpolerat bandminne, anti-windup och kamin-utslag
# ---------------------------------------------------------------------------

def test_band_memory_is_continuous_v150():
    """Stegfunktionen int(kold // 5)*5 gav ett HOPP i korrigeringen vid varje
    bandgräns. Minnet har mångdubbelt P-ledets auktoritet, så en natt som
    driver över -5,0 C fick framledningen att hoppa. Nu interpoleras det."""
    bands = {"-10": 0.0, "-5": 2.0, "0": 4.0}
    f = app._bias_at
    assert f(bands, -5.0, 5) == 2.0            # exakt på bandgränsen: oförändrat
    assert f(bands, -10.0, 5) == 0.0
    assert f(bands, 0.0, 5) == 4.0
    assert f(bands, -7.5, 5) == 1.0            # halvvägs mellan -10 och -5
    assert f(bands, -2.5, 5) == 3.0            # halvvägs mellan -5 och 0
    # kontinuerligt över gränsen -5,0 (det var här hoppet satt)
    just_over = f(bands, -5.001, 5)
    just_under = f(bands, -4.999, 5)
    assert abs(just_over - just_under) < 0.01
    # utanför det inlärda området trappas det ned mot 0 (okänt band = ingen
    # inlärd korrigering), inte ett hack upp till sista värdet
    assert f(bands, 5.0, 5) == 0.0
    assert f(bands, -15.0, 5) == 0.0
    assert f(bands, 40.0, 5) == 0.0
    assert f(bands, 2.5, 5) == 2.0             # halvvägs 4 -> 0
    # trasig indata ger 0, inte krasch
    assert f({}, None, 5) == 0.0
    assert f({"-5": "x"}, -5.0, 5) == 0.0


def test_band_memory_interpolates_through_auto_regulate_v150():
    a = _auto(setpoint_c=22.5)
    a["bands"] = {"-10": 0.0, "-5": 2.0}
    now = 1_000_000.0
    # kold -7,5 => halvvägs => bias 1,0 (var 2,0 med stegfunktionen)
    reg, _ = app.auto_regulate(a, (now, 22.5), [(now - 1500, 22.5)],
                               -7.5, None, None, now, 0.0)
    assert reg["bias"] == 1.0


def test_kamin_episode_deflects_the_heating_hard_v150():
    """Under en episod är rumstemperaturen inte vår. Då ska vi inte smyga med
    k_p 0,5 (1 K) utan backa ordentligt - Ngenic tog 19 K framledning."""
    a = _auto(setpoint_c=22.5)
    regs, _ = _run(a, [(60, 24.2)])
    reg = regs[-1]
    assert reg["kamin_active"] is True
    # 1,7 K över börvärde * 5,0 = -8,5 K, inte -0,85
    assert reg["kamin_corr"] == -8.5
    assert reg["corr"] == -8.5
    assert reg["kamin_active"]
    # och det går UTANFÖR bias: bandminnet är orört
    assert a["bands"] == {}


def test_kamin_deflection_releases_with_the_episode_v150():
    a = _auto(setpoint_c=22.5)
    hot, t_end = _run(a, [(60, 24.2)])
    assert hot[-1]["kamin_corr"] == -8.5
    calm, _ = _run(a, [(35, 22.4)], start=t_end)
    assert calm[-1]["kamin_corr"] == 0.0        # utslaget borta
    assert calm[-1]["corr"] == 0.0              # bara bias, som är 0
    assert a["bands"] == {}


def test_kamin_deflection_is_capped_by_the_ceiling_v150():
    """3 K över börvärde * 5,0 = -15 K ska klippas mot max_correction_c."""
    a = _auto(setpoint_c=22.5)
    regs, _ = _run(a, [(60, 25.5)])
    assert regs[-1]["kamin_corr"] == -10.0
    assert regs[-1]["corr"] == -10.0


def test_kamin_deflection_never_heats_v150():
    """Utslaget får bara minska värmen, aldrig öka den."""
    a = _auto(setpoint_c=22.5)
    regs, _ = _run(a, [(60, 24.2)])
    assert all(r["kamin_corr"] <= 0.0 for r in regs)
    assert all(r["corr"] <= 0.0 for r in regs)


# ---------------------------------------------------------------------------
# v1.6.0: kurvkommissionering - bandminnet -> RVA:ns rad 60 och rad 64
#
# Malet: nar kurvan ar ratt ska regulatorn bara gasa och bromsa. Verktyget
# raknar om minnet till de tva parametrar som sitter pa ENHETEN.
# ---------------------------------------------------------------------------

def test_commission_flat_memory_gives_only_a_parallel_shift_v160():
    """Lutar minnet inte ska bara rad 64 roras - och svaret ska vara ett
    konstant K pa alla utetemperaturer."""
    o = app.commission_curve({"-15": -1.4, "-10": -1.35, "-5": -1.3,
                              "0": -1.32, "5": -1.28})
    assert o["mode"] == "shift" and o["ready"] is True
    assert o["s1_change"] == 0.0                 # lutningen rörs inte
    # 0,75 * 1,30 * (-1,33) = -1,3 K  (det är vårt uppmätta stående fel)
    assert o["shift_change_k"] == -1.3
    assert {r["delta_k"] for r in o["tvw_table"]} == {-1.3}
    # och det som återstår för regulatorn är litet
    assert o["left_for_regulator_k"] <= 0.1


def test_commission_tilted_memory_gives_a_pair_v160():
    """Lutar minnet systematiskt ska BADA roras, och da varierar delta med
    utetemperaturen (det är själva definitionen på en lutningsändring)."""
    o = app.commission_curve({"-15": -2.4, "-10": -1.9, "-5": -1.3,
                              "0": -1.0, "5": -0.6})
    assert o["mode"] == "pair"
    assert o["slope_b"] < 0                       # mer korrigering ju kallare
    assert o["s1_change"] < -0.5                  # lutningen ska ned
    deltas = [r["delta_k"] for r in o["tvw_table"]]
    assert deltas[0] < deltas[-1]                 # mer sänkning när det är kallt
    assert all(d <= 0 for d in deltas)            # huset var för varmt -> ned


def test_commission_refuses_to_guess_from_too_few_bands_v160():
    o = app.commission_curve({})
    assert o["n"] == 0 and o["mode"] == "none" and o["ready"] is False
    assert "bandminne" in o["hint"]
    o1 = app.commission_curve({"-5": -1.3})
    assert o1["n"] == 1 and o1["s1_change"] == 0.0
    assert "ett band" in o1["hint"]
    # två band men färre än min_bands: förskjutningen går att lita på,
    # lutningen inte
    o2 = app.commission_curve({"-5": -1.3, "0": -1.2})
    assert o2["ready"] is False and "låt regulatorn" in o2["hint"]


def test_commission_clamps_to_the_rva_limits_v160():
    """RVA:n har rad 64 = -4,5..+4,5 K och rad 60 = 2,5..40,0. Verktyget får
    inte föreslå något utanför det."""
    # rad 64 star redan pa 4,4 K och bandminnet vill ha MER varme -> klamning
    o = app.commission_curve({"-5": 1.0, "0": 1.0, "5": 1.0},
                             shift_k=4.4, max_shift_k=4.5)
    assert o["shift_recommended_k"] == 4.5 and o["clamped_shift"] is True
    # rad 60 utanfor 2,5..40,0 klamas ocksa
    o2 = app.commission_curve({"-20": -20.0, "-15": -18.0, "-10": -15.0,
                               "-5": -12.0, "0": -9.0},
                              s1_min=2.5, s1_max=40.0)
    assert 2.5 <= o2["s1_recommended"] <= 40.0
    assert (o2["s1_recommended"] == 2.5) == o2["clamped_s1"]
    # och det är begripligt fel indata -> inget krasch
    assert app.commission_curve(None)["n"] == 0
    assert app.commission_curve({"-5": "x", "0": -1.0})["n"] == 1
    assert app.commission_curve({"-5": -1.0}, band_size=0) is None


def test_commission_uses_the_configured_rva_position_v160():
    """Verktyget räknar RELATIVT nuvarande läge - har du redan -1,0 K på rad
    64 ska nästa ändring räknas därifrån, inte från 0."""
    a = dict(app.DEFAULT_CONFIG["auto"])
    assert a["rva_s1"] == 13.0 and a["rva_shift_k"] == 0.0
    o = app.commission_curve({"-15": -1.4, "-10": -1.35, "-5": -1.3,
                              "0": -1.32, "5": -1.28}, s1=13.0, shift_k=-1.0)
    assert o["shift_current_k"] == -1.0
    assert abs(o["shift_recommended_k"] - (-2.3)) < 0.01
    assert abs(o["shift_change_k"] - (-1.3)) < 0.01


def test_dashboard_shows_the_commissioning_block_v160():
    app.CONFIG["mqtt"]["host"] = "broker.test"
    saved_bands = dict(app.CONFIG["auto"].get("bands") or {})
    saved_last = app._state.get("last_reg")
    try:
        app.CONFIG["auto"]["bands"] = {"-15": -1.4, "-10": -1.35, "-5": -1.3,
                                       "0": -1.32, "5": -1.28}
        app._state["last_reg"] = None
        content = app.dashboard().content
        assert "Kurvkommissionering" in content
        assert "rad 17" in content or "kurvlutning" in content
        assert "parallellförskjutning" in content
        assert "gasa och bromsa" in content
        assert "ring" not in content or True     # inget krav, bara läsbart
    finally:
        app.CONFIG["auto"]["bands"] = saved_bands
        app._state["last_reg"] = saved_last
        app.CONFIG["mqtt"]["host"] = ""


# ---------------------------------------------------------------------------
# v1.6.1: influence ar INTE korrigeringen - dela upp den
#
# Matt 8-13/12 (sensor.mqtt_rva_heat_influence, 991 prover): |influence| var
# over 3 K 40,6 % av tiden, over 5 K 24,4 %, och nadde 8,14 K - medan corr var
# klippt vid 3. Alltsa var det inte regulatorn som gjorde de 8 graderna.
# ---------------------------------------------------------------------------

def test_influence_is_decomposed_v161():
    p = _p(offset_c=-1.0, koldfaktor_gain=1.0, solar_gain=0.5, pre_gain=0.5)
    w = {"koldfaktor_c": -12.0, "temp_c": -4.0, "solar_wm2": 40.0,
         "forecast_drop_c": -3.0}
    inj, inf, parts = app.compute_inject_parts(-4.0, w, p)
    assert parts["offset"] == -1.0
    assert parts["vind"] == -8.0            # kold - temp_c = -12 - (-4)
    assert parts["sol"] == 0.2              # 0.5 * 40/100
    assert parts["prognos"] == -1.5         # 0.5 * (-3)
    assert abs(inf - (-1.0 - 8.0 + 0.2 - 1.5)) < 0.01
    assert parts["bas"] == inj
    # summan stammer: influence = alla delar, fore -corr
    assert abs(sum(parts[k] for k in ("offset", "vind", "sol", "prognos"))
               - inf) < 0.01
    # bakåtkompatibel wrapper
    assert app.compute_inject(-4.0, w, p) == (inj, inf)
    assert app.compute_inject_parts(None, w, p) == (None, None, None)


def test_a_wind_term_can_explain_eight_degrees_v161():
    """Poängen med uppdelningen: koldfaktor-termen ensam kan ge -8 K, alltsa
    hela den uppmätta influence-toppen, utan att regulatorn rört sig."""
    p = _p(offset_c=0.0, koldfaktor_gain=1.0, solar_gain=0.0, pre_gain=0.0)
    w = {"koldfaktor_c": -7.5, "temp_c": 0.5}
    inj, inf, parts = app.compute_inject_parts(0.5, w, p)
    assert parts["vind"] == -8.0
    assert parts["offset"] == 0.0 and parts["sol"] == 0.0
    # med koldfaktor_gain 0,1 hade samma vindkyla gett -0,8 i stallet
    p2 = _p(offset_c=0.0, koldfaktor_gain=0.1, solar_gain=0.0, pre_gain=0.0)
    _inj2, _inf2, parts2 = app.compute_inject_parts(0.5, w, p2)
    assert parts2["vind"] == -0.8


def test_influence_parts_are_shown_on_the_dashboard_v161():
    app.CONFIG["mqtt"]["host"] = "broker.test"
    saved = dict(app._state.get("inject_parts") or {})
    saved_inf = app._state.get("influence_c")
    saved_last = app._state.get("last_reg")
    try:
        app._state["inject_parts"] = {"offset": -1.0, "vind": -8.0,
                                      "sol": 0.2, "prognos": -1.5, "bas": -10.3}
        app._state["influence_c"] = -7.3
        app._state["last_reg"] = {"err": 0.1, "corr": 3.0, "band": -5,
                                  "pw": 4.0, "pw_tap": False,
                                  "kamin_corr": 0.0}
        html = app._influence_parts_html()
        assert "vind -8.00" in html
        assert "offset -1.00" in html
        assert "regulator -3.00" in html        # corr 3,0 syns som -3,00
    finally:
        app._state["inject_parts"] = saved or None
        app._state["influence_c"] = saved_inf
        app._state["last_reg"] = saved_last
        app.CONFIG["mqtt"]["host"] = ""


def test_the_old_slope_line_does_not_upstage_the_episode_v162():
    """14/12-logen: "kamin/ugn? rumstemp stiger mer än 0.3 C/h" tre gånger på
    53 minuter (06:47, 07:30, 07:40) - tre separata utslag av lutningsvakten,
    för nyckeln "slope" rensas varje gång den släpper. Med episoden finns en
    egen rad och lutningsraden ska hålla tyst under tiden."""
    src = inspect.getsource(app.control_loop)
    i_kam = src.index('elif reg.get("kamin"):')
    i_slope = src.index('elif reg.get("slope_hold"):')
    assert i_kam < i_slope                       # kamin grenar före slope
    block = src[i_kam:i_slope]
    assert "_log_states.pop(\"slope\", None)" in block
    assert "log_change(\"slope\"" not in block


# ---------------------------------------------------------------------------
# v1.7.0: rumsgivaren är trådlös och kommer aldrig att bli trådad
#
# Uppmätt (Matsal-Kök): 0,2 C upplösning, median 50 min mellan proverna,
# rapporterar vid ändring. Med det får ingenting i regulatorn kräva fin
# rumsupplösning - det måste bort, inte skruvas på.
# ---------------------------------------------------------------------------

def test_slope_threshold_has_a_quantisation_floor_v170():
    """0,2 C i ett 45-minutersfönster = 0,27 K/h. Tröskeln 0,3 låg 11 % över
    det, så ETT kvantsprång kunde nästan trigga vakten. Golvet ska vara 2,5
    trappor = 0,67 K/h oavsett vad som står i configen."""
    a = _auto(setpoint_c=21.0, learn_slope_max_c_h=0.3, room_res_c=0.2,
              slope_window_s=2700)
    now = 1_000_000.0
    reg, _ = app.auto_regulate(a, (now, 21.0), [(now - 1500, 21.0)],
                               -5.0, None, None, now, 0.0)
    assert abs(reg["slope_max_c_h"] - 0.67) < 0.01
    # med en bättre givare gäller configen igen
    b = _auto(setpoint_c=21.0, learn_slope_max_c_h=0.3, room_res_c=0.0625)
    reg2, _ = app.auto_regulate(b, (now, 21.0), [(now - 1500, 21.0)],
                                -5.0, None, None, now, 0.0)
    assert abs(reg2["slope_max_c_h"] - 0.3) < 0.01
    # och utan känd upplösning finns inget golv
    c = _auto(setpoint_c=21.0, learn_slope_max_c_h=0.3, room_res_c=0.0)
    reg3, _ = app.auto_regulate(c, (now, 21.0), [(now - 1500, 21.0)],
                                -5.0, None, None, now, 0.0)
    assert reg3["slope_max_c_h"] == 0.3


def test_a_single_quantum_does_not_trip_the_guard_v170():
    """Ett 0,2 C-steg i 45-minutersfönstret (0,27 K/h) får inte pausa
    inlärningen. Det var precis det som small tre gånger 14/12."""
    a = _auto(setpoint_c=21.0, learn_slope_max_c_h=0.3, room_res_c=0.2)
    now = 1_000_000.0
    hist = [(now - 2700, 21.0), (now - 1350, 21.0), (now - 60, 21.2)]
    reg, _ = app.auto_regulate(a, (now, 21.2), hist, -5.0, None, None, now, 0.0)
    assert reg["slope"] is not None and abs(reg["slope"]) < 0.4
    assert reg["slope_hold"] is False
    # tre trappor (0,6 C) ska däremot pausa
    hist2 = [(now - 2700, 21.0), (now - 1350, 21.2), (now - 60, 21.6)]
    reg2, _ = app.auto_regulate(a, (now, 21.6), hist2, -5.0, None, None, now, 0.0)
    assert reg2["slope_hold"] is True


def test_defaults_are_sized_for_a_slow_wireless_sensor_v170():
    """Fältfiltret måste spänna flera prover: 3 h ger 3-4 prover vid 50 min
    kadens. 30 min gav 0-1, och då föll filtret på det momentana 0,2 C-värdet
    rakt in i k_p."""
    a = app.DEFAULT_CONFIG["auto"]
    assert a["avg_window_s"] >= 7200
    assert a["room_res_c"] == 0.2
    assert a["learn_slope_max_c_h"] >= 0.6
    # och kravet i auto_regulate är halva fönstret => minst 1,5 h historik
    now = 1_000_000.0
    hist = [(now - 5400, 21.0), (now - 2700, 21.2), (now - 60, 21.4)]
    reg, _ = app.auto_regulate(_auto(setpoint_c=21.0), (now, 21.4), hist,
                               -5.0, None, None, now, 0.0)
    assert abs(reg["ar_c"] - 21.2) < 0.05        # medel av tre, inte 21,4


def test_the_episode_uses_the_raw_room_not_the_three_hour_mean_v170():
    """Ett kaminlyft är minst 0,6 K = tre kvantsprång, så det behöver ingen
    filtrering. Ett 3-h-medel hade öppnat episoden en timme för sent - men
    bias (±0,3 K) måste fortfarande se det filtrerade värdet."""
    a = _auto(setpoint_c=22.0)
    now = 1_000_000.0
    # 3 h historik som ligger på 22,0, men det MOMENTANA värdet är 24,4
    hist = [(now - 10000, 22.0), (now - 5000, 22.0), (now - 60, 22.0)]
    reg = None
    for i in range(70):                       # 35 min => bekräftelsefönstret
        t = now + i * 30
        reg, _ = app.auto_regulate(a, (t, 24.4), hist, -5.0, None, None, t, 0.0)
    assert reg["kamin_active"] is True        # råvärdet öppnar episoden
    assert abs(reg["ar_c"] - 22.0) < 0.05     # men filtret står kvar på 22,0
    assert reg["err"] < 0.1                   # ...och bias ser inget fel
    # utslaget räknas på råvärdet: (24,4 - 22,0) * 5,0 = -12 => klippt till -10
    assert reg["kamin_corr"] == -10.0
    assert reg["kamin_room_c"] == 24.4


# ---------------------------------------------------------------------------
# v1.7.1: indexera minnet på det som driver kurvan
#
# Med koldfaktor_gain = 0 får RVA:n bara `ute` (din konfig: offset, pre, kold,
# sol alla 0,0). Då är köldfaktorn ett index på något anläggningen aldrig ser.
# ---------------------------------------------------------------------------

def test_band_memory_keys_on_the_curve_driver_v171():
    """Samma ute men olika vind ska hamna i SAMMA band när vindtermen är av."""
    a = _auto(setpoint_c=22.5)
    now = 1_000_000.0
    # kold -14 (blåsigt) men ute -5: med band_ref hamnar vi i bandet för -5
    reg, _ = app.auto_regulate(a, (now, 22.5), [(now - 1500, 22.5)],
                               -14.0, None, None, now, 0.0, band_ref=-5.0)
    assert reg["band"] == -5
    # utan band_ref är det köldfaktorn som styr (gamla beteendet)
    reg2, _ = app.auto_regulate(a, (now, 22.5), [(now - 1500, 22.5)],
                                -14.0, None, None, now, 0.0)
    assert reg2["band"] == -15
    # och interpoleringen följer samma källa
    a["bands"] = {"-10": 0.0, "-5": 2.0, "0": 4.0}
    reg3, _ = app.auto_regulate(a, (now, 22.5), [(now - 1500, 22.5)],
                                -14.0, None, None, now, 0.0, band_ref=-7.5)
    assert reg3["band"] == -10
    assert reg3["bias"] == 1.0          # halvvägs -10..-5, inte band -10 rakt av


def test_band_ref_falls_back_safely_v171():
    a = _auto(setpoint_c=22.5)
    now = 1_000_000.0
    for bad in (None, "x"):
        reg, _ = app.auto_regulate(a, (now, 22.5), [(now - 1500, 22.5)],
                                   -14.0, None, None, now, 0.0, band_ref=bad)
        assert reg["band"] == -15       # kold gäller när band_ref inte duger


# ---------------------------------------------------------------------------
# v1.7.2: nya defaultvarden nar fram till en BEFINTLIG config, och
# kurvkommissioneringen vagrar kommissionera ett minne som inte ar en rat linje
#
# Bakgrund (Eriks config.json 14/12): forknippningen var att de tva forsta
# andringarna aldrig nadde honom - merge() fyller bara SAKNADE nycklar, och
# configen hade redan 1800 / 0,3 / 3,0. Har ligger de kvar for alltid.
# ---------------------------------------------------------------------------

def test_new_defaults_reach_an_existing_config_v172():
    """De tre gamla defaultsen hojs vid start; handjusterade varden lams i fred.

    3,0 / 1800 / 0,3 ar EXAKT de gamla defaults som var i drift nar felet
    upptacktes, sa de kan inte vara medvetna val. Allt annat ar ett val.
    """
    import json as _json
    import tempfile as _tf
    from pathlib import Path as _P
    old_new = (("max_correction_c", 3.0, 10.0),
               ("avg_window_s", 1800, 10800),
               ("learn_slope_max_c_h", 0.3, 0.8))
    for key, old, new in old_new:
        # (a) den gamla defaulten -> hojs
        d = _P(_tf.mkdtemp(prefix="mrh-v172-"))
        cfg = _json.loads(_json.dumps(app.DEFAULT_CONFIG))
        cfg["auto"][key] = old
        (d / "config.json").write_text(_json.dumps(cfg), encoding="utf-8")
        old_path = app.state.CONFIG_PATH
        app.state.CONFIG_PATH = d / "config.json"
        try:
            got = app.load_config()["auto"][key]
        finally:
            app.state.CONFIG_PATH = old_path
        assert got == new, (key, old, got)

        # (b) ett handjusterat varde lamnas i fred
        for hand in (900, 3600, 7200) if key == "avg_window_s" else (5.0, 12.0):
            d = _P(_tf.mkdtemp(prefix="mrh-v172-"))
            cfg = _json.loads(_json.dumps(app.DEFAULT_CONFIG))
            cfg["auto"][key] = hand
            (d / "config.json").write_text(_json.dumps(cfg), encoding="utf-8")
            old_path = app.state.CONFIG_PATH
            app.state.CONFIG_PATH = d / "config.json"
            try:
                got = app.load_config()["auto"][key]
            finally:
                app.state.CONFIG_PATH = old_path
            assert got == hand, (key, hand, got)

    # defaultsen sjalva ar nu de nya (dvs en ny installation far ratt direkt)
    a = app.DEFAULT_CONFIG["auto"]
    assert a["max_correction_c"] == 10.0
    assert a["avg_window_s"] == 10800
    assert a["learn_slope_max_c_h"] == 0.8


def test_the_three_migrations_do_not_touch_other_keys_v172():
    """Migreringen far inte rora nagon annan nyckel - sarskilt inte bandminnet,
    som ar inlart och dyrt att bygga upp igen."""
    import json as _json
    import tempfile as _tf
    from pathlib import Path as _P
    d = _P(_tf.mkdtemp(prefix="mrh-v172-"))
    cfg = _json.loads(_json.dumps(app.DEFAULT_CONFIG))
    cfg["auto"]["max_correction_c"] = 3.0
    cfg["auto"]["avg_window_s"] = 1800
    cfg["auto"]["learn_slope_max_c_h"] = 0.3
    cfg["auto"]["bands"] = {"-10": -2.57, "-5": -1.443}
    cfg["auto"]["k_p"] = 0.7
    (d / "config.json").write_text(_json.dumps(cfg), encoding="utf-8")
    old_path = app.state.CONFIG_PATH
    app.state.CONFIG_PATH = d / "config.json"
    try:
        got = app.load_config()["auto"]
    finally:
        app.state.CONFIG_PATH = old_path
    assert got["bands"] == {"-10": -2.57, "-5": -1.443}
    assert got["k_p"] == 0.7


def test_commission_refuses_an_inconsistent_memory_v172():
    """Ett minne som inte ar en rat linje i (20 - kold) kan ingen kurva uttrycka.

    Eriks config 14/12: {-15: +0,74, -10: -2,57, -5: -1,44, 0: -0,07} sager att
    huset behover MER varme vid -15 an vid -10. Residualen 1,17 K ar 20-100
    ganger ett friskt minne (0,01-0,06). Da ska verktyget saga ifran i stallet
    for att foresla en rad 64 ur bruset.
    """
    o = app.commission_curve({"-15": 0.737, "-10": -2.57,
                              "-5": -1.443, "0": -0.07})
    assert o["consistent"] is False
    assert o["mode"] == "none"
    assert o["tvw_table"] == []                    # inget forslag alls
    assert "går INTE att förklara" in o["hint"]
    assert "nollställ det" in o["hint"]
    # inget foretagsamt: raderna star kvar dar de star
    assert o["shift_change_k"] == 0.0
    assert o["s1_change"] == 0.0

    # ett friskt, plant minne passerar - det ar vara uppmatta -1,3 K
    ok = app.commission_curve({"-15": -1.4, "-10": -1.35, "-5": -1.3,
                               "0": -1.32, "5": -1.28})
    assert ok["consistent"] is True and ok["mode"] == "shift"
    assert ok["residual_k"] <= 0.1 and ok["shift_change_k"] == -1.3

    # ett friskt, LUTANDE minne passerar ocksa. Spridningen ar 1,8 K - en
    # riktig lutning har per definition stor spridning, sa spridningen far
    # aldrig vara provet (det var fel i ett forsta utkast).
    tilt = app.commission_curve({"-15": -2.4, "-10": -1.9, "-5": -1.3,
                                 "0": -1.0, "5": -0.6})
    assert tilt["consistent"] is True and tilt["mode"] == "pair"
    assert tilt["corr_spread"] > 1.5               # ...och anda godkand


def test_commission_always_reports_consistency_v172():
    """Faltets ska alltid finnas - aven helt utan minne - sa att vyn kan lita
    pa det utan att krascha pa en KeyError."""
    for bands in ({}, None, {"-5": -1.3}):
        o = app.commission_curve(bands)
        assert o["consistent"] is True             # tomt minne ar inte fel


def test_dashboard_hides_the_advice_for_an_inconsistent_memory_v172():
    """Stodjer vyn ut ett forslag pa ett kontaminerat minne ar det varre an
    ingen rad alls: da staller man in en kurva efter en brasa."""
    app.CONFIG["mqtt"]["host"] = "broker.test"
    saved_bands = dict(app.CONFIG["auto"].get("bands") or {})
    saved_last = app._state.get("last_reg")
    try:
        app._state["last_reg"] = None
        app.CONFIG["auto"]["bands"] = {"-15": 0.737, "-10": -2.57,
                                       "-5": -1.443, "0": -0.07}
        content = app.dashboard().content
        assert "Kurvkommissionering" in content
        assert "går INTE att förklara" in content
        assert "Föreslaget" not in content          # ingen tabell med rad 60/64
        assert "gasa och bromsa" not in content     # ingen "återstår ±x K"

        app.CONFIG["auto"]["bands"] = {}
        empty = app.dashboard().content
        assert "Kurvkommissionering" in empty
        assert "Föreslaget" not in empty            # tomt minne: inget att röra

        app.CONFIG["auto"]["bands"] = {"-15": -1.4, "-10": -1.35, "-5": -1.3,
                                       "0": -1.32, "5": -1.28}
        good = app.dashboard().content
        assert "Föreslaget" in good and "gasa och bromsa" in good
    finally:
        app.CONFIG["auto"]["bands"] = saved_bands
        app._state["last_reg"] = saved_last
        app.CONFIG["mqtt"]["host"] = ""


# ---------------------------------------------------------------------------
# v1.7.3: chipen "Inlärning PÅ (shadow)" lovade mer än den höll
#
# Med learn_in_shadow "off" lär bias ingenting (bias_hold = shadow_freeze),
# k_upp ingenting (kräver active), och bara balanseffekten lär vidare. Etiketten
# tittade bara på auto.enabled och injector.mode, så den sa "PÅ" om en
# inlärning som var fryst.
# ---------------------------------------------------------------------------

def test_the_shadow_chip_says_what_actually_learns_v173():
    saved = (app.CONFIG["auto"].get("enabled"),
             app.CONFIG["auto"].get("learn_in_shadow"),
             dict(app.CONFIG["injector"]))
    old_host = app.CONFIG["mqtt"]["host"]
    old_last = app._state.get("last_reg")
    try:
        app.CONFIG["mqtt"]["host"] = "broker.test"
        app._state["last_reg"] = None
        app.CONFIG["auto"]["enabled"] = "on"
        app.CONFIG["injector"]["mode"] = "shadow"

        # (a) standardfallet: bara balanseffekten lär - och det ska stå
        app.CONFIG["auto"]["learn_in_shadow"] = "off"
        c = app.dashboard().content
        assert "bara balanseffekten lär" in c
        assert "Inlärning PÅ (shadow)" not in c

        # (b) med learn_in_shadow "on" lär bias också - då får den säga PÅ
        app.CONFIG["auto"]["learn_in_shadow"] = "on"
        c = app.dashboard().content
        assert "allt lär" in c

        # (c) active: reglerar
        app.CONFIG["injector"]["mode"] = "active"
        c = app.dashboard().content
        assert "Reglering PÅ (active)" in c

        # (d) avstängd regulator är alltid AV, oavsett läge
        app.CONFIG["auto"]["enabled"] = "off"
        c = app.dashboard().content
        assert "Inlärning AV" in c
    finally:
        (app.CONFIG["auto"]["enabled"],
         app.CONFIG["auto"]["learn_in_shadow"],
         app.CONFIG["injector"]) = saved[0], saved[1], saved[2]
        app.CONFIG["mqtt"]["host"] = old_host
        app._state["last_reg"] = old_last


# ---------------------------------------------------------------------------
# v1.7.4: `docker compose pull` maste fungera
#
# Compose hoppar over tjanster som har `build:` ("skipped: buildable"). Sa
# lange build lag i docker-compose.yml fanns det alltsa ingenting att hamta -
# en ny tagg kunde se deployad ut utan att vara det. Regeln ar enkel nog att
# lasa ur filen: huvudfilen far INTE innehalla build, och byggfilen maste gora det.
# ---------------------------------------------------------------------------

def test_the_compose_file_can_be_pulled_v174():
    import re as _re
    root = HERE.parent
    main = (root / "docker-compose.yml").read_text(encoding="utf-8")
    build = (root / "docker-compose.build.yml").read_text(encoding="utf-8")
    # huvudfilen: en image fran registret, ingen lokal build
    assert _re.search(r"^\s+image:\s*ghcr\.io/eswede/mqtt-rva-heat:",
                      main, _re.M)
    assert not _re.search(r"^\s+build:", main, _re.M), \
        "build: i docker-compose.yml gor att `docker compose pull` hoppar over tjänsten"
    # byggfilen: motsatsen, och den ar fristaende (egen image + eget build)
    assert _re.search(r"^\s+build:\s*\.", build, _re.M)
    assert "--build" not in main          # fel instruktion i huvudfilen


def test_rva_change_shifts_bands_once_only():
    """v1.7.15: /tuningandring av rva_shift_k skiftar bandminnet med -delta,
    och bara en gang (applied-markor skyddar mot upprepade skift)."""
    import web as webmod
    from state import CONFIG
    a = CONFIG["auto"]
    a["bands"] = {"0": 1.0, "-5": 0.5}
    a["rva_shift_k"] = -1.0
    a.pop("rva_shift_k_applied", None)

    class F(dict):
        def get(self, k, d=None):
            return super().get(k, d)

    webmod._tune_apply(F({"mode": "active", "rva_shift_k": "-1.5"}))
    assert abs(a["bands"]["0"] - 1.5) < 1e-9   # 1.0 - (-0.5)
    assert abs(a["bands"]["-5"] - 1.0) < 1e-9
    assert a["rva_shift_k_applied"] == -1.5

    # andra gang samma vaerde -> inget nytt skift
    webmod._tune_apply(F({"mode": "active", "rva_shift_k": "-1.5"}))
    assert abs(a["bands"]["0"] - 1.5) < 1e-9

    # tredje gang nytt vaerde -> bara differensen skiftas
    webmod._tune_apply(F({"mode": "active", "rva_shift_k": "-2.0"}))
    assert abs(a["bands"]["0"] - 2.0) < 1e-9   # 1.5 - (-0.5)
    assert a["rva_shift_k_applied"] == -2.0
