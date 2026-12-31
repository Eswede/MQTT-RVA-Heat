"""Webgränssnitt: FastAPI-app, CSS, Jinja-mallar och alla routes."""
import html
import time
import urllib.parse
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from fastapi import FastAPI, Request
from fastapi.responses import (HTMLResponse, RedirectResponse, JSONResponse,
                               FileResponse)
from jinja2 import Environment
from markupsafe import Markup

from state import (CONFIG, _state, _lock, _seen, _NOISE_KEYS, T, log, log_change, _cfg_lock, _mqtt_rebuild, HEARTBEAT_FILE)
from config import ROLES, save_config
from mqtt_bus import _apply_cmd, publish_state
from control import current_ute
from regulator import (esp32_chip, commission_curve, QAC31_HW_MIN_C, QAC31_HW_MAX_C)

# ---------------------------------------------------------------------------
# Webgränssnitt (svenska, LAN-internt; ingen autentisering: aldrig portforw.)
# ---------------------------------------------------------------------------

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

# v0.24: CSRF-vakt. Gränssnittet saknar inloggning (LAN-internt), så en
# webbsida från internet som öppnas i en webbläsare på LAN:et kunde annars
# POSTa till /offset, /setpoint m.fl. och ändra värmen. Webbläsare skickar
# Origin (POST) eller Referer; matchar värden inte Host avvisas begäran.
# Saknas båda (curl, skript) släpps POST igenom; det tillståndsändrande
# GET /geo/set kräver däremot en Referer från den egna sidan.
_UNSAFE_GET = {"/geo/set"}


def same_origin(headers) -> "bool | None":
    """REN FUNKTION: True/False om Origin/Referer matchar Host, None om
    webbläsaren inte skickade någon av dem."""
    host = (headers.get("host") or "").lower()
    src = headers.get("origin") or headers.get("referer") or ""
    if not src:
        return None
    return urllib.parse.urlsplit(src).netloc.lower() == host and bool(host)


async def csrf_guard(request, call_next):
    path = request.url.path
    if request.method == "POST" or path in _UNSAFE_GET:
        ok = same_origin(request.headers)
        if ok is False or (ok is None and path in _UNSAFE_GET):
            log_change("csrf", f"CSRF-vakt: avvisade {request.method} {path}"
                       f" (Origin/Referer {request.headers.get('origin') or request.headers.get('referer')})")
            return HTMLResponse("403: begäran kom inte från MQTT RVA Heats egna "
                                "sidor", status_code=403)
    return await call_next(request)


if hasattr(app, "middleware"):          # teststubben saknar middleware
    app.middleware("http")(csrf_guard)

