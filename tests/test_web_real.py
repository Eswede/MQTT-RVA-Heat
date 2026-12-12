#!/usr/bin/env python3
"""v0.25: webbtester mot riktig FastAPI + TestClient.

Hoppar över hela filen om fastapi/httpx saknas (lokalt utan dev-krav);
i CI installeras requirements.txt + requirements-dev.txt, sa testen kors.

Tacker: CSRF-vakt (403 vid fel Origin, 303 vid egen), /geo/set utan
Referer = 403, huvudsidor 200, MQTT-losenordet las inte ut i /setup-HTML.
"""

import os
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ["MQTT_RVA_HEAT_DATA"] = tempfile.mkdtemp(prefix="mqtt-rva-heat-webtest-")

try:
    from fastapi.testclient import TestClient  # riktig fastapi + httpx behovs
    import httpx  # noqa: F401
except Exception:
    # Tva helt olika orsaker, samma symptom - behandla dem olika.
    #  a) fastapi/httpx aer inte installerade -> hoppa over, det aer rimligt
    #  b) nagon annan testmodul har lagt en STUBB i sys.modules (test_regulator
    #     gor det vid import, for att app.py ska ga att importera utan ramverk)
    #     -> da aer filen aldrig korbar i samma pytest-process, och en tyst
    #     skip skulle dolt hela filen. Sag det rakt ut i stallet.
    # En stubbad modul har ingen __file__; en riktig har det.
    _fa = sys.modules.get("fastapi")
    _shadowed = _fa is not None and getattr(_fa, "__file__", None) is None
    pytest.skip(
        "fastapi aer stubbad av test_regulator.py - kor den haer filen i en"
        " egen pytest-process: pytest tests/test_web_real.py -q"
        if _shadowed else
        "riktig fastapi/httpx saknas (installera requirements-dev.txt)",
        allow_module_level=True)

import app as appmod

HOST = "http://testserver"


@pytest.fixture(scope="module")
def client():
    appmod.CONFIG["mqtt"]["host"] = "localhost"   # annars redirectar / till /setup
    return TestClient(appmod.app)


def test_post_offset_evil_origin_403_and_unchanged(client):
    before = appmod.CONFIG["injector"]["offset_c"]
    r = client.post("/offset", data={"v": "5"},
                    headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert appmod.CONFIG["injector"]["offset_c"] == before


def test_post_offset_own_origin_303(client):
    r = client.post("/offset", data={"v": "1.5"}, headers={"Origin": HOST},
                    follow_redirects=False)
    assert r.status_code == 303
    assert appmod.CONFIG["injector"]["offset_c"] == 1.5


def test_geo_set_without_referer_403(client):
    r = client.get("/geo/set", params={"lat": "59.3", "lon": "18.0"})
    assert r.status_code == 403


def test_geo_set_with_own_referer_not_403(client):
    r = client.get("/geo/set", params={"lat": "59.3", "lon": "18.0"},
                   headers={"Referer": HOST + "/setup"})
    assert r.status_code != 403


def test_pages_200(client):
    for p in ["/", "/setup", "/tuning", "/api/state"]:
        r = client.get(p)
        assert r.status_code == 200, p


def test_setup_html_hides_mqtt_password(client):
    appmod.CONFIG["mqtt"]["pass"] = "hemligt-losen-123"
    r = client.get("/setup")
    assert r.status_code == 200
    assert "hemligt-losen-123" not in r.text


def test_static_winter_background_v122(client):
    """v1.2.2: bakgrundsbilden serveras som image/jpeg.

    .jpg var inte vitlistad i _STATIC_TYPES innan dess, sa /static/ gav 404
    for bilden - CSS:en hade pekat pa en fil som aldrig kom fram.
    """
    r = client.get("/static/bg-winter.jpg")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert len(r.content) > 50_000


def test_winter_background_is_background_not_header(client):
    """Bilden ska inte ligga som <img> i markup pa nagon sida.

    jinja escapar citattecknen i CSS:en (autoescape), sa bada formerna
    maste kontrolleras - annars gar testet igenom av bara farten.
    """
    variants = ('"/static/bg-winter.jpg"', "&#34;/static/bg-winter.jpg&#34;")
    # v1.2.7: bilden ar ocksa hero pa Hem - dar ar den en innehallsbild, inte
    # en sidobakgrund. Pa alla andra sidor ska den bara finnas i CSS:en.
    for p in ["/", "/setup", "/tuning"]:
        html = client.get(p).text
        found = any(("<img src=" + v) in html for v in variants)
        assert found == (p == "/"), p
        assert "/static/bg-winter.jpg" in html, p
    assert "body::before" in client.get("/").text


def test_css_has_no_html_entities(client):
    """v1.2.2: <style> är raw text — escapad CSS är tyst trasig CSS.

    autoescape gjorde `url("/static/bg-winter.jpg")` till
    `url(&#34;/static/bg-winter.jpg&#34;)` och `content:""` till `content:&#34;&#34;`.
    Webbläsaren kastade då både bakgrundsregeln och pseudo-elementet, och
    bilden syntes aldrig. Ingen logg, ingen 404 — bara tomt.
    """
    html = client.get("/").text
    style = html[html.find("<style>"):html.find("</style>")]
    assert "&#" not in style
    assert 'url("/static/bg-winter.jpg")' in style
    assert 'content:""' in style
    assert '"Segoe UI"' in style
