"""Vader: Open-Meteo (ingen API-nyckel) + EC-koldfaktor + prognos."""
import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from state import CONFIG, _state, _lock, log, log_change, T, _log_states
import mqtt_bus

# --------------------------------------------------------------------------
# Väder: Open-Meteo (ingen API-nyckel) + EC-köldfaktor
# --------------------------------------------------------------------------

def ec_koldfaktor(t_c, v_kmh):
    """Environment Canada-vindavkylning. OBS: vind i km/h."""
    if t_c is None:
        return None
    if t_c <= 10 and v_kmh is not None and v_kmh > 4.8:
        x = v_kmh ** 0.16
        return round(13.12 + 0.6215 * t_c - 11.37 * x + 0.3965 * t_c * x, 1)
    return t_c


OM_URL = ("https://api.open-meteo.com/v1/forecast"
          "?latitude={lat}&longitude={lon}"
          "&hourly=temperature_2m,wind_speed_10m,shortwave_radiation,cloud_cover"
          "&forecast_days=3&timezone={tz}")


def _now_label(tz_name: str) -> str:
    """'YYYY-MM-DDTHH:00' i konfigurerad tidszon (ZoneInfo ur standardbiblioteket).
    Oberoende av containerns TZ-miljövariabel: körs containern i UTC blir
    inte index längre fel mot Open-Meteos lokala tidsstämplar. Ogiltig
    tidszon faller tillbaka på UTC i stället för att krascha väderloopen."""
    try:
        now = datetime.now(ZoneInfo(tz_name or "Europe/Stockholm"))
    except Exception:
        now = datetime.now(ZoneInfo("UTC"))
    return now.strftime("%Y-%m-%dT%H:00")


def poll_weather():
    cfg = CONFIG["location"]
    url = OM_URL.format(lat=cfg["lat"], lon=cfg["lon"], tz=cfg["tz"])
    r = requests.get(url, timeout=40)
    r.raise_for_status()
    h = r.json()["hourly"]
    times, temps = h["time"], h["temperature_2m"]
    local_now = _now_label(cfg.get("tz"))   # Open-Meteos tider är i samma tz
    idx = 0
    for i, t in enumerate(times):
        if t <= local_now:
            idx = i
        else:
            break
    wind = h["wind_speed_10m"][idx]        # km/h (Open-Meteos defaultenhet)
    rad = h["shortwave_radiation"][idx]    # W/m2
    cc = h["cloud_cover"][idx]
    temp = temps[idx]
    kold = ec_koldfaktor(temp, wind)
    # Ingen API (SMHI eller Open-Meteo) levererar köldfaktor som prognos -
    # men vi har temperatur + vind per prognostimme, sa vi raknar ut serien sjalva:
    kold_series = [ec_koldfaktor(t, w)
                   for t, w in zip(temps, h["wind_speed_10m"])]
    horizon = max(1, int(CONFIG["injector"]["pre_hours"]))
    h_i = min(idx + horizon, len(temps) - 1)
    t_h = temps[h_i]
    drop = round(t_h - temp, 1)
    kold_h = kold_series[h_i]
    kold_drop = round(kold_h - kold, 1)
    rad_h = h["shortwave_radiation"][h_i]    # sol pa samma horisont
    # v0.24: tidpunkter (epoch) för nu-timmen och de två närmaste, så att
    # current_ute kan interpolera i stället för att hoppa vid timskiftet.
    temp_points = []
    try:
        tzinfo = ZoneInfo(cfg.get("tz") or "Europe/Stockholm")
    except Exception:
        tzinfo = ZoneInfo("UTC")
    for i in range(idx, min(idx + 3, len(times))):
        try:
            t_ep = datetime.fromisoformat(times[i]).replace(
                tzinfo=tzinfo).timestamp()
            temp_points.append((t_ep, temps[i]))
        except (TypeError, ValueError):
            break

    with _lock:
        _state["last_weather_ok"] = time.time()
        _state["weather"] = {
            "ts": time.time(), "temp_c": temp, "wind_kmh": wind,
            "temp_points": temp_points,
            "koldfaktor_c": kold, "solar_wm2": rad, "cloud_cover": cc,
            "forecast_temp_c": t_h, "forecast_drop_c": drop,
            "forecast_koldfaktor_c": kold_h, "forecast_solar_wm2": rad_h,
            "koldfaktor_drop_c": kold_drop,
            "series": list(zip(times[idx:idx + 13], temps[idx:idx + 13])),
            "koldfaktor_series": list(zip(times[idx:idx + 13],
                                          kold_series[idx:idx + 13])),
        }
        weather = dict(_state["weather"])

    mqtt_bus.client.publish(T("koldfaktor/c"), kold, retain=True, qos=1)
    mqtt_bus.client.publish(T("forecast/koldfaktor_c"), kold_h,
                   retain=True, qos=1)
    mqtt_bus.client.publish(T("solar/wm2"), round(rad, 1), retain=True, qos=1)
    mqtt_bus.client.publish(T("forecast/solar_wm2"), round(rad_h, 1),
                   retain=True, qos=1)
    mqtt_bus.client.publish(T("forecast/temp_c"), t_h, retain=True, qos=1)
    mqtt_bus.client.publish(T("forecast/drop_c"), drop, retain=True, qos=1)
    mqtt_bus.client.publish(T("weather/now"),
                   json.dumps(weather, ensure_ascii=False), retain=True, qos=1)
    log(f"väder OK: {temp} C, köldfaktor {kold} C | prognos {horizon} h:"
        f" {t_h} C (sol {round(rad, 1)}/{round(rad_h, 1)} W/m2)")


def weather_loop():
    while True:
        try:
            poll_weather()
            _log_states.pop("weather_err", None)   # felet är läkt: logga nästa fel igen
        except Exception as exc:
            with _lock:
                if not _state["mqtt_error"]:
                    _state["mqtt_error"] = f"väderfel: {exc}"
            log_change("weather_err", f"väderfel: {exc}")
        time.sleep(int(CONFIG["weather"]["poll_interval_s"]))