# v0.20: mobil-först, mörkt tema med guldaccent.
CSS = """
:root{
 --bg:#0f1013;
 --card:rgba(28,31,38,.58);
 --card-soft:rgba(255,255,255,.07);
 --line:rgba(255,255,255,.15);
 --mut:rgba(232,236,246,.64);
 --accent:#7ab8f5;
 --ink:#f3f5fa;
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{
 font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI Variable Text","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
 background:var(--bg);color:var(--ink);margin:0;color-scheme:dark;
 -webkit-font-smoothing:antialiased;-moz-osx-font-smoothing:grayscale;
 letter-spacing:-.006em;
 padding-bottom:calc(78px + env(safe-area-inset-bottom))}
/* v1.2.2: vinterbild som SIDOBAKGRUND (inte sidhuvud). Eget fixed-lager i
   stallet for background-attachment:fixed - iOS behandlar "fixed" som
   "scroll", och da skulle bilden stranas ut over hela den scrollbara
   hojden. Skiktet ligger pa z-index:-1, alltsa bakom allt innehall men
   framfor kroppens egen farg (som annars propagerar till canvas). */
body::before{content:"";position:fixed;inset:0;z-index:-1;pointer-events:none;
background-image:
 linear-gradient(180deg,rgba(15,16,19,.58) 0%,rgba(15,16,19,.78) 45%,
  rgba(15,16,19,.96) 100%),
 url("/static/bg-winter.jpg");
background-position:center top,center top;background-size:cover,cover;
background-repeat:no-repeat,no-repeat}
/* v1.2.5: sidhuvudet ar en egen glasbar. Tidigare lag titeln direkt pa
   bilden utan bakgrund och sag ocentrerad ut. Nu: centrerad, klibbar fast,
   samma genomskinlighet som korten. */
header{position:sticky;top:0;z-index:15;display:flex;justify-content:center;
align-items:center;gap:10px;
padding:calc(12px + env(safe-area-inset-top)) 16px 11px;
background:rgba(15,16,19,.55);border-bottom:1px solid rgba(255,255,255,.08);
-webkit-backdrop-filter:blur(18px) saturate(140%);
backdrop-filter:blur(18px) saturate(140%)}
header h1{font-size:.88em;margin:0;letter-spacing:.2em;text-transform:uppercase;
font-weight:700;color:var(--ink);display:flex;align-items:center;
justify-content:center;gap:9px}
main{max-width:1000px;margin:0 auto;padding:8px 14px 34px}
h2{font-size:.74em;letter-spacing:.16em;text-transform:uppercase;color:var(--mut);
font-weight:600;margin:28px 4px 10px}
/* v1.2.4: falten ar glas - genomskinliga med backdrop-blur, sa vinterbilden
   lyser igenom men texten behaller kontrast. blurren ar det som gor det
   lasbart: den suddar motivet bakom texten i stallet for att morka det. */
.card{background:var(--card);border:1px solid rgba(255,255,255,.10);
border-radius:16px;padding:15px 17px;margin:8px 0;
box-shadow:0 10px 26px rgba(0,0,0,.26);
-webkit-backdrop-filter:blur(18px) saturate(140%);
backdrop-filter:blur(18px) saturate(140%);
display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
.card.col{display:block}
.card.col label{margin:0 0 4px}
.card.col .muted{display:block;margin:0 0 8px;font-size:.85em}
.card.col input,.card.col select{margin:0}
.big{font-size:2em;font-weight:700;font-variant-numeric:tabular-nums;
letter-spacing:-.02em;color:var(--ink)}
.lbl{color:var(--mut);font-size:.95em}
.muted{color:var(--mut)}
.warn{background:rgba(150,48,44,.42);border-color:rgba(255,124,112,.30)}
.ok{background:rgba(40,112,64,.42);border-color:rgba(122,222,154,.24)}
code{background:rgba(255,255,255,.09);color:#e9edf6;padding:2px 6px;border-radius:6px;
font-family:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;font-size:.92em}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
/* v1.2.7: hero anvander VAR egen vinterbild - narmare beskuren, latt
   oskarp och nedtonad - i stallet for en separat vektorillustration.
   Inne/ute star centrerade i tva lika stora halvor med en tunn delare, sa
   panelen blir symmetrisk i stallet for att hanga i vansterkanten. */
.hero{position:relative;border-radius:20px;overflow:hidden;margin:6px 0 12px;
min-height:176px;display:flex;align-items:center;justify-content:center;
border:1px solid rgba(255,255,255,.10);background:rgba(20,22,27,.45);
-webkit-backdrop-filter:blur(18px);backdrop-filter:blur(18px)}
.hero img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;
transform:scale(1.22);filter:blur(1.6px) saturate(1.05) brightness(.72)}
.hero .ov{position:absolute;inset:0;
background:radial-gradient(120% 90% at 50% 0%,rgba(15,16,19,.10) 0%,
 rgba(15,16,19,.45) 58%,rgba(15,16,19,.86) 100%)}
.hero .vals{position:relative;z-index:1;display:flex;align-items:stretch;
justify-content:center;width:100%;padding:22px 12px}
.hero .v{flex:1 1 0;min-width:0;display:flex;flex-direction:column;
align-items:center;justify-content:center;gap:3px;text-align:center}
.hero .v + .v{border-left:1px solid rgba(255,255,255,.16)}
.hero .v .t{font-size:.68em;letter-spacing:.16em;text-transform:uppercase;
color:var(--mut);font-weight:600}
.hero .v .n{font-size:2.5em;font-weight:700;line-height:1.05;
font-variant-numeric:tabular-nums;letter-spacing:-.025em;color:var(--ink)}
.hero .v .n small{font-size:.33em;font-weight:500;color:var(--mut);letter-spacing:0}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:2px 0 4px}
.chip{background:var(--card-soft);border:1px solid rgba(255,255,255,.10);
border-radius:999px;padding:7px 14px;font-size:.83em;color:#e9edf6;
-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px)}
.chip.ok{background:rgba(40,112,64,.46);border-color:rgba(122,222,154,.24)}
.chip.warn{background:rgba(150,48,44,.46);border-color:rgba(255,124,112,.28)}
.dot{width:10px;height:10px;border-radius:50%;display:inline-block;background:var(--mut)}
.dot.ok{background:#57c973}.dot.warn{background:#e05b4d}
.setbtns{display:flex;gap:8px;width:100%}
.setbtns form{flex:1}
.setbtns button{width:100%;margin-top:0;font-size:1.25em;padding:15px 0;border-radius:14px}
.setbtns button.cur{background:var(--accent);color:#17181c}
form{display:inline}
label{display:block;margin:14px 0 6px;font-size:.86em;color:var(--mut);
letter-spacing:.02em;font-weight:500}
input,select{background:rgba(255,255,255,.07);color:var(--ink);
border:1px solid rgba(255,255,255,.16);border-radius:12px;padding:12px 14px;
width:100%;max-width:100%;font-size:16px;font-family:inherit;
transition:border-color .16s ease,box-shadow .16s ease,background .16s ease}
input:focus,select:focus{outline:none;border-color:var(--accent);
background:rgba(255,255,255,.11);box-shadow:0 0 0 3px rgba(122,184,245,.25)}
/* v1.2.5: knapparna ar glas som resten. Accentfarg ar en ACCENT, inte en
   bakgrundsfarg - den anvands bara dar den betyder nagot: valt lage
   (.cur) och .primary. Innan var varje knapp gul, aven de ovalda. */
button{background:rgba(255,255,255,.10);color:var(--ink);
border:1px solid rgba(255,255,255,.16);border-radius:12px;
padding:12px 20px;font-family:inherit;font-size:1em;font-weight:600;
letter-spacing:-.01em;margin-top:10px;cursor:pointer;
transition:background .16s ease,border-color .16s ease,transform .06s ease}
button:hover{background:rgba(255,255,255,.17)}
button:active{transform:translateY(1px)}
button.ghost{background:transparent;border:1px solid var(--line)}
button.primary,.setbtns button.cur{background:var(--accent);color:#17181c;
border-color:transparent;font-weight:650}
table{border-collapse:collapse;width:100%;display:block;overflow-x:auto}
td,th{padding:9px 10px;border-bottom:1px solid rgba(255,255,255,.08);
text-align:left;vertical-align:top;white-space:nowrap}
th{color:var(--mut);font-weight:600;font-size:.76em;text-transform:uppercase;
letter-spacing:.1em}
/* v1.2.4: rollkopplingarna ar ett FORMULAR, inte en tabell. Med
   white-space:nowrap tvingades topic-faltet utanfor skarmkanten och man
   maste dra sidledes for att na det. Stapla i stallet: roll, hjalptext,
   falt - full bredd, ingen horisontell scroll. */
table.roles{display:block;overflow:visible}
table.roles tr{display:block;padding:13px 0;border-bottom:1px solid rgba(255,255,255,.08)}
table.roles tr:first-child{display:none}
table.roles td{display:block;border:0;padding:0 0 7px;white-space:normal}
table.roles td:last-child{padding-bottom:0}
table.roles input{width:100%}
table.wrap td,table.wrap th{white-space:normal;overflow-wrap:anywhere}
/* v1.2.4: topic-listan har fyra kolumner varav en ar ett formulär
   (select + knapp). Pa en telefon blev den bredare an skarmen och man maste
   dra sidledes for att komma at "Anvand". Stapla raderna: topic, varde,
   tid, sedan formularad raden - ingen horisontell scroll. Fran 820 px ar
   det ater en riktig tabell. */
table.topics{display:block;overflow:visible}
table.topics tr{display:block;padding:12px 0;border-bottom:1px solid rgba(255,255,255,.08)}
table.topics tr:first-child{display:none}
table.topics td{display:block;border:0;padding:2px 0;white-space:normal;overflow-wrap:anywhere}
table.topics td:first-child{font-family:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;
font-size:.86em;line-height:1.35;color:var(--ink)}
table.topics td:nth-child(2),table.topics td:nth-child(3){font-size:.84em}
table.topics td:last-child{padding-top:9px}
table.topics td:last-child form{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
table.topics td:last-child select{flex:1 1 52%;width:auto;min-width:0}
table.topics td:last-child button{margin-top:0;flex:0 0 auto;font-size:.92em;padding:10px 16px}
@media(min-width:820px){
 table.topics{display:table;overflow:visible}
 table.topics tr{display:table-row;padding:0}
 table.topics tr:first-child{display:table-row}
 table.topics td,table.topics th{display:table-cell;padding:9px 10px;
  border-bottom:1px solid rgba(255,255,255,.08);white-space:nowrap}
 table.topics td:last-child form{display:inline;flex-wrap:nowrap}
 table.topics td:last-child select{width:100%}
}
nav.bottom{position:fixed;left:0;right:0;bottom:0;z-index:20;
background:rgba(15,16,19,.72);border-top:1px solid rgba(255,255,255,.09);
-webkit-backdrop-filter:blur(20px) saturate(140%);
backdrop-filter:blur(20px) saturate(140%);
display:flex;justify-content:space-around;
padding:6px 0 calc(7px + env(safe-area-inset-bottom))}
nav.bottom a{display:flex;flex-direction:column;align-items:center;gap:3px;
color:var(--mut);font-size:.68em;letter-spacing:.03em;padding:6px 12px;border-radius:12px}
nav.bottom a.act{color:var(--accent)}
nav.bottom svg{width:23px;height:23px}
@media(max-width:600px){
 /* passage i sidled ar alltid ett fel pa en telefon */
 td,th{white-space:normal;overflow-wrap:anywhere}
 /* v1.7.8: backdrop-blur ar den dyraste effekten pa mobil-GPU. Pa sma
    skarmar syns knappt skillnaden - sank blurren dar, hall desktop som den ar */
 .card,header,nav.bottom,.hero{
  -webkit-backdrop-filter:blur(8px) saturate(140%);
  backdrop-filter:blur(8px) saturate(140%)}
 .chip{-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px)}
 .hero img{transform:scale(1.1);filter:blur(1px) saturate(1.05) brightness(.72)}
}
@media(min-width:820px){
 body{padding-bottom:0}
 nav.bottom{position:static;border-top:0;background:transparent;
  justify-content:flex-start;gap:4px;max-width:1000px;margin:0 auto;padding:6px 16px;
  -webkit-backdrop-filter:none;backdrop-filter:none}
 nav.bottom a{flex-direction:row;gap:8px;font-size:.85em}
 main,header{padding-left:16px;padding-right:16px}
}
"""
BASE_T = """<!doctype html><html lang="sv"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0f1013">
<link rel="manifest" href="/static/manifest.webmanifest">
<link rel="icon" href="/static/icon-192.png" type="image/png">
<link rel="apple-touch-icon" href="/static/icon-192.png">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="MQTT RVA Heat">
<title>MQTT RVA Heat</title><style>{{ css }}</style></head><body>
<header><h1>MQTT RVA Heat
<span class="dot {{ 'ok' if mqtt_ok else 'warn' }}" id="d-mqtt"
title="MQTT {{ 'ansluten' if mqtt_ok else 'nere' }}"></span></h1></header>
<main>{{ body }}</main>
<nav class="bottom">
<a href="/" class="{{ 'act' if active=='hem' }}">
 <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
 stroke-linecap="round" stroke-linejoin="round"><path d="M3 11l9-8 9 8v9a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z"/></svg>
 <span>Hem</span></a>
<a href="/tuning" class="{{ 'act' if active=='styrning' }}">
 <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
 stroke-linecap="round"><path d="M4 7h9M19 7h1M4 17h1M11 17h9"/>
 <circle cx="16" cy="7" r="2.2"/><circle cx="8" cy="17" r="2.2"/></svg>
 <span>Styrning</span></a>
<a href="/topics" class="{{ 'act' if active=='topics' }}">
 <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
 stroke-linecap="round"><path d="M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01"/></svg>
 <span>Topics</span></a>
<a href="/setup" class="{{ 'act' if active=='installningar' }}">
 <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
 stroke-linecap="round"><circle cx="12" cy="12" r="3.2"/>
 <path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2 2M16.7 16.7l2 2M18.7 5.3l-2 2M7.3 16.7l-2 2"/></svg>
 <span>Inställningar</span></a>
</nav>
<script src="/static/app.js" defer></script>
</body></html>"""

