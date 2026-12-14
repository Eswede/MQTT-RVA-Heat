"""MQTT RVA Heat v0.26: regulator.py - RENA, testbara funktioner (ingen MQTT/DB/webb).

Flyttade hit från app.py vid uppdelningen (granskningspunkt #9):
  väder/interpolation, ESP32-status (parse/stale/chip), inject-beräkning,
  koldfaktorband, eco-schema (next_target/k_upp), auto_regulate, apply_regulation,
  prune_seen (topicutforskaren).

app.py importerar dessa (`from regulator import ...`), så både app.* och
testerna fortsätter fungera oförändrade. Enda skillnaden: compute_inject
kräver explicit p här; app.py har en wrapper som defaultar till CONFIG.
"""

import json
import math
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def prune_seen(seen, now, window_s):
    """REN FUNKTION (v0.26, granskningspunkt #8): gallra topics som inte setts
    inom f\u00f6nstret window_s. window_s <= 0 = avst\u00e4ngd (beh\u00e5ll alla).
    Returnerar antal borttagna."""
    w = float(window_s or 0)
    if w <= 0:
        return 0
    old = [t for t, d in seen.items() if now - float(d.get("ts") or 0) > w]
    for t in old:
        seen.pop(t, None)
    return len(old)


def interp_weather_temp(w, now):
    """REN FUNKTION (v0.24): Open-Meteos timtemperatur linjärt interpolerad
    till 'now' ur w["temp_points"] [(epoch, C), ...]. Utan punkter (äldre
    väder-dict) eller utanför intervallet: timmens värde w["temp_c"]."""
    pts = w.get("temp_points") or []
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if t0 <= now <= t1 and t1 > t0 and v0 is not None and v1 is not None:
            return round(v0 + (v1 - v0) * (now - t0) / (t1 - t0), 2)
    return w.get("temp_c")


def fresh_weather(w, now, max_age_s):
    """REN FUNKTION (v0.25): väder-dict om färsk, annars {} så att
    köldfaktor-/sol-/prognostermerna blir 0 i compute_inject."""
    if w and now - float(w.get("ts") or 0) <= float(max_age_s):
        return w
    return {}


def parse_esp32_status(payload):
    """REN FUNKTION (v0.26): tolka mqtt-rva-heat/esp32/status-JSON från
    ESP32-injektorn. Returnerar dict med kända fält, eller None vid
    ogiltig payload. Okända/extra fält ignoreras."""
    try:
        d = json.loads(payload.decode("utf-8")
                       if isinstance(payload, (bytes, bytearray)) else payload)
    except Exception:
        return None
    if not isinstance(d, dict):
        return None
    out = {}
    if isinstance(d.get("relay"), bool):
        out["relay"] = d["relay"]
    for k in ("temp_applied_c", "r_target_ohm", "r_code_ohm", "r_ab", "r_w",
              "rssi", "uptime_s"):
        v = d.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = v
    for k in ("code", "seq_seen"):
        v = d.get(k)
        if isinstance(v, int) and not isinstance(v, bool):
            out[k] = v
    if isinstance(d.get("reason"), str):
        out["reason"] = d["reason"]
    if isinstance(d.get("ntp"), bool):
        out["ntp"] = d["ntp"]
    return out


ESP32_STATUS_MAX_AGE_S = 150.0   # ESP32 publicerar status var 30:e sekund


def injector_stale(esp32, now, max_age_s=ESP32_STATUS_MAX_AGE_S):
    """REN FUNKTION (v0.26): True om ESP32-injektorn inte går att lita på
    just nu -> regulatorn ska frysa bias-inlärningen (granskningspunkt #5).
    Ingen status mottagen alls (ts saknas) = ingen injector i drift = False.
    Annars: status äldre än max_age_s, eller LWT är "offline"."""
    if not esp32:
        return False
    ts = float(esp32.get("ts") or 0)
    if ts <= 0:
        return False
    if now - ts > float(max_age_s):
        return True
    return esp32.get("lwt") == "offline"


def esp32_chip(esp32, now, max_age_s=ESP32_STATUS_MAX_AGE_S):
    """REN FUNKTION (v0.26): (label, css-klass) för dashboard-chippen.
    Ingen status alls -> neutral '-'. Annars PÅ/AV + senaste värde,
    eller offline/stale."""
    if not esp32 or not esp32.get("ts"):
        return "ESP32: -", ""
    if injector_stale(esp32, now, max_age_s):
        return ("ESP32: offline/stale"
                + (f" ({esp32.get('lwt')})" if esp32.get("lwt") else ""), "warn")
    if esp32.get("relay"):
        t = esp32.get("temp_applied_c")
        c = esp32.get("code")
        return (f"ESP32: PÅ {t:.1f} °C"
                + (f" kod {c}" if c is not None else ""), "ok")
    r = esp32.get("reason") or "AV"
    return f"ESP32: AV ({r})", "warn"


# v1.0: QAC31-givarens HÅRDKODADE område (RVA går i sommarläge vid ~18 C inne,
# så högre fejkat ute-varde är meningslöst). ESP32 klipper samma i firmwaren.
QAC31_HW_MIN_C = -35.0
QAC31_HW_MAX_C = 20.0


def clip_inject(v, p):
    """Klipp till skärningen av [min_inject_c, max_inject_c] och det
    hårdkodade hårdvaruområdet QAC31_HW_MIN_C..QAC31_HW_MAX_C (v1.0),
    med två decimaler. Configs hw_min_c/hw_max_c ignoreras/kläms in i detta."""
    lo = max(float(p["min_inject_c"]), QAC31_HW_MIN_C)
    hi = min(float(p["max_inject_c"]), QAC31_HW_MAX_C)
    return round(max(lo, min(hi, v)), 2)


def compute_inject(ute, w=None, p=None):
    """Inject = ute + offset + koldfaktorterm + solterm + prognosterm, klippt.
    Tunn wrapper runt compute_inject_parts som bara ger de tva forsta vardena
    (bakåtkompatibelt for alla anropare och tester)."""
    inject, influence, _parts = compute_inject_parts(ute, w, p)
    return inject, influence