DASH_T = """
<div class="hero">
 <img src="/static/bg-winter.jpg" alt="Vinterlandskap">
 <div class="ov"></div>
 <div class="vals">
  <div class="v"><span class="t">Innegivare</span>
   <span class="n" id="v-ar">{{ ar }}<small> °C</small></span></div>
  <div class="v"><span class="t">Utomhus</span>
   <span class="n" id="v-ute">{{ ute }}<small> °C</small></span></div>
 </div>
</div>
<div class="chips">
 <span class="chip {{ 'ok' if mqtt_ok else 'warn' }}">MQTT {{ 'ansluten' if mqtt_ok else err }}</span>
 <span class="chip">Läge: {{ mode }}</span>
 <span class="chip {{ 'ok' if auto_on else 'warn' }}">{{ auto_lbl }}</span>
 <span class="chip">Väder: {{ last_weather }}</span>
 {% if weather_stale %}<span class="chip warn">Väderdata för gammal – köldfaktor/sol/prognos = 0</span>{% endif %}
 <span class="chip {{ esp32_cls }}" id="chip-esp32">{{ esp32_lbl }}</span>
</div>

<h2>Vår styrning</h2>
<div class="card"><span>Inject (fejkad utetemp)</span>
<span class="big" id="v-inject">{{ inject }} °C</span></div>
<div class="card"><span>Influence (vår Påverkan)</span>
<span class="big" id="v-influence">{{ influence }} °C</span></div>
<div class="card"><span>Bör-värde (mål rumstemperatur)</span>
<span class="big">{{ bor }} °C</span>
<a href="/tuning">Ändra i Styrning →</a></div>
{{ reg_status }}

<h2>Väder, {{ place }} (Open-Meteo, lat {{lat}} lon {{lon}})</h2>
<div class="card"><span>Ute / Köldfaktor</span><span class="big">{{ w_temp }} / {{ w_kold }} °C</span></div>
<div class="card"><span>Vind / moln / sol</span><span class="muted">{{w_wind}} km/h, {{w_cc}} %, {{w_rad}} W/m²</span></div>
<div class="card"><span>Prognos {{pre_h}} h</span><span class="muted">{{w_ft}} °C (ändring {{w_drop}})</span></div>
<div class="card"><span>Köldfaktor prognos {{pre_h}} h</span><span class="muted">{{w_fk}} °C (ändring {{w_kold_drop}})</span></div>
"""

SETUP_T = """
<h2>Position: var på planeten?</h2>
<div class="card"><span>Valt ställe för väderprognos</span>
 <span class="big">{{ place }}<div class="muted">tidszon {{cfg["location"]["tz"]}} (styr prognos-indexet)</div></span></div>
<form method="get" action="/geo/search">
<label>Sök ort (Open-Meteo geokodning, svenska)</label>
<input name="q" placeholder="t.ex. Borlänge, Säter, Mora...">
<button>Sök</button></form>
<p class="muted">Välj träff i resultatlistan; koordinaterna lagras och styr
väder-APIt. Fine-justera lat/lon nedan till exakt tomt-position för bästa
gårdsprognos (microklimat, höjd över havet).</p>

<h2>MQTT-broker</h2>
<form method="post" action="/setup">
<label>Host</label><input name="host" value="{{cfg['mqtt']['host']}}" placeholder="192.168.1.10">
<label>Port</label><input name="port" value="{{cfg['mqtt']['port']}}">
<label>Användare (frivilligt)</label><input name="user" value="{{cfg['mqtt']['user']}}">
<label>Lösenord (frivilligt)</label><input name="passw" type="password" value="" autocomplete="new-password" placeholder="{{ '(sparat - lämna tomt för oförändrat)' if cfg['mqtt']['pass'] else '' }}">
<label>Topicutforskare (prenumerera på alla topics)</label>
<select name="explorer">
 <option value="on" {{ex1}}>on: listar allt som publiceras under /topics</option>
 <option value="off" {{ex2}}>off: prenumererar bara på rollerna</option>
</select>
<h2>Fine-position väder-API (fylls även i av ort-sökningen ovan)</h2>
<label>Latitud</label><input name="lat" value="{{cfg['location']['lat']}}">
<label>Longitud</label><input name="lon" value="{{cfg['location']['lon']}}">

<p><a href="/topics">Topic-kopplingar (roll → topic-filter) finns nu på
Topics-sidan →</a></p>
<button>Spara</button></form>
<h2>Topics på brokern</h2>
<div class="card"><span>Sedda topics (senaste timmen, minnestabellen)</span>
<span class="big">{{ n_seen }}</span></div>
{% if seen_rows %}
<table class="wrap"><tr><th>Senast sedd topic</th><th>Värde</th></tr>
{% for r in seen_rows %}<tr>
<td>{{r.topic}}<div class="muted">{{r.age}}</div></td>
<td class="muted">{{r.payload}}</td></tr>{% endfor %}
</table>
{% endif %}
<p><a href="/topics">Öppna topicutforskaren: lista allt som publiceras,
sök på namn/värde och koppla en topic direkt till en roll - inga
topic-namn att skriva utantill.</a></p>
<p class="muted">Tips: HA-entiteter som inte redan finns på MQTT (SMHI-ute,
köldfaktorn, Tado) streamas enklast ut med en automation som gör
<code>mqtt.publish</code> vid varje ändring – se README.
Topics som publicerar JSON-objekt (t.ex. wmbus-mätarna) kopplas som
<code>topic|nyckel</code>, t.ex. <code>fjv/kamstrup/values|temp1</code> –
topicutforskaren bryter ut nycklarna automatiskt.</p>
"""

TUNE_T = """
<h2>Rumstemperatur: är/bör</h2>
<div class="card"><span>Är-värde (rumstemperatur)</span><span class="big">{{ ar }} °C</span></div>
<div class="card {{ 'ok' if auto_on else 'warn' }}">
<span>Självlärande reglering {{ 'PÅ' if auto_on else 'AV' }}</span>
<form method="post" action="/auto"><button>{{ 'Stäng av' if auto_on else 'Slå på' }}</button></form></div>
<div class="setbtns">
 <form method="post" action="/setpoint"><input type="hidden" name="v" value="22.5">
  <button class="{{ 'cur' if bor|string == '22.5' }}">22,5°</button></form>
 <form method="post" action="/setpoint"><input type="hidden" name="v" value="23.0">
  <button class="{{ 'cur' if bor|string == '23.0' }}">23,0°</button></form>
 <form method="post" action="/setpoint"><input type="hidden" name="v" value="23.5">
  <button class="{{ 'cur' if bor|string == '23.5' }}">23,5°</button></form>
</div>
<div class="card"><span>Bör-värde (mål rumstemperatur)</span>
<form method="post" action="/setpoint">
<input name="v" type="number" step="0.5" value="{{ bor }}">
<button>Spara</button></form></div>
{{ learn_table }}

<h2>Injektionsparametrar</h2>
<form method="post" action="/tuning">
<div class="card col"><label for="mode">Mode</label>
<select name="mode" id="mode">
 <option value="shadow" {{sel}}>shadow (publicerar, ESP32/digipot av)</option>
 <option value="active" {{sel2}}>active</option></select></div>

<div class="card col"><label for="offset_c">offset_c</label>
<span class="muted">konstant påverkan (rek −10…+10 °C); positiv = energibesparing. Kan även användas för att kompensera RVA:ns egen avläsning: om rad 19 (TAakt) visar ett konstant annat värde än Inject, justera offset_c tills de stämmer överens</span>
<input name="offset_c" id="offset_c" value="{{i['offset_c']}}"></div>

<div class="card col"><label for="pre_gain">pre_gain</label>
<span class="muted">grader Inject per grads prognosändring (rek 0–2); positiv = värmer ikapp köldknäcken</span>
<input name="pre_gain" id="pre_gain" value="{{i['pre_gain']}}"></div>

<div class="card col"><label for="pre_hours">pre_hours</label>
<span class="muted">prognoshorisont i timmar (1-48); husets tidskonstant är ~48 h - testa 12-24</span>
<input name="pre_hours" id="pre_hours" value="{{i['pre_hours']}}"></div>

<div class="card col"><label for="koldfaktor_gain">koldfaktor_gain</label>
<span class="muted">andel av vindavkylningen som fejkad extrakyla (rek 0–1, börja 0.2–0.5); huset förlorar bara ~1,6 kWh/dag extra per m/s vind</span>
<input name="koldfaktor_gain" id="koldfaktor_gain" value="{{i['koldfaktor_gain']}}"></div>

<div class="card col"><label for="solar_gain">solar_gain</label>
<span class="muted">grader fejkad extra värme per 100 W/m² (rek 0–1, börja smått)</span>
<input name="solar_gain" id="solar_gain" value="{{i['solar_gain']}}"></div>

<div class="card col"><label for="hw_min_c">hw_min_c (hårdvara)</label>
<span class="muted">hårdkodat −35 °C (QAC31/RVA; kläms dit automatiskt)</span>
<input name="hw_min_c" id="hw_min_c" value="{{i['hw_min_c']}}"></div>

<div class="card col"><label for="hw_max_c">hw_max_c (hårdvara)</label>
<span class="muted">hårdkodat +20 °C (RVA sommarläge vid ~18 °C inne; kläms dit automatiskt)</span>
<input name="hw_max_c" id="hw_max_c" value="{{i['hw_max_c']}}"></div>

<div class="card col"><label for="rva_s1">RVA kurva (rad 17) = S1</label>
<span class="muted">kurvnummer på rad 17 på RVA:n (t.ex. 11); används av kurvkommissioneringen nedan</span>
<input name="rva_s1" id="rva_s1" value="{{a.get('rva_s1', 13.0)}}"></div>

<div class="card col"><label for="rva_shift_k">RVA rad 64 parallellförskjutning (K)</label>
<span class="muted">värdet som står på rad 64 på RVA:n (−4,5…+4,5 K)</span>
<input name="rva_shift_k" id="rva_shift_k" value="{{a.get('rva_shift_k', 0.0)}}"></div>

<div class="card col"><label for="pub">Publicera Inject/Influence</label>
<select name="pub" id="pub"><option value="on" {{p1}}>on</option>
<option value="off" {{p2}}>off</option></select></div>
<button>Spara</button></form>

<div class="card"><span>Inject (fejkad utetemp)</span>
<span class="big" id="v-inject">{{ inject }} °C</span></div>
<div class="card"><span>Influence (vår Påverkan)</span>
<span class="big" id="v-influence">{{ influence }} °C</span></div>

<h2>Formel</h2>
<p class="muted">Inject = ute + offset + koldfaktor_gain·(köldfaktor − ute, enbart kyliga)
+ solar_gain·sol/100 + pre_gain·(T_prognos(pre_hours) − ute), klippt till [min, max].
Influence = Inject − ute. Nollställda gains ger Inject = ute.</p>
"""


def render(body_t, dash=False, active="hem", **ctx):
    # autoescape=True: MQTT-payloads, topic-namn, söksträngar m.m. escapes
    # automatiskt (trasiga payloads kan inte sönder layouten). Betrodd
    # intern HTML (learn_table/pager/role_opts/diag) skickas
    # in inslagen i Markup(...) av anroparen - se länkarna nedan.
    env = Environment(autoescape=True)
    body = env.from_string(body_t).render(**ctx)
    with _lock:
        mqtt_ok = bool(ctx.get("mqtt_ok", _state["mqtt_connected"]))
    # CSS MASTE vara Markup: <style> ar ett raw-text-element, sa HTML-entiteter
    # avkodas INTE inuti det. Med autoescape=True blev css=CSS till
    #   url(&#34;/static/bg-winter.jpg&#34;)   och   content:&#34;&#34;
    # alltsa ogiltig CSS - webblasaren kastade hela background-image-regeln och
    # genererade aldrig pseudo-elementet. Samma sak gjorde "Segoe UI" till
    # &#34;Segoe UI&#34; i font-family (tyst, foll tillbaka pa system-ui). CSS:en ar
    # en modulkonstant utan anvandarinput, sa Markup ar sakert har.
    return HTMLResponse(env.from_string(BASE_T).render(
        css=Markup(CSS), body=Markup(body), dash=dash, active=active,
        mqtt_ok=mqtt_ok))


def fmt_age(ts):
    if not ts:
        return "-"
    s = int(time.time() - ts)
    return f"{s//60} min" if s < 3600 else f"{s//3600} h"


def topic_diag(spec):
    """Diagnos-HTML for en rollkoppling utan friskt sample: talar om
    om topiken pratar pa busen och om JSON-nyckeln finns. Syns pa
    dashboardens ingangstabell sa fel kopplingar syns direkt."""
    if not spec:
        return ""
    base, _, key = spec.partition("|")
    with _lock:
        seen = _seen.get(base)
        fields = {k: v for k, v in (seen.get("fields") or {}).items()
                  if k not in _NOISE_KEYS} if seen else None
    if not seen:
        return ' <span class="warn">topic aldrig sedd sedan start</span>'
    out = f' <span class="warn">sedd {fmt_age(seen["ts"])} sedan</span>'
    if key and key not in (fields or {}):
        # nycklar/värden kommer från MQTT-payloads: escape:a även om hela
        # diag-blocket wrappas i Markup av anroparen (den stänger escape)
        ks = ", ".join(html.escape(k) for k in list(fields)[:6]) \
            if fields else "inga num. nycklar"
        out += (f' <span class="warn">nyckeln {html.escape(key)} saknas!'
                f' finns: {ks}</span>')
    return out


def ingangar_rows():
    """MQTT-ingångstabellen (roll, värde, senast, topic + diagnos). Visas
    överst på Topics-sidan - det är ett verktyg för att verifiera
    topic-kopplingarna, inte förstasidans jobb."""

    s = _state["samples"]
    rows = []
    for role in ROLES:
        rec = s.get(role)
        spec = CONFIG["topics"][role] or ""
        stale = (not rec) or (time.time() - rec["ts"] > 1800)
        rows.append({
            "role": role,
            "val": f"{rec['value']:.2f}" if rec else "-",
            "age": fmt_age(rec["ts"]) if rec else "-",
            "topic": (rec["topic"] if rec else (spec or "-")),
            "diag": Markup(topic_diag(spec)) if stale else Markup(""),
        })
    return rows