def compute_inject_parts(ute, w=None, p=None):
    """
    REN FUNKTION (testbar utan MQTT/DB): Inject = ute + offset +
    koldfaktorterm + solterm + prognosterm, klippt. Returnerar aven
    (inject, influence, delar) dar delar ar varje terms bidrag.
      ute: verklig utetemp (None => None, None, None)
      w:   väder-dict (koldfaktor_c, solar_wm2, forecast_drop_c)
      p:   injector-config (offset_c, *_gain, min/max)
    Med default (alla gains = 0, offset = 0) blir Inject = ute, dvs
    Influence = 0: man ser tydligt vad man gör när man vrider på parametrarna.
    OBS tecknet: HÖGRE inject = fejkad VARMARE ute = MINDRE värme till huset.
    """
    if ute is None:
        return None, None, None
    w = w or {}
    if p is None:
        raise ValueError("compute_inject kraver p her; app.py-wrappen setter default")
    parts = {"offset": float(p["offset_c"]), "vind": 0.0, "sol": 0.0,
             "prognos": 0.0}
    inject = float(p["offset_c"])

    # v0.24: vindtillägget är OM-köldfaktorn minus OM:s EGEN temperatur
    # (ren vindeffekt), lagd på den lokala ute-tempen. Att jämföra OM-
    # köldfaktorn med den lokala givaren blandade in skillnaden givare/
    # modellcell som "vind". Äldre väder-dict utan temp_c: gamla beteendet.
    kold = w.get("koldfaktor_c")
    if kold is not None:
        ref = w.get("temp_c")
        wind = kold - (ref if ref is not None else ute)
        if wind < 0:
            parts["vind"] = float(p["koldfaktor_gain"]) * wind  # kyliga halvan
            inject += parts["vind"]

    rad = w.get("solar_wm2") or 0.0
    parts["sol"] = float(p["solar_gain"]) * rad / 100.0
    inject += parts["sol"]

    drop = w.get("forecast_drop_c")
    if drop is not None:
        parts["prognos"] = float(p["pre_gain"]) * drop  # kallare fram = mer värme nu
        inject += parts["prognos"]

    inject += ute
    inject = clip_inject(inject, p)
    # delposterna ar det man INTE ser i influence: influence = offset + vind +
    # sol + prognos - corr. Utan uppdelningen ar det omojligt att veta om en
    # stor influence ar vinden eller regulatorn (v1.6.1).
    parts = {k: round(v, 2) for k, v in parts.items()}
    parts["bas"] = round(inject, 2)
    return inject, round(inject - ute, 2), parts


def _band_key(x):
    """Bandnyckel sa den matchar hur minnet skrivs (str(int(band)))."""
    x = float(x)
    return str(int(x)) if abs(x - round(x)) < 1e-9 else str(round(x, 3))


def _band_value(bands, key):
    try:
        return float((bands or {}).get(key, 0.0))
    except (TypeError, ValueError):
        return 0.0