@app.get("/", response_class=HTMLResponse)
def dashboard():
    if not CONFIG["mqtt"]["host"]:
        return RedirectResponse("/setup")
    w = _state["weather"]

    a = CONFIG["auto"]
    rec = _state["samples"].get("indoor_temp_c")
    ar = f"{rec['value']:.1f}" if rec else "-"
    learn_rows = ""
    for bd, v in sorted(((int(k), val) for k, val in a["bands"].items()),
                        reverse=True)[:12]:
        learn_rows += (f"<tr><td>{bd} … {bd + int(a['band_size'])} °C"
                       f" köldfaktor</td><td>{v:+.2f} °C</td></tr>")
    bands_table = ""
    if learn_rows:
        bands_table = ("<h2>Regulatorns minne (inlärd korrigering per"
                       " köldfaktorband)</h2><table><tr><th>Band</th>"
                       "<th>Korrigering</th></tr>"
                       f"{learn_rows}</table>"
                       '<p class="muted">Positiv korrigering = ökat'
                       " värmebehov: Inject sänks med samma belopp"
                       " (högre inject = fejk varmare = mindre värme).</p>")
    reg_status = ""
    commission = ""
    # v1.6.0: kurvkommissionering - de tva RVA-installningarna, raknade ur
    # bandminnet. Malet: nar kurvan ar ratt ska regulatorn bara gasa/bromsa.
    cc = commission_curve(a.get("bands"), a.get("band_size", 5),
                          a.get("rva_s1", 13.0), a.get("rva_shift_k", 0.0),
                          a.get("rva_shift_max_k", 4.5),
                          a.get("rva_s1_min", 2.5), a.get("rva_s1_max", 40.0))
    if cc:
        cc_rows = "".join(
            f"<tr><td>{r['ute_c']:+.0f} \u00b0C</td><td>{r['now_c']:.1f} \u00b0C</td>"
            f"<td>{r['new_c']:.1f} \u00b0C</td><td>{r['delta_k']:+.1f} K</td></tr>"
            for r in cc["tvw_table"])
        head = ("<h2>Kurvkommissionering (RVA:ns egna inställningar)</h2>"
                "<p class=\"muted\">Bandminnet är regulatorns svar på hur mycket "
                "den måste korrigera per köldfaktorband. Är kurvan rätt är svaret "
                "noll — då behövs bara gas och broms. Verktyget räknar om "
                "minnet till RVA:ns egna parametrar. <b>Det rör ingenting</b>; "
                "du ställer själv in värdena på enheten. <b>Ratten ska stå på börvärdet</b> (samma som Mål rumstemperatur).</p>")
        bands_note = (f"<p class=\"muted\">Inlärda band: {cc['n']} st, "
                      f"medelkorrigering {cc['corr_mean']:+.2f} °C, spridning "
                      f"{cc['corr_spread']:.2f} °C, rest {cc['residual_k']:.2f} K "
                      "kring bästa räta linje.</p>")
        if not cc.get("consistent", True) or cc["mode"] not in ("shift", "pair"):
            # v1.7.2: ett minne som inte är en rät linje går inte att
            # kommissionera, och ett tomt minne har inget att kommissionera.
            # Visa då INGET förslag - bara beskedet.
            commission = (head
                          + f"<p class=\"muted\"><b>{cc['hint']}.</b></p>"
                          + bands_note)
        else:
            commission = (head
                    + "<table><tr><th>Rad</th><th>Nu</th><th>Föreslaget</th>"
                    "<th>Ändring</th></tr>"
                    f"<tr><td>17 — kurvlutning</td><td>{cc['s1_current']}</td>"
                    f"<td>{cc['s1_recommended']}</td><td>{cc['s1_change']:+.2f}</td></tr>"
                    f"<tr><td>64 — parallellförskjutning</td>"
                    f"<td>{cc['shift_current_k']:+.1f} K</td>"
                    f"<td>{cc['shift_recommended_k']:+.1f} K</td>"
                    f"<td>{cc['shift_change_k']:+.1f} K</td></tr></table>"
                    f"<p class=\"muted\">{cc['hint']}.</p>"
                    + (f"<table><tr><th>Utetemp</th><th>Framledning nu</th>"
                       f"<th>Efter</th><th>Ändring</th></tr>{cc_rows}</table>"
                       if cc_rows else "")
                    + bands_note
                    + f"<p class=\"muted\">Efter kommissioneringen återstår "
                    f"<b>±{cc['left_for_regulator_k']:.1f} °C</b> för regulatorn "
                    "att gasa och bromsa med"
                    + (" — lutningen är nu i praktiken rätt."
                       if cc["mode"] == "shift"
                       else " — båda raderna behöver justeras.")
                    + "</p>")
    if _state.get("last_reg"):
        lg = _state["last_reg"]
        reg_status = (f'<div class="card"><span>Senaste reglering</span>'
                      f'<span class="muted">fel {lg["err"]} °C'
                      f', korrigering {lg["corr"]} °C (positivt = mer värme),'
                      f' band {lg["band"]}'
                      + (f', effekt {lg["pw"]} kW'
                         if lg.get("pw") is not None else '')
                      + (', tappstopp: regleringen pausad'
                         if lg.get("pw_tap") else '')
                      + '.</span>'
                      + _influence_parts_html()
                      + '</div>') + commission
    else:
        reg_status = commission

    auto_on = (a.get("enabled") == "on")
    # chip-text: shadow-läget styr inget fysiskt - det SKALL synas.
    # v1.7.3: "Inlärning PÅ (shadow)" lovade mer än den höll. Med
    # learn_in_shadow "off" lär bias INGENTING (bias_hold = shadow_freeze),
    # k_upp lär ingenting (kräver mode == active) och bara balanseffekten
    # lär vidare. Etiketten säger nu vad som faktiskt händer.
    learn_in_shadow = str(a.get("learn_in_shadow", "off")) == "on"
    if not auto_on:
        auto_lbl = "Inlärning AV"
    elif CONFIG["injector"]["mode"] == "shadow":
        auto_lbl = ("Inlärning PÅ (shadow: allt lär)" if learn_in_shadow
                    else "Shadow: bara balanseffekten lär")
    else:
        auto_lbl = "Reglering PÅ (active)"

    return render(DASH_T, dash=True, active="hem",
        mqtt_ok=_state["mqtt_connected"],
        host=CONFIG["mqtt"]["host"] or "-",
        place=CONFIG["location"].get("place") or "-",
        err=_state["mqtt_error"] or "inte ansluten",
        mode=CONFIG["injector"]["mode"],
        auto_lbl=auto_lbl,
        last_weather=(f"senast {fmt_age(_state['last_weather_ok'])}"
                      if _state["last_weather_ok"] else "väntar på svar"),
        weather_stale=bool(_state.get("weather_stale")),
        esp32_lbl=esp32_chip(_state.get("esp32") or {}, time.time())[0],
        esp32_cls=esp32_chip(_state.get("esp32") or {}, time.time())[1],
        inject=_state["inject_c"], influence=_state["influence_c"],
        off=CONFIG["injector"]["offset_c"],
        ute=current_ute(),
        lat=CONFIG["location"]["lat"], lon=CONFIG["location"]["lon"],
        w_temp=((w or {}).get("temp_c", "-")),
        w_kold=((w or {}).get("koldfaktor_c", "-")),
        w_wind=((w or {}).get("wind_kmh", "-")),
        w_cc=((w or {}).get("cloud_cover", "-")),
        w_rad=((w or {}).get("solar_wm2", "-")),
        w_ft=((w or {}).get("forecast_temp_c", "-")),
        w_drop=((w or {}).get("forecast_drop_c", "-")),
        w_fk=((w or {}).get("forecast_koldfaktor_c", "-")),
        w_kold_drop=((w or {}).get("koldfaktor_drop_c", "-")),
        pre_h=CONFIG["injector"]["pre_hours"],
        ar=ar, bor=a["setpoint_c"],
        auto_on=auto_on, learn_table=Markup(bands_table),
        reg_status=Markup(reg_status))


# --------------------------------------------------------------- v0.20 webb
# Statiska filer (PWA-manifest, service worker, ikoner, hero- och
# bakgrundsbild). Namnet
# vitlistas: inga sökvägar, inga punkter, kända filändelser -> inget
# path-traversal och inget slumpinnehåll från disken.
_STATIC_DIR = Path(__file__).resolve().parent / "static"
_STATIC_TYPES = {".svg": "image/svg+xml", ".png": "image/png",
                 ".jpg": "image/jpeg",
                 ".js": "text/javascript", ".webmanifest":
                 "application/manifest+json", ".css": "text/css"}


@app.get("/static/{fname}")
def static_file(fname: str):
    p = Path(fname)
    if (p.name != fname or not p.suffix
            or p.suffix.lower() not in _STATIC_TYPES
            or not (_STATIC_DIR / p.name).is_file()):
        return HTMLResponse("finns inte", status_code=404)
    # v1.7.8: browser-cache sa statiska filer inte laddas om varje besok.
    # Bilder/ikoner kan ligga lange; js/sw ska synas snabbt vid uppdatering.
    suffix = p.suffix.lower()
    max_age = 300 if suffix in (".js", ".webmanifest") else 86400
    return FileResponse(_STATIC_DIR / p.name,
                        media_type=_STATIC_TYPES[suffix],
                        headers={"Cache-Control": f"public, max-age={max_age}"})


@app.get("/api/state")
def api_state():
    """Live-värden för app.js tyst pollning (ingen sidomladdning)."""
    rec = _state["samples"].get("indoor_temp_c")
    return JSONResponse({
        "ar": f"{rec['value']:.1f}" if rec else "-",
        "bor": CONFIG["auto"]["setpoint_c"],
        "ute": current_ute(),
        "inject": _state["inject_c"], "influence": _state["influence_c"],
        "mode": CONFIG["injector"]["mode"],
        "mqtt_ok": bool(_state["mqtt_connected"]),
        "last_weather": (f"senast {fmt_age(_state['last_weather_ok'])}"
                         if _state["last_weather_ok"]
                         else "väntar på svar"),
        "weather_stale": bool(_state.get("weather_stale")),
        "weather_age_s": (int(time.time() - (_state["weather"] or {}).get("ts", 0))
                          if _state["weather"] else None),
        # v0.26: ESP32-injektorns status (granskningspunkt #5)
        "esp32": dict(_state.get("esp32") or {}),
        "esp32_age_s": (int(time.time() - _state["esp32"].get("ts", 0))
                        if _state.get("esp32") else None),
        "injector_stale": bool(_state.get("injector_stale")),
    })


@app.get("/setup", response_class=HTMLResponse)
def setup_get():
    with _lock:
        seen = sorted(_seen.items(), key=lambda kv: kv[1]["ts"], reverse=True)
    def _disp(d):
        f = d.get("fields")
        if f:
            f = {k: v for k, v in f.items() if k not in _NOISE_KEYS}
            return " ".join(f"{k}={v}" for k, v in list(f.items())[:5])
        return d["payload"][:40]

    seen_rows = [{"topic": t, "payload": _disp(d),
                  "age": fmt_age(d["ts"])} for t, d in seen[:12]]
    ex = CONFIG["mqtt"].get("explorer", "on")
    return render(SETUP_T, active="installningar", cfg=CONFIG, roles=ROLES,
                  place=CONFIG["location"].get("place") or "inte valt",
                  seen_rows=seen_rows, n_seen=len(seen),
                  ex1="selected" if ex != "off" else "",
                  ex2="selected" if ex == "off" else "")


GEO_T = """
<h2>Ort-sökning: "{{ q }}"</h2>
{% if hits %}
<table><tr><th>Ställe</th><th>Koordinater</th><th></th></tr>
{% for h in hits %}<tr>
<td>{{ h.name }}<div class="muted">{{ h.admin }}, {{ h.country }}</div></td>
<td class="muted">{{ h.lat }}, {{ h.lon }}</td>
<td><a href="/geo/set?lat={{ h.lat }}&lon={{ h.lon }}&tz={{ h.tz }}&name={{ h.name_url }}">Välj</a></td>
</tr>{% endfor %}
</table>
{% else %}
<p class="muted">Inga träffar - prova annan stavning eller sök på närmaste
tätort.</p>{% endif %}
<p><a href="/setup">&laquo; Tillbaka till konfigureringen</a></p>
"""

GEO_URL = ("https://geocoding-api.open-meteo.com/v1/search"
           "?name={q}&count=8&language=sv&format=json")

TOPICS_T = """
<h2>MQTT-ingångar</h2>
<table><tr><th>Roll</th><th>Värde</th><th>Senast</th><th>Topic</th></tr>
{% for r in ing_rows %}<tr><td>{{r.role}}</td><td>{{r.val}}</td>
<td class="muted">{{r.age}}</td><td class="muted">{{r.topic}}{{r.diag}}</td></tr>{% endfor %}
</table>

<h2>MQTT-topics att prenumerera på</h2>
<form method="post" action="/topics/save">
<table class="roles"><tr><th>Roll</th><th>Topic-filter</th></tr>
{% for role, hint in roles.items() %}<tr>
<td>{{role}}<div class="muted">{{hint}}</div></td>
<td><input name="topic_{{role}}" value="{{cfg['topics'][role]}}"
   placeholder="t.ex. homeassistant/sensor/namn/state"></td></tr>
{% endfor %}</table>
<button>Spara</button></form>

<h2>Topics som publiceras på brokern</h2>
<form method="get" action="/topics">
<label>Filtrera (sök i topic-namn eller värde)</label>
<input name="q" value="{{ q }}">
<label><input type="checkbox" name="showall" {{ allsel }}>
Visa även HA-discovery, egna mqtt-rva-heat och systemtopics</label>
<button>Filtrera</button></form>
<p class="muted">{{ n }} rader visas på sidan (av {{ total }} filtrerade;
{{ seen_total }} topics sedda totalt; sortering: senast sedd först).
Retained-meddelanden syns direkt efter anslutning.
JSON-topics (t.ex. wmbus-mätare) listas per nyckel: raden
<code>fjv/kamstrup/values ◆ temp1</code> kopplar rollen till
<code>fjv/kamstrup/values|temp1</code>.</p>
<table class="topics"><tr><th>Topic</th><th>Senaste värde</th><th>Senast</th>
<th>Koppla till roll</th></tr>
{% for r in rows %}
<tr><td>{{r.topic}}</td><td class="muted">{{r.payload}}</td>
<td class="muted">{{r.age}}</td><td>
<form method="post" action="/topics/use">
<input type="hidden" name="topic" value="{{r.assign}}">
<select name="role">{{role_opts}}</select>
<button>Använd</button></form></td></tr>
{% endfor %}
</table>
{{ pager }}
<p><a href="/setup">&laquo; Tillbaka till konfigureringen</a></p>
"""


@app.get("/topics", response_class=HTMLResponse)
def topics(q: str = "", showall: str = "", page: int = 1):
    """Topicutforskare: se allt som publiceras, filtrera, koppla till roll."""
    with _lock:
        items = list(_seen.items())
    items.sort(key=lambda kv: kv[1]["ts"], reverse=True)
    seen_total = len(items)
    if not showall:
        items = [(t, d) for t, d in items if not (
            t.startswith("homeassistant/") and t.endswith("/config"))
            and not t.startswith(T(""))
            and not t.startswith("$")]
    qf = (q or "").strip().lower()
    if qf:
        def _hit(t, d):
            if qf in t.lower() or qf in d["payload"].lower():
                return True
            for k, v in (d.get("fields") or {}).items():
                if qf in k.lower() or qf in str(v).lower():
                    return True   # sök även på JSON-nyckel/värde
            return False
        items = [(t, d) for t, d in items if _hit(t, d)]
    all_rows = []
    for t, d in items:      # ALLA filtrerade topics, ingen 200-topp
        fields = d.get("fields") or {}
        if not showall:    # brus som rssi/battery doljs; "visa alla" tar fram allt
            fields = {k: v for k, v in fields.items()
                      if k not in _NOISE_KEYS}
        if fields:   # JSON-topic: en rad per nyckel = valbara direkt
            for k in sorted(fields):
                all_rows.append({"topic": f"{t} ◆ {k}",
                                 "payload": str(fields[k]),
                                 "age": fmt_age(d["ts"]),
                                 "assign": f"{t}|{k}"})
        else:
            rows_ = {"topic": t, "payload": d["payload"],
                    "age": fmt_age(d["ts"]), "assign": t}
            all_rows.append(rows_)
    PAGE = 250
    n_pages = (len(all_rows) + PAGE - 1) // PAGE
    page = max(1, min(page, n_pages or 1))
    rows = all_rows[(page - 1) * PAGE: page * PAGE]

    def _link(p):
        params = {}
        if q:
            params["q"] = q
        if showall:
            params["showall"] = "1"
        params["page"] = str(p)
        return f'<a href="/topics?{urllib.parse.urlencode(params)}">{p}</a>'

    if n_pages > 1:
        parts = [f"<strong>{p}</strong>" if p == page else _link(p)
                 for p in range(1, n_pages + 1)]
        pager = '<p class="muted">Sida: ' + " ".join(parts) + "</p>"
    else:
        pager = ""
    role_opts = "".join(f'<option value="{r}">{r}</option>' for r in ROLES)
    return render(TOPICS_T, active="topics", rows=rows, q=q or "",
                  ing_rows=ingangar_rows(), cfg=CONFIG, roles=ROLES,
                  role_opts=Markup(role_opts),
                  allsel="checked" if showall else "",
                  n=len(rows), total=len(all_rows),
                  seen_total=seen_total, pager=Markup(pager))