def commission_curve(bands, band_size=5, s1=13.0, shift_k=0.0,
                     max_shift_k=4.5, s1_min=2.5, s1_max=40.0,
                     min_bands=3, room_c=21.5):
    """Raknar fram RVA:ns tva kurvinstallningar ur bandminnet (v1.6.0).

    IDEN. Bandminnet ar regulatorns svar pa "hur mycket maste jag korrigera i
    det har bandet for att rummet ska ligga ratt?". Ar kurvan ratt ar svaret
    noll i alla band - da behover regulatorn bara gasa och bromsa lite. Ar
    svaret inte noll ska det inte bo i regulatorn, det ska bo i RVA:ns egna
    parametrar:

      rad 64  parallellforskjutning, -4,5..+4,5 K   (manualen 4.14)
      rad 60  lutning S1, 2,5..40,0                (manualen 3.15)

    Observera att vi BARA kan flytta kurvan parallellt via QAC31-emuleringen.
    Lutningen sitter i rad 60 och maste stallas pa enheten.

    MATEMATIKEN. Vi matar RVA:n en fejkad utetemperatur och korrigerar med
    corr (K). Genom TAgem-blenden (rad 70 = 1 => 3/4 TAakt + 1/4 TAged):

      TVw_var = 20 + S*(20 - TAgem) + 0,75*S*corr ,   S = S1/10

    RVA:ns egna parametrar ger:

      TVw_rva = 20 + P + S'*(20 - TAgem)

    Om corr beror linjart pa kurvdrivaren, corr = a + b*(20 - TAgem), ar
    dessa identiska med P = 0,75*S*a och S' = S*(1 + 0,75*b). En konstant del
    blir parallellforskjutning, en temperaturberoende del blir lutning.

    TVA SVAR, BEROENDE PA OM DET LUTAR. Lutar bandminnet inte systematiskt
    (|dS1| < 0,5) ar rad 64 ensam ratt svar, och da ar P = 0,75*S*medel(corr)
    - da ligger huset ratt i hela registret. Lutar det ar rad 60 och rad 64
    ett PAR, och da ar den raka linjens intercept det som blir P. Eftersom
    interceptet ar vardet vid TAgem = 20 C ar det latt att feltolka, sa
    funktionen skickar alltid med tvw_table: vad andringen gor vid -20..+5 C.
    Negativ delta = lagre framledning = mindre varme.

    Ror INGET - ren analys.
    """
    try:
        size = float(band_size)
        s1 = float(s1)
        shift_k = float(shift_k)
    except (TypeError, ValueError):
        return None
    if size <= 0 or s1 <= 0:
        return None
    pts = []
    for k, v in (bands or {}).items():
        try:
            pts.append((20.0 - (float(k) + size / 2.0), float(v)))
        except (TypeError, ValueError):
            continue
    pts.sort()
    n = len(pts)
    out = {"n": n, "corr_mean": 0.0, "corr_spread": 0.0, "slope_b": 0.0,
           "residual_k": 0.0, "mode": "none", "ready": False,
           "consistent": True,
           "s1_current": round(s1, 2), "s1_recommended": round(s1, 2),
           "s1_change": 0.0, "shift_current_k": round(shift_k, 2),
           "shift_recommended_k": round(shift_k, 2), "shift_change_k": 0.0,
           "left_for_regulator_k": 0.0, "clamped_shift": False,
           "clamped_s1": False, "tvw_table": [],
           "hint": "inget inlärt bandminne än - låt regulatorn lära i några dygn"}
    if n == 0:
        return out
    ys = [y for _, y in pts]
    my = sum(ys) / n
    out["corr_mean"] = round(my, 2)
    out["corr_spread"] = round(max(ys) - min(ys), 2)
    if n < 2:
        out["hint"] = ("bara ett band - kan inte skilja parallellförskjutning "
                       "från lutning")
        return out

    xs = [x for x, _ in pts]
    mx = sum(xs) / n
    den = sum((x - mx) ** 2 for x in xs)
    b = (sum((x - mx) * (y - my) for x, y in pts) / den) if den > 1e-9 else 0.0
    a = my - b * mx
    out["slope_b"] = round(b, 4)
    out["residual_k"] = round(sum(abs(y - (a + b * x)) for x, y in pts) / n, 2)
    out["ready"] = n >= max(2, int(min_bands))

    S = s1 / 10.0
    # v1.7.2: KAN MINNET ENS FORKLARAS AV EN KURVA?
    # Provet ar residualen, inte spridningen. En riktig korrigering FAR vara
    # stor - det ar hela poangen med kommissioneringen - men den ska folja en
    # rat linje i (20 - kold), for det ar vad en kurva kan uttrycka. Ett
    # halsosamt minne lamnar tiondelar (0,01-0,06 i testerna). Eriks config
    # 14/12 hade {-15: +0,74, -10: -2,57, -5: -1,44, 0: -0,07} med residual
    # 1,17 K, dvs 20-100 ganger mer: minnet sager att huset behover MER varme
    # vid -15 an vid -10, och det kan ingen kurva gora. Da ska verktyget
    # vagra i stallet for att foresla en rad 64 ur bruset.
    # (Forsta utkastet kravde ocksa liten spridning. Det var fel: en riktig
    # lutning har per definition stor spridning over registret.)
    spread = out["corr_spread"]
    resid = out["residual_k"]
    out["consistent"] = resid <= 0.8
    s1_pair = s1 * (1.0 + 0.75 * b)
    tilt = abs(s1_pair - s1)
    if tilt < 0.5:
        # lutningen ar ratt: en ren parallellforskjutning, tagen dar huset
        # faktiskt ligger (medel over banden), inte i ett intercept
        out["mode"] = "shift"
        shift_new = shift_k + 0.75 * S * my
        s1_new = s1
        out["left_for_regulator_k"] = round(out["corr_spread"] / 2.0, 2)
        out["hint"] = ("lutningen är i praktiken rätt - bara rad 64 behöver "
                       "ändras")
    else:
        out["mode"] = "pair"
        shift_new = shift_k + 0.75 * S * a
        s1_new = s1_pair
        out["left_for_regulator_k"] = out["residual_k"]
        out["hint"] = ("bandminnet lutar systematiskt - rad 60 och rad 64 "
                       "justeras som ett par")
    if not out["consistent"]:
        # viktigast av allt: säga till när siffrorna inte betyder något
        out["mode"] = "none"
        out["hint"] = (f"bandminnet går INTE att förklara med en kurva "
                       f"(rest {resid:.1f} K kring bästa räta linje, "
                       f"spridning {spread:.1f} K) — nollställ det och låt "
                       "regulatorn lära om innan du rör rad 60 eller 64")
        out["tvw_table"] = []
        return out
    if not out["ready"]:
        out["hint"] = (f"bara {n} band - låt regulatorn lära fler innan du rör "
                       "S1; parallellförskjutningen går att lita på redan nu")
    if shift_new > max_shift_k:
        shift_new, out["clamped_shift"] = max_shift_k, True
    elif shift_new < -max_shift_k:
        shift_new, out["clamped_shift"] = -max_shift_k, True
    if s1_new > s1_max:
        s1_new, out["clamped_s1"] = s1_max, True
    elif s1_new < s1_min:
        s1_new, out["clamped_s1"] = s1_min, True
    out["shift_recommended_k"] = round(shift_new, 2)
    out["shift_change_k"] = round(shift_new - shift_k, 2)
    out["s1_recommended"] = round(s1_new, 2)
    out["s1_change"] = round(s1_new - s1, 2)

    S_new = s1_new / 10.0
    room = float(room_c)
    for t in (-20.0, -15.0, -10.0, -5.0, 0.0, 5.0):
        d = 20.0 - (0.75 * t + 0.25 * room)     # approximativt: inject ~ ute
        now_t = 20.0 + shift_k + S * d
        new_t = 20.0 + shift_new + S_new * d
        out["tvw_table"].append({"ute_c": t, "now_c": round(now_t, 1),
                                 "new_c": round(new_t, 1),
                                 "delta_k": round(new_t - now_t, 1)})
    return out


def _bias_at(bands, kold, size):
    """Linjart interpolerad bandkorrigering (v1.5.0).

    Minnet lagras per band med nyckeln = bandets undre grans. Uppslaget var
    tidigare en stegfunktion: kold -5,1 gav band -10:s varde och kold -4,9
    band -5:s. Det ar ett HOPP i korrigeringen vid varje bandgrans - och
    minnet har mangdubbelt P-ledets auktoritet (k_p 0,5 mot upp till 10 K
    bias), sa en natt som driver over -5,0 C far framledningen att hoppa
    flera grader. Nu interpoleras linjart mellan bandets undre grans och
    nasta bands: vardet vid kold ar en blandning av de tva, och kurvan ar
    kontinuerlig over granserna. Vid frac = 0 returneras bandets eget varde,
    sa allt som lagras pa en exakt bandgrans ar oforandrat.
    """
    try:
        size = float(size)
        kold = float(kold)
    except (TypeError, ValueError):
        return 0.0
    if size <= 0:
        return 0.0
    lo = math.floor(kold / size) * size
    frac = (kold - lo) / size
    v0 = _band_value(bands, _band_key(lo))
    if frac < 1e-9:
        return v0
    v1 = _band_value(bands, _band_key(lo + size))
    return v0 * (1.0 - frac) + v1 * frac


def _slope_c_h(hist, now, window_s):
    """Lutning (C/h) på RÅ rumstemp inom fönstret; None om för lite data.
    Husets tidskonstant är ~48 h: lutningar vida över learn_slope_max_c_h
    är vädring (fallande) eller kamin/ugn (stigande), inte radiatorreglering."""
    pts = [(ts, v) for ts, v in (hist or []) if now - ts <= int(window_s)]
    if len(pts) < 3 or now - pts[0][0] < int(window_s) / 3:
        return None
    t0 = pts[0][0]
    xs = [(ts - t0) / 3600.0 for ts, _ in pts]
    ys = [v for _, v in pts]
    n = float(len(xs))
    mx_ = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx_) * (y - my) for x, y in zip(xs, ys))
    den = sum((x - mx_) ** 2 for x in xs)
    return num / den if den > 1e-9 else 0.0


def _t1_netfault(t1_hist, now, drop_c, window_s=3600, flow_lh=None,
                 flow_gate_lh=20.0):
    """T1-dipp: senaste T1 ligger mer än drop_c under timmens median (exkl.
    sista värdet) => returnerar dippen i C, annars None. Nätfel i
    fjv-nätet (Borlänge 26/11 kl 05: 74 -> 66,5 C) ska inte läras som
    husets underskott.
    v0.22: bara när primärflödet överstiger flow_gate_lh. Med EGEN ventil
    stängd/dämpad kyler stagnerande vatten vid givaren och T1 kollapsar
    (12°-testet 1/12 10:46: 67,4 -> 38,2 C var vårt eget test, inget
    nätfel). Borlänge-felet 26/11 hade normalt flöde och triggar vidare."""
    if flow_lh is not None and flow_lh < float(flow_gate_lh):
        return None          # egen ventil stängd: stagnationskylning, ej nätfel
    pts = [(ts, v) for ts, v in (t1_hist or []) if now - ts <= int(window_s)]
    if len(pts) < 4 or now - pts[0][0] < 1800:
        return None
    rest = sorted(v for _, v in pts[:-1])
    med = rest[len(rest) // 2]
    dip = med - pts[-1][1]
    return round(dip, 2) if dip >= float(drop_c) else None


# --------------------------------------------------------------------------
# v0.23: eco-schema - rena funktioner (testbara utan MQTT/DB/loop)
# --------------------------------------------------------------------------


def _parse_next_target(payload_text):
    """Validera + normalisera cmd/next_target. Dict eller None.
    {"target_c": 23.0, "at": "05:30"} = dagligen återkommande;
    {"target_c": 23.0, "deadline": "2026-12-24T05:30"} = engång.
    Fel (skräp-JSON, mål utanför 5-30, ogiltigt tidslag) => None,
    anroparen behåller föregående schema."""
    try:
        obj = json.loads(payload_text)
    except (TypeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    try:
        tc = float(obj.get("target_c"))
    except (TypeError, ValueError):
        return None
    if not 5.0 <= tc <= 30.0:
        return None
    at, dl = obj.get("at"), obj.get("deadline")
    if at is not None:
        if not isinstance(at, str) or not re.match(r"^\d{1,2}:\d{2}$", at.strip()):
            return None
        h, m = at.strip().split(":")
        if int(h) > 23 or int(m) > 59:
            return None
        return {"target_c": round(tc, 1), "at": f"{int(h):02d}:{int(m):02d}"}
    if dl is not None:
        if not isinstance(dl, str):
            return None
        try:
            datetime.fromisoformat(dl.strip())
        except ValueError:
            return None
        return {"target_c": round(tc, 1), "deadline": dl.strip()}
    return None


def _next_deadline_ts(spec, tz_name, now):
    """Nästa förekomst av schemat som epoch. Returnerar (ts, one_shot):
    (None, False) = inget/ogiltigt schema; (ts, True) = engång (kan ligga i
    förfluten tid - fallback-logiken avgör); (ts, False) = daglig "at"-tid,
    alltid i framtiden (nästa förekomst, imorgon om den passerat idag)."""
    if not isinstance(spec, dict):
        return None, False
    try:
        tz = ZoneInfo(tz_name or "Europe/Stockholm")
    except Exception:
        tz = ZoneInfo("UTC")
    at = spec.get("at")
    if at:
        try:
            h, m = str(at).split(":")
            loc = datetime.fromtimestamp(float(now), tz)   # v0.24: ren funktion
            cand = loc.replace(hour=int(h), minute=int(m),
                               second=0, microsecond=0)
            if cand <= loc:
                cand += timedelta(days=1)
            return cand.timestamp(), False
        except (ValueError, TypeError):
            return None, False
    dl = spec.get("deadline")
    if dl:
        try:
            naive = datetime.fromisoformat(str(dl))
            if naive.tzinfo is None:
                naive = naive.replace(tzinfo=tz)
            return naive.timestamp(), True
        except ValueError:
            return None, False
    return None, False


def _k_upp_for(a, kold):
    """K_upp (K/h) vid en köldfaktor: linjär interpolering i frötabellen
    a["k_upp". Varmare än tabellen => varmaste bandet, kallare => kallaste
    (konservativt: längre förvärmning i kyla). Tom tabell => 0.5 K/h."""
    tab = a.get("k_upp") or {}
    if not tab:
        return 0.5
    pts = sorted((float(k), float(v)) for k, v in tab.items())
    k = float(kold)
    if k <= pts[0][0]:
        return pts[0][1]        # kallare än tabellen: kallaste bandets K/h
    if k >= pts[-1][0]:
        return pts[-1][1]      # varmare än tabellen: varmaste bandets K/h
    for (k0, v0), (k1, v1) in zip(pts, pts[1:]):
        if k0 <= k <= k1:
            f = (k - k0) / (k1 - k0) if k1 != k0 else 0.0
            return v0 + (v1 - v0) * f
    return pts[-1][1]


def evaluate_next_target(a, spec, kold, room_c, now, tz_name):
    """Beslut för eco-schemat. REN FUNKTION (muterar inget).
    Returnerar (action, deadline_ts, eta_s):
      'none'      - avvakta, eta_s = beräknad återhämtning + marginal
      'switch'    - optimal start NU (eller deadlinen nådd): sätt setpoint
      'fallback'  - engångs-deadline passerad + grace utan nytt mål: varm
                    fallback (fallback_target_c) + larm
      'drop'      - ogiltigt schema i config: släpp tyst
    eta räknas som max(0, mål - rum) / k_upp[band] + prewarm_margin_s.
    Rum okänt (None) => eta = marginalen (bytet sker vid deadlinen)."""
    ts, one_shot = _next_deadline_ts(spec, tz_name, now)
    if ts is None:
        return "drop", None, None
    if one_shot and now > ts + float(a.get("fallback_grace_s", 7200)):
        return "fallback", ts, None
    kupp = max(0.05, _k_upp_for(a, kold if kold is not None else 0.0))
    eta_s = float(a.get("prewarm_margin_s", 900))
    if room_c is not None:
        gap = max(0.0, float(spec.get("target_c", 0.0)) - float(room_c))
        eta_s += gap / kupp * 3600.0
    if now >= ts or now + eta_s >= ts:
        return "switch", ts, eta_s
    return "none", ts, eta_s


def learn_k_upp(tab, band, measured_kph, rate=0.2, lo=0.05, hi=3.0):
    """REN FUNKTION (v0.26, granskningspunkt #7): EMA-uppdatering av
    k_upp[band] från en uppmätt rumsstigning (K/h). Returnerar det nya
    klampade värdet, eller None om mätningen är orimlig ( utanför
    [lo, hi] eller ej numerisk) - då behålls det gamla värdet."""
    try:
        m = float(measured_kph)
    except (TypeError, ValueError):
        return None
    if not (lo <= m <= hi):
        return None
    old = float((tab or {}).get(str(band), 0.5))
    return round(max(lo, min(hi, old * (1.0 - rate) + m * rate)), 3)


def _kamin_episode(a, room, err, now):
    """Kamin-/sol-episod: rummet ligger mer an kamin_lift_c over börvärde +
    dödband. Returnerar (hold, state, changed).

    VARFOR EN EPISOD OCH INTE EN LUTNING.
    Lutningsvakten (learn_slope_max_c_h) ser bara FLANKEN. Matt pa
    Do6LmxBv-historiken 7-13/12 (Ngenic-innegivaren):

      12-12 ~15:45  brasan tands (inne i HA-luckan 11:23-16:34, omatt)
      12-12 16:34   rum 24,12 C - redan 1,6 K over börvärde 22,5
      12-12 22:28   topp 24,75 C (andra ilaggningen, +0,65 K pa 1,5 h)
      12-13 05:00   tillbaka i dödbandet (22,67)

    12,4 h utanfor dödbandet. Lutningen i platån ar ~0, sa vakten slappte:
    den loggade sex korta fonster (18:57, 21:35, 07:03, 10:52, 15:58,
    18:35) och ingenting emellan. Under de 44 larandetillfall som lag fria
    larde bias -3,00 C - klippet - av ett fel som inte var varat (simulering
    mot samma serie: 3 pausade av 62 tillfallen, bias -3,00; med episod:
    46 pausade, bias -0,32).

    Darfor: start/hold/slapp pa NIVA, inte lutning.
      start:  err < -(dödband + kamin_lift_c) i kamin_confirm_s
      hold:   tills rummet legat inom dödbandet i kamin_release_s
      tak:    kamin_max_s. En riktig overhettning (var bias ar for hog) gar
              aldrig tillbaka sjalv - efter taket ska den laras ned som
              vanligt. En brasa gar tillbaka. Det ar tidskonstanten, inte
              lutningen, som skiljer dem.

    Ingen toggle: episoden oppnas och slapps av rumstemperaturen sjalv.
    Sol och kamin gar inte att skilja i den har datan (prognosen ar global
    horisontalstralning, 25-50 W/m2 i december - se docs/Plant-model.md),
    men atgarden ar identisk: rumstemperaturen ar inte orsakad av var inject,
    sa bias ska inte lara.
    """
    st = a.get("kamin")
    st = dict(st) if isinstance(st, dict) else {}
    lift = float(a.get("kamin_lift_c", 0.6))
    conf = int(a.get("kamin_confirm_s", 1800))
    rel = int(a.get("kamin_release_s", 1800))
    cap = int(a.get("kamin_max_s", 43200))
    db = float(a["deadband_c"])
    over = err < -(db + lift)
    active = bool(st.get("active"))
    capped = bool(st.get("capped"))
    changed = False
    released = False

    # Ett tak som lösts ut betyder "det här är var bias, inte en brasa".
    # Da ska episoden INTE oppnas igen forran rummet varit tillbaka i
    # dödbandet - annars lases inlarningen permanent av en riktig overhettning.
    if capped and not over:
        capped = False
        st = {"active": False, "over_since": None}

    if active:
        dt = max(0.0, now - float(st.get("ts", now)))
        st["ts"] = now
        if over:
            st["calm"] = 0.0
            st["peak"] = round(max(float(st.get("peak", room)), room), 2)
        else:
            st["calm"] = float(st.get("calm", 0.0)) + dt
        age = now - float(st["t0"])
        if float(st["calm"]) >= rel or age >= cap:
            changed = True
            released = True
            active = False
            capped = capped or age >= cap
            # t0/peak/room0 behalls pa slappcykeln sa loggraden kan summera
            st = {"active": False, "over_since": None, "since": now,
                  "capped": capped, "t0": st.get("t0"),
                  "peak": st.get("peak"), "room0": st.get("room0")}
    elif over and not capped:
        if st.get("over_since") is None:
            st = {"active": False, "over_since": now}
        elif now - float(st["over_since"]) >= conf:
            changed = True
            active = True
            st = {"active": True, "t0": float(st["over_since"]),
                  "ts": now, "room0": round(room, 2),
                  "peak": round(room, 2), "calm": 0.0}
    elif not over:
        st = {"active": False, "over_since": None, "capped": capped}

    # Onsetsfasen (over_since satt men ej bekrattad) pausar ocksa: 30 min av
    # utebliven inlarning ar gratis, 30 min felaktig inlarning ar det inte.
    # Efter ett utlöst tak ar `capped` satt men `over_since` tom -> hold blir
    # False och bias lar igen, vilket ar hela poangen med taket.
    hold = active or bool(st.get("over_since"))
    a["kamin"] = st
    return hold, st, changed, released


def auto_regulate(a, indoor, ar_hist, kold, pw, flow_lh, now, last_learn,
                  tapflow=None, t1_hist=None, mode=None, setpoint_age_s=None,
                  injector_stale=False, solar_wm2=None, band_ref=None):
    """
    REN FUNKTION (testbar utan MQTT/DB): självlärande rumsreglering (är/bör)
    med P-led på felet + lärt bias per köldfaktorband + snabb effekt-innerslinga.

      a:          auto-config-dict; MUTERAS (bands/p_bal består mellan anrop)
      indoor:     (ts, value) färskt rumsvärde, eller None
      ar_hist:    [(ts, value)] RÅ rumstemp-serie inom avg_window_s
      kold:       köldfaktor (fallboll prognostemp): bandindex
      band_ref:   (v1.7.1) temperaturen som faktiskt driver kurvan, om den
                  skiljer sig från kold. Med koldfaktor_gain = 0 får RVA:n bara
                  `ute`, och då ska minnet indexeras på `ute` - annars hamnar
                  två dagar med samma ute men olika vind i olika band, fast
                  anläggningen ser exakt samma sak. Anroparen skickar ute när
                  vindtermen är avstängd, annars None (= kold).
      pw, flow_lh: fjv-effekt kW / primärflöde l/h; kan vara None. Anroparen
                  skickar bara FÄRSKA värden (< power_max_age_s).
      tapflow:    tappvattenflöde m3/h (wmbus), färskt eller None: primär
                  tappindikator för DHW-grinden (v0.19)
      t1_hist:    [(ts, value)] RÅ T1-serie senaste timmen, för nätfelsvakten
      mode:       "shadow"|"active"|None (v0.22): i shadow fryser bias-
                  lärandet om learn_in_shadow != "on" (felet kan inte stängas)
      setpoint_age_s: sekunder sedan senaste börvärdesbyte (None = okänt):
                  inom settle_s fryser även detta bias-lärandet (transienten
                  efter målbyte är ingen bias-brist)
      injector_stale: True om ESP32-injektorn är offline/stale (v0.26,
                  granskningspunkt #5): frys bias-lärandet - om reläet släppt
                  ligger riktig utetemp på RVA:n och rumsfelet säger inget
                  om injectorns påverkan
      now:        epoch-sekunder; last_learn: epoch för senaste lärtillfälle
    Return: (reg, dirty). reg=None => reglering av / inga färska data.
    dirty=True <=> bands/p_bal uppdaterats (då sparar control_loop config).

    TECKENKONVENTION (v0.18): POSITIV corr = ÖKA värmebehovet = MER värme.
    control_loop applicerar den som Inject MINUS corr, eftersom HÖGRE inject
    = fejkad varmare ute = MINDRE värme till huset (värmekurvan faller).
    """
    if a.get("enabled") != "on":
        return None, False
    if isinstance(indoor, dict):
        # samples-post ({"ts", "value", ...}) accepteras: normalisera till
        # tupeln (ts, value) som resten av funktionen är kontrakterad för.
        indoor = (indoor.get("ts"), indoor.get("value"))
    if not indoor or now - indoor[0] > int(a["sample_max_age_s"]):
        return None, False
    if kold is None:
        return None, False

    # Trögt system (tidskonstant ca 48 h): fältfilter = 30-min-medel av RÅ
    # rumstemp (indoor_temp_c), inte momentanvärden (dörr, spis, sol...) och
    # INTE det redan filtrerade ar_c-värdet (v0.17:s bugg: rekursivt filter
    # med mångdubbelt längre eftersläpning). Serien måste täcka minst halva
    # fönstret (glesa zigbee-givare, ~12 min, är OK), annars momentanvärdet.
    win = int(a["avg_window_s"])
    hist = [(ts, v) for ts, v in (ar_hist or []) if now - ts <= win]
    if len(hist) >= 2 and now - hist[0][0] >= win / 2:
        ar = sum(v for _, v in hist) / len(hist)
    else:
        ar = indoor[1]       # uppstart: ingen täckande historik än

    bor = float(a["setpoint_c"])
    err = bor - ar          # positivt = för kallt = behöver MER värme
    # v1.7.1: indexera på det som driver kurvan. Se band_ref i docstringen.
    band_src = kold if band_ref is None else band_ref
    try:
        band_src = float(band_src)
    except (TypeError, ValueError):
        band_src = kold
    band = int(band_src // int(a["band_size"])) * int(a["band_size"])
    key = str(band)
    # v1.5.0: interpolerat uppslag (se _bias_at). key ar fortfarande bandet
    # som SKRIVS vid inlarning; bias ar det varde som GALLER har och nu.
    bias = round(_bias_at(a["bands"], band_src, a["band_size"]), 3)
    mx = float(a["max_correction_c"])
    dirty = False
    hold = abs(err) <= float(a["deadband_c"])

    # DHW-gate v1.3.0: VAND PRIORITET. Primarsignaturen (fjv-effekt) ar
    # primar indikator, tappmataren ar stod. Bakgrunden, matt pa 6,1 dygn
    # (7-13/12, 7 991 minutvarden ur HA-historiken):
    #
    #   - Utan acc-tank ar tappvattnet en MOMENTAN last i varmevaXLAREN:
    #     34 handelser, 20-58 kW vid 385-1072 l/h, 1,3 kWh styck, 7,6 % av
    #     dygnsenergin. Husets uppvarmning behover ~4 kW (p50) och 6,9 kW vid
    #     p95, sa en spik over ~12 kW kan bara vara tappvatten.
    #   - Tappmataren mater ALLT vatten - kallt som varmt. 73 % av de minuter
    #     den visar flode ligger primareffekten under 8 kW (median 4,2 kW), och
    #     medelflodet i de minuterna (0,45 m3/h) ar samma storlek som vid
    #     riktiga tapputtag (0,70). En toalettspolning gar alltsa inte att
    #     skilja fran en dusch pa siffran.
    #   - Gammal regel (tappmataren bestammer) gatede 74 min/dygn. Den har
    #     gatar 23 min/dygn och missar 0 av de 34 handelserna.
    #
    # Det har aldrig varit en tajmingfraga: korskorrelation effekt/tapp toppar
    # vid lag 0 (+0,55). Tappmataren ar i fas - den ar bara fel specifik.
    #
    # Fallback-ordning (oforandrad dar den gamla var rimlig):
    #   pw saknas            -> tappflodet ar enda signalen
    #   tappmataren saknas   -> power_skip_kw (8 kW), som v0.19
    tapflow_on = (tapflow is not None
                  and tapflow > float(a.get("tapflow_skip_m3h", 0.05)))
    hot_kw = float(a.get("power_tap_kw", a.get("power_backup_kw", 12.0)))
    support_kw = float(a.get("power_skip_kw", 8.0))
    if pw is None:
        pw_tap = tapflow_on
    elif tapflow is None:
        pw_tap = pw > support_kw
    else:
        pw_tap = (pw > hot_kw) or (tapflow_on and pw > support_kw)

    # Händelsevakter v0.19: lär bara i kvasi-jämvikt.
    slope_window_s = int(a.get("slope_window_s", 2700))
    slope = _slope_c_h(ar_hist, now, slope_window_s)
    # v1.7.0: KVANTISERINGSGOLV. Rumsgivaren ar tradlos och rapporterar vid
    # andring; uppmatt 0,2 C upplosning och ~50 min mellan proverna. Ett enda
    # kvantsprang i fonstret ar ingen lutning. Golvet = 2,5 trappor, sa
    # troskeln kan aldrig stallas under vad givaren kan upplosa - och faller
    # automatiskt om givaren blir battre (0,0625 C => 0,21 K/h, da galler
    # learn_slope_max_c_h igen).
    slope_max = float(a.get("learn_slope_max_c_h", 0.8))
    res = float(a.get("room_res_c", 0.0) or 0.0)
    if res > 0:
        slope_max = max(slope_max,
                        2.5 * res / max(0.25, slope_window_s / 3600.0))
    slope_hold = slope is not None and abs(slope) > slope_max
    t1_dip = _t1_netfault(t1_hist, now, float(a.get("netfault_drop_c", 5.0)),
                          flow_lh=flow_lh,
                          flow_gate_lh=float(a.get("netfault_flow_lh", 20.0)))
    net_hold = t1_dip is not None
    # v1.4.0: kamin-/sol-episod pa NIVA (se _kamin_episode). Maste koras
    # aven nar rummet ligger inom dödbandet (slappfasen), darfor har och
    # inte efter dödbandsreturen nedan.
    # v1.7.0: episoden tittar på det MOMENTANA rumvärdet, inte 3-h-medlet.
    # Ett kaminlyft är minst 0,6 K = tre kvantsprång, så kvantiseringen
    # drunknar - men ett 3-h-medel hade gjort att episoden öppnades en timme
    # för sent. Små beslut (bias, ±0,3 K) använder `ar`; stora (0,6 K+) gör
    # inte det. `ar` är det filtrerade värdet, `room_now` det råa.
    room_now = float(indoor[1])
    kamin_hold, kamin_st, kamin_changed, kamin_released = _kamin_episode(
        a, room_now, bor - room_now, now)
    event_hold = slope_hold or net_hold or kamin_hold
    if kamin_changed:      # episoden ska overleva en omstart
        dirty = True
    # v1.7.0: KAMIN-UTSLAGET raknas har, inte i den vanliga grenen, for det
    # maste galla aven nar det FILTRERADE felet ligger inom dödbandet. Med ett
    # 3-h-medel kan rummet vara 2,4 K over börvärde medan `err` ar 0,0 - och da
    # tog dödbandsreturen bort hela utslaget medan värmen fortsatte for fullt.
    kamin_corr = 0.0
    if kamin_hold and room_now > bor:
        kamin_corr = -min(float(a["max_correction_c"]),
                          max(0.0, float(a.get("kamin_deflect_gain", 5.0))
                              * (room_now - bor)))

    # v0.22: bias-lärande fryses (a) i shadow - felet kan aldrig stängas när
    # någon annan styr, bias tickade +0,02/15 min monotont (1/12-natten) -
    # och (b) inom settle_s efter setpoint-byte: felet efter målbyte är en
    # transient (återhämtning), inte bias-brist (1/12 11:50: fel +0,40 mitt
    # i återhämtningen). p_bal lär vidare: balanseffekten per band är en
    # husegenskap, oberoende av vem som styr.
    shadow_freeze = (mode == "shadow"
                     and str(a.get("learn_in_shadow", "off")) != "on")
    settle_hold = (setpoint_age_s is not None
                   and setpoint_age_s < float(a.get("settle_s", 7200)))
    # v0.26 granskningspunkt #5: injector stale/offline -> frys också
    bias_hold = shadow_freeze or settle_hold or injector_stale
    frozen = ("shadow" if shadow_freeze
              else "settle" if settle_hold
              else "injector" if injector_stale else None)
    due = now - last_learn >= int(a["learn_interval_s"])
    would_learn = due and not event_hold and not hold

    # Innerslinga: effekt (kW) är snabbare än rumstempen (minuter mot
    # timmar). När huset ligger rätt lär vi bandets balanseffekt
    # (EMA 0.9/0.1); när det avviker driver effektgapet regleringen direkt.
    corr_p = 0.0
    if (pw is not None and not pw_tap and float(a["power_gain"]) > 0
            and not event_hold):
        if hold:
            if key not in a["p_bal"]:      # nytt band i frötabellen = spara
                dirty = True
            old = float(a["p_bal"].get(key, pw))
            new = round(old * 0.9 + pw * 0.1, 3)   # EMA mot verkligheten
            a["p_bal"][key] = new
            if abs(new - old) >= 0.05:   # bara märkbar ändring triggar sparning
                dirty = True
        elif key in a["p_bal"]:
            # v1.4.1: egen klamning. Innerslingan ar snabb (minuter) och far
            # inte 10 K bara for att totala auktoriteten hojdes - da skulle
            # ett brusigt effektvarde kasta hela framledningen.
            mxp = float(a.get("max_power_correction_c", 3.0))
            corr_p = max(-mxp, min(mxp,
                float(a["power_gain"]) * (float(a["p_bal"][key]) - pw)))
            # v0.19 riktningssäkring: innerslingan fär inte motarbeta
            # rumsfelet (26/11: corr_p -0,85 upphävde bias+P ca +0,72 medan
            # huset låg 0,5 C under börvärdet). Bara samma riktning som err;
            # innerslingan är fri som vanligt när felet är inom dödbandet.
            if err > float(a["deadband_c"]):
                corr_p = max(corr_p, 0.0)
            elif err < -float(a["deadband_c"]):
                corr_p = min(corr_p, 0.0)

    # v1.1: BOOST med prediktiv broms (ingen översväng): boosta bara tills
    # kvarvarande fel motsvarar vad rummet fortsätter stiga efter att vi
    # släpper (lagrad värme). coast_c = k_upp[band] * boost_coast_s / 3600.
    # Bromsa alltså när err <= coast_c + dödband, aldrig tidigare.
    boost = False
    if (str(a.get("boost_on_setpoint_change", "off")) == "on"
            and mode == "active" and not injector_stale
            and setpoint_age_s is not None
            and setpoint_age_s < float(a.get("settle_s", 7200))
            and err > float(a["deadband_c"])):
        kupp = max(0.05, _k_upp_for(a, band_src))
        coast_c = kupp * float(a.get("boost_coast_s", 1800)) / 3600.0
        if err - coast_c > float(a["deadband_c"]):
            boost = True

    if hold:
        corr_hold = min(bias, kamin_corr) if kamin_corr else bias
        return {"err": 0.0, "corr": round(corr_hold, 2), "band": band,
                "ar_c": round(ar, 2), "bor_c": bor, "bias": round(bias, 3),
                "new_bias": round(bias, 3), "learned": False,
                "learn_ts": last_learn, "hold": True, "pw": pw,
                "flow_lh": flow_lh, "pw_tap": pw_tap, "tapflow": tapflow,
                "corr_p": 0.0, "kamin_corr": round(kamin_corr, 2),
                "slope": slope, "slope_hold": slope_hold,
                "slope_max_c_h": round(slope_max, 2),
                "t1_dip": t1_dip, "net_hold": net_hold,
                "frozen": frozen, "would_learn": False, "boost": False,
                "kamin": kamin_hold,
                "kamin_active": bool(kamin_st.get("active")),
                "kamin_st": kamin_st, "kamin_changed": kamin_changed,
                "kamin_released": kamin_released,
                "kamin_room_c": round(room_now, 2),
                "solar_wm2": solar_wm2}, dirty  # dödband
    raw = bias + float(a["k_p"]) * err + corr_p
    corr = max(-mx, min(mx, raw))
    # v1.5.0: KAMIN-UTSLAG. Rumstemperaturen ar inte var nar en episod ar
    # oppen (se _kamin_episode), sa da ska vi inte smyga med k_p - vi ska
    # backa ordentligt. Ngenic tog 19 K framledning under brasan 12/12
    # (TVw 38 -> 19 C, primarflodet 180 -> 14 l/h); med k_p 0,5 hade vi tagit
    # 1 K. Utslaget (beraknat ovan) gar UTANFOR bias, sa det kan aldrig laras
    # in och det forsvinner nar episoden slapps.
    if kamin_corr:
        corr = min(corr, kamin_corr)
    if boost:
        corr = mx          # full fräs tills bromsgränsen nås
    new_bias = bias
    learned = False
    # v1.5.0: ANTI-WINDUP. Stod bias-larandet nar korrigeringen redan star
    # pa taket i fel riktning? Da ar ytterligare integrering bara en skuld
    # som ska betalas tillbaka senare (och med 10 K tak ar skulden stor).
    saturated = ((raw >= mx - 1e-9 and err > 0)
                 or (raw <= -mx + 1e-9 and err < 0))
    if due and not event_hold and not bias_hold and not saturated:
        new_bias = max(-mx, min(mx, bias + float(a["learn_rate"]) * err))
        a["bands"][key] = round(new_bias, 3)
        learned = True
        dirty = True
        last_learn = now      # lärtakt: max var 15 min (huset svarar i timmar)
    # v0.26 granskningspunkt #7: k_upp lärs bara i active, när injectorn är
    # frisk (ej i bias_hold) och regulatorn aktivt värmer (err utanför dödband)
    # och rummet faktiskt stiger. I shadow vet vi inte vem som styr huset.
    if (str(a.get("k_upp_learn", "on")) == "on" and due
            and not event_hold and not bias_hold and not hold
            and mode == "active" and err > float(a["deadband_c"])
            and slope is not None
            and slope > float(a.get("k_upp_min_meas_c_h", 0.02))):
        new_k = learn_k_upp(a.get("k_upp"), key, slope,
                            rate=float(a.get("k_upp_learn_rate", 0.2)))
        if new_k is not None:
            a.setdefault("k_upp", {})[key] = new_k
            dirty = True
    return {"err": round(err, 2), "corr": round(corr, 2), "band": band,
            "ar_c": round(ar, 2), "bor_c": bor, "bias": round(bias, 3),
            "new_bias": round(new_bias, 3), "learned": learned,
            "learn_ts": last_learn, "pw": pw, "flow_lh": flow_lh,
            "pw_tap": pw_tap, "tapflow": tapflow,
            "corr_p": round(corr_p, 2), "kamin_corr": round(kamin_corr, 2),
            "slope_max_c_h": round(slope_max, 2), "slope": slope,
            "slope_hold": slope_hold, "t1_dip": t1_dip,
            "net_hold": net_hold, "frozen": frozen,
            "kamin": kamin_hold,
            "kamin_active": bool(kamin_st.get("active")),
            "kamin_st": kamin_st, "kamin_changed": kamin_changed,
            "kamin_released": kamin_released,
            "kamin_room_c": round(room_now, 2),
            "solar_wm2": solar_wm2,
            "would_learn": would_learn, "boost": boost}, dirty


def apply_regulation(inject_c, reg, ute, p):
    """KORRIGERINGENS TECKEN (v0.18): positiv corr = öka värmebehovet = MER
    värme till huset. Reglercentralens kurva är FALLANDE, så mer värme fås
    genom LÄGRE inject: därför subtraheras corr (v0.17 adderade, vilket gav
    positiv återkoppling). Influence räknas EFTER klippningen så att
    "Influence = Inject - verklig ute" håller även vid tak/golv."""
    inject_c = clip_inject(inject_c - reg["corr"], p)
    return inject_c, round(inject_c - ute, 2)