@app.post("/topics/use")
async def topics_use(request: Request):
    """Koppla en sedd topic till en roll (från topicutforskaren)."""
    f = await request.form()
    role, topic = f.get("role", ""), f.get("topic", "").strip()
    if role in ROLES and topic:
        with _cfg_lock:
            CONFIG["topics"][role] = topic
            save_config(CONFIG)
        _mqtt_rebuild.set()  # prenumerera om med den nya rollkopplingen
        log(f"rollkoppling: {role} <- {topic}")
    return RedirectResponse("/topics", status_code=303)


@app.post("/topics/save")
async def topics_save(request: Request):
    """Spara roll->topic-kopplingarna från Topics-sidan (eget formulär,
    så att /setup inte behöver innehålla topic-fälten)."""
    f = await request.form()
    with _cfg_lock:
        old = dict(CONFIG["topics"])
        for role in ROLES:
            key = f"topic_{role}"
            if key in f:
                CONFIG["topics"][role] = f.get(key, "").strip()
        changed = CONFIG["topics"] != old
        if changed:
            save_config(CONFIG)
    if changed:
        _mqtt_rebuild.set()   # nya rollkopplingar: prenumerera om NU
    return RedirectResponse("/topics", status_code=303)


@app.get("/geo/search", response_class=HTMLResponse)
def geo_search(q: str = ""):
    """Slå upp ort via Open-Meteos geokodnings-API, serversidat (ingen JS)."""
    q = (q or "").strip()
    if len(q) < 2:
        return RedirectResponse("/setup")
    try:
        r = requests.get(GEO_URL.format(q=urllib.parse.quote(q)), timeout=20)
        r.raise_for_status()
        results = r.json().get("results") or []
    except Exception:
        results = []
    hits = [{"name": g["name"],
             "admin": g.get("admin1") or "",
             "country": g.get("country") or "",
             "lat": round(g["latitude"], 4),
             "lon": round(g["longitude"], 4),
             "tz": g.get("timezone") or "",
             "name_url": urllib.parse.quote(g["name"])}
            for g in results]
    return render(GEO_T, active="installningar", q=q, hits=hits)


@app.get("/geo/set")
def geo_set(lat: float = 0.0, lon: float = 0.0, tz: str = "", name: str = ""):
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        with _cfg_lock:
            CONFIG["location"]["lat"] = lat
            CONFIG["location"]["lon"] = lon
            CONFIG["location"]["place"] = name or f"{lat}, {lon}"
            # tidszonen styr både Open-Meteos tidsstämplar och _now_label:
            # index i prognosserien blir rätt oavsett containerns TZ
            tz = (tz or "").strip()
            if tz:
                try:
                    ZoneInfo(tz)   # ogiltig tidszon förkastas tyst
                    CONFIG["location"]["tz"] = tz
                except Exception:
                    pass
            save_config(CONFIG)
    return RedirectResponse("/setup", status_code=303)


def _form_to_config_ports(f):
    """v0.24: lösenordet visas inte längre i formuläret. Tomt fält med
    samma användare = behåll lösenordet; tom användare = inget lösenord."""
    user = f.get("user", "").strip()
    passw = f.get("passw", "")
    if not passw and user and user == CONFIG["mqtt"]["user"]:
        passw = CONFIG["mqtt"]["pass"]
    if not user:
        passw = ""
    mqtt_changed = any([
        f.get("host", "") != CONFIG["mqtt"]["host"],
        f.get("port", str(CONFIG["mqtt"]["port"])) != str(CONFIG["mqtt"]["port"]),
        user != CONFIG["mqtt"]["user"],
        passw != CONFIG["mqtt"]["pass"]])
    CONFIG["mqtt"].update({"host": f.get("host", "").strip(),
                           "port": int(f.get("port") or 1883),
                           "user": user,
                           "pass": passw})
    return mqtt_changed


@app.post("/setup")
async def setup_post(request: Request):
    global CONFIG
    f = await request.form()
    with _cfg_lock:
        mqtt_changed = _setup_apply(f)
    if mqtt_changed:
        _mqtt_rebuild.set()
    return RedirectResponse("/", status_code=303)


def _setup_apply(f) -> bool:
    """/setup-formuläret till CONFIG (anropas under _cfg_lock)."""
    mqtt_changed = _form_to_config_ports(f)
    ex = "off" if f.get("explorer") == "off" else "on"
    if ex != CONFIG["mqtt"].get("explorer", "on"):
        CONFIG["mqtt"]["explorer"] = ex
        mqtt_changed = True
    try:
        CONFIG["location"]["lat"] = float(f.get("lat"))
        CONFIG["location"]["lon"] = float(f.get("lon"))
    except (TypeError, ValueError):
        pass  # ogiltig position ignoreras, konfig behålls
    old_topics = dict(CONFIG["topics"])
    for role in ROLES:
        key = f"topic_{role}"
        if key in f:   # bara när fältet finns med (topic-formuläret bor nu på /topics)
            CONFIG["topics"][role] = f.get(key, "").strip()
    if CONFIG["topics"] != old_topics:
        mqtt_changed = True   # nya rollkopplingar: prenumerera om NU
    save_config(CONFIG)
    return mqtt_changed


def bands_and_status():
    """Styrning-sidans regulator-block: bands-minnet + senaste reglersvar."""
    a = CONFIG["auto"]
    rows_html = ""
    for bd, v in sorted(((int(k), val) for k, val in a["bands"].items()),
                        reverse=True)[:12]:
        rows_html += (f"<tr><td>{bd} … {bd + int(a['band_size'])} °C"
                      f" köldfaktor</td><td>{v:+.2f} °C</td></tr>")
    out = ""
    if rows_html:
        out += ("<h2>Regulatorns minne (inlärd korrigering per"
                " köldfaktorband)</h2><table><tr><th>Band</th>"
                "<th>Korrigering</th></tr>"
                f"{rows_html}</table>"
                '<p class="muted">Positiv korrigering = ökat värmebehov:'
                " Inject sänks med samma belopp (högre inject = fejk"
                " varmare = mindre värme).</p>")
    if _state.get("last_reg"):
        lg = _state["last_reg"]
        out += (f'<p class="muted">Senaste reglering: fel {lg["err"]} °C'
                f', korrigering {lg["corr"]} °C (positivt = mer värme),'
                f' band {lg["band"]}'
                + (f', effekt {lg["pw"]} kW' if lg.get("pw") is not None
                   else '')
                + (', tappstopp: regleringen pausad' if lg.get("pw_tap")
                   else '')
                + (f', kamin/sol-episod: backar {lg["kamin_corr"]} °C'
                   if lg.get("kamin_corr") else '')
                + (f', auktoritet ±{a.get("max_correction_c", 3.0)} °C'
                   f' (≈ ±{round(float(a.get("max_correction_c", 3.0)) * 0.75 * 1.30, 1)}'
                   ' °C framledning)')
                + '.</p>')
    return out


def _influence_parts_html():
    """v1.6.1: dela upp influence i sina bestandsdelar.

    Influence ar INTE regulatorns korrigering. Den ar summan av offset, vind,
    sol, prognos och -corr, och det gar inte att se av siffran ensam om en
    stor influence ar vinden eller regulatorn. Matt 8-13/12: |influence| var
    over 3 K 41 % av tiden och nadde 8,1 K - men corr var klippt vid 3.
    """
    parts = _state.get("inject_parts")
    if not parts:
        return ""
    try:
        corr = float((_state.get("last_reg") or {}).get("corr") or 0.0)
    except (TypeError, ValueError):
        corr = 0.0
    bits = []
    for key, lbl in (("offset", "offset"), ("vind", "vind"),
                     ("sol", "sol"), ("prognos", "prognos")):
        try:
            v = float(parts.get(key) or 0.0)
        except (TypeError, ValueError):
            v = 0.0
        if abs(v) >= 0.05:
            bits.append(f"{lbl} {v:+.2f}")
    if abs(corr) >= 0.05:
        bits.append(f"regulator {(-corr):+.2f}")
    if not bits:
        return '<span class="muted">influence = 0 (ingen term aktiv)</span>'
    return ('<span class="muted">influence = '
            + " + ".join(bits).replace("+ -", "&minus; ")
            + f" = {(_state.get('influence_c') or 0.0):+.2f} °C</span>")


@app.get("/tuning", response_class=HTMLResponse)
def tune_get():
    i = CONFIG["injector"]
    a = CONFIG["auto"]
    rec = _state["samples"].get("indoor_temp_c")
    ar = f"{rec['value']:.1f}" if rec else "-"
    return render(TUNE_T, active="styrning", i=i, a=a,
                  ar=ar, bor=a["setpoint_c"],
                  auto_on=(a.get("enabled") == "on"),
                  learn_table=Markup(bands_and_status()),
                  inject=_state["inject_c"], influence=_state["influence_c"],
                  sel="selected" if i["mode"] == "shadow" else "",
                  sel2="selected" if i["mode"] == "active" else "",
                  p1="selected" if CONFIG["publish"]["inject"] == "on" else "",
                  p2="selected" if CONFIG["publish"]["inject"] == "off" else "")


@app.post("/tuning")
async def tune_post(request: Request):
    global CONFIG
    f = await request.form()
    with _cfg_lock:
        _tune_apply(f)
    return RedirectResponse("/tuning", status_code=303)


def _tune_apply(f) -> None:
    """/tuning-formuläret till CONFIG (anropas under _cfg_lock)."""
    i = CONFIG["injector"]
    new_mode = "active" if f.get("mode") == "active" else "shadow"
    if i.get("mode") != new_mode:
        log_change("mode", f"/tuning: mode {i.get('mode')} -> {new_mode}")
    i["mode"] = new_mode
    # v1.0: gains kläms till rekommenderade/säkra intervall (se /tuning-hjälp)
    for k, lo, hi in (("offset_c", -10.0, 10.0),        # konstant påverkan, °C
                      ("pre_gain", 0.0, 2.0),           # °C inject per °C prognosändring
                      ("koldfaktor_gain", 0.0, 1.0),    # andel vindkyla som fejkad kyla
                      ("solar_gain", 0.0, 1.0)):        # °C fejkad värme per 100 W/m²
        try:
            newv = max(lo, min(hi, float(f.get(k) or 0)))
        except ValueError:
            continue
        if abs(float(i.get(k) or 0) - newv) > 1e-9:
            log_change(f"gain:{k}", f"/tuning: {k} {i.get(k)} -> {newv}")
        i[k] = newv
    # v1.0: hw-gränserna är hårdkodade till QAC31-området (RVA sommarläge
    # vid ~18 C inne) - formulärvärden kläms dit, inte sparas rå.
    for k, lo, hi, dflt in (("hw_min_c", QAC31_HW_MIN_C, QAC31_HW_MAX_C - 1, QAC31_HW_MIN_C),
                            ("hw_max_c", QAC31_HW_MIN_C + 1, QAC31_HW_MAX_C, QAC31_HW_MAX_C)):
        try:
            newv = max(lo, min(hi, float(f.get(k) or dflt)))
        except ValueError:
            newv = dflt
        if abs(float(i.get(k) or 0) - newv) > 1e-9:
            log_change(f"hw:{k}", f"/tuning: {k} {i.get(k)} -> {newv} (klämd till QAC31-område)")
        i[k] = newv
    old_ph = i.get("pre_hours", 6)
    try:
        i["pre_hours"] = max(1, min(48, int(f.get("pre_hours") or 6)))
    except ValueError:
        pass
    if i["pre_hours"] != old_ph:
        _mqtt_rebuild.set()   # oppublicera discovery: ny horisont i namnen
    ra = CONFIG["auto"]
    for k, lo, hi in (("rva_s1", 2.5, 40.0), ("rva_shift_k", -4.5, 4.5)):
        try:
            v = max(lo, min(hi, float(f.get(k) or 0)))
        except ValueError:
            continue
        old_v = ra.get(k)
        if old_v is None or abs(float(old_v) - v) <= 1e-9:
            ra[k] = v
            continue
        # v1.7.15: nar RVA:ns egna vaerde aendras ska bandminnet folja med,
        # sa att inlningen fortsatter utan att borja om. Skydd: vi sparar
        # vad som faktiskt applicerats (rva_*_applied) sa flera aendringar i rad
        # bara skiftar differensen, aldrig hela vaerdet igen.
        applied = ra.get(k + "_applied")
        if applied is not None and abs(float(applied) - float(old_v)) > 1e-9:
            log_change(f"rva:{k}", f"/tuning: {k} {old_v} -> {v} men applied={applied} (hoppar bandskift)")
        else:
            delta = v - float(old_v)
            bands = ra.get("bands") or {}
            if k == "rva_shift_k":
                for bk in list(bands.keys()):
                    try:
                        bands[bk] = float(bands[bk]) - delta
                    except (TypeError, ValueError):
                        pass
                log_change(f"rva:{k}", f"/tuning: {k} {old_v} -> {v}, bandminne skiftat {-delta:+.2f} K")
            else:
                # lutning: skala minnet proportionellt (S1 aendras => korrigering skalar)
                ratio = v / float(old_v) if float(old_v) else 1.0
                for bk in list(bands.keys()):
                    try:
                        bands[bk] = float(bands[bk]) * ratio
                    except (TypeError, ValueError):
                        pass
                log_change(f"rva:{k}", f"/tuning: {k} {old_v} -> {v}, bandminne skalat x{ratio:.3f}")
            ra["bands"] = bands
            ra[k + "_applied"] = v
        ra[k] = v
    CONFIG["publish"]["inject"] = "off" if f.get("pub") == "off" else "on"
    save_config(CONFIG)


@app.post("/offset")
async def offset_post(request: Request):
    """Snabbjustering av Påverkan från dashboarden (samma som HA-slidern).
    v0.24: samma väg som MQTT-kommandot (lås, sparning, publicering)."""
    f = await request.form()
    try:
        v = round(float(f.get("v")), 2)
        if -30 <= v <= 30:
            with _cfg_lock:
                changed = _apply_cmd("offset", str(v))
                if changed:
                    save_config(CONFIG)
            if changed:
                publish_state()
    except (TypeError, ValueError):
        pass  # ogiltig inmatning ignoreras, värdet behålls
    return RedirectResponse("/", status_code=303)


@app.post("/setpoint")
async def setpoint_post(request: Request):
    """Bör-värde (mål rumstemperatur) från dashboarden.
    v0.24: samma väg som cmd/setpoint - settle-klockan startas och ett
    aktivt schema rensas (manuellt vinner), precis som från HA."""
    f = await request.form()
    try:
        v = round(float(f.get("v")), 1)
        if 5 <= v <= 30:
            with _cfg_lock:
                changed = _apply_cmd("setpoint", str(v))
                if changed:
                    save_config(CONFIG)
            publish_state()
            log(f"börvärde = {v} C (webben)")
    except (TypeError, ValueError):
        pass
    return RedirectResponse("/tuning", status_code=303)


@app.post("/auto")
async def auto_post():
    """Slå på/av självlärande rumsreglering."""
    with _cfg_lock:
        CONFIG["auto"]["enabled"] = (
            "off" if CONFIG["auto"].get("enabled") == "on" else "on")
        save_config(CONFIG)
    log(f"självlärande reglering: {CONFIG['auto']['enabled'].upper()}")
    return RedirectResponse("/tuning", status_code=303)


@app.get("/healthz")
def healthz():
    age = None
    if HEARTBEAT_FILE.exists():
        age = time.time() - HEARTBEAT_FILE.stat().st_mtime
    if age is None or age > 600:
        return HTMLResponse("stale", status_code=503)
    return HTMLResponse("ok")


