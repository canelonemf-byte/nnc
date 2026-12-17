"""TLE / satellite pass: Celestrak GP JSON + skyfield SGP4."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from skyfield.api import EarthSatellite, Loader, wgs84

from .config import CACHE_DIR, DATA_DIR, STATION, TLE_CACHE_S, USER_AGENT

CACHE_FILE = CACHE_DIR / "tle_25544.json"
TLE_TEXT_FILE = CACHE_DIR / "tle_25544.txt"
MADRID = ZoneInfo("Europe/Madrid")
LOADER = Loader(str(DATA_DIR / "skyfield"))


def _now_madrid_iso() -> str:
    return datetime.now(MADRID).isoformat(timespec="seconds")


def fetch_celestrak_tle(norad: int = 25544, force: bool = False) -> dict[str, Any]:
    if CACHE_FILE.exists() and not force:
        cached = json.loads(CACHE_FILE.read_text())
        age = time.time() - cached.get("_cached_at", 0)
        if age < TLE_CACHE_S:
            cached["cache_hit"] = True
            cached["cache_age_s"] = round(age, 1)
            return cached

    url_json = f"https://celestrak.org/NORAD/elements/gp.php?CATNR={norad}&FORMAT=json"
    url_tle = f"https://celestrak.org/NORAD/elements/gp.php?CATNR={norad}&FORMAT=tle"
    class _E:
        def __init__(self, e):
            self.status_code = f"error:{type(e).__name__}"
    try:
        with httpx.Client(timeout=httpx.Timeout(15.0, connect=5.0), headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
            r_json = client.get(url_json)
            r_tle = client.get(url_tle)
    except httpx.HTTPError as e:
        r_json = r_tle = _E(e)
    if r_json.status_code != 200 or r_tle.status_code != 200:
        # fall back to local
        if CACHE_FILE.exists():
            cached = json.loads(CACHE_FILE.read_text())
            cached["ok"] = True
            cached["stale"] = True
            cached["fuente"] = "celestrak|local_stale"
            cached["cache_age_s"] = round(time.time() - cached.get("_cached_at", 0), 1)
            cached["http_status_json"] = r_json.status_code
            cached["http_status_tle"] = r_tle.status_code
            return cached
        return {
            "ok": False,
            "http_status_json": r_json.status_code,
            "http_status_tle": r_tle.status_code,
            "fuente": "celestrak",
            "error": "fetch failed and no local TLE",
        }

    gp = r_json.json()
    tle_text = r_tle.text.strip()
    TLE_TEXT_FILE.write_text(tle_text + "\n")
    out = {
        "ok": True,
        "http_status": 200,
        "fuente": "celestrak",
        "norad": norad,
        "gp": gp[0] if isinstance(gp, list) and gp else gp,
        "tle_text": tle_text,
        "fetched_at_madrid": _now_madrid_iso(),
        "_cached_at": time.time(),
        "cache_hit": False,
    }
    CACHE_FILE.write_text(json.dumps(out, ensure_ascii=False, indent=2))
    return out


def _satellite_from_cache(norad: int = 25544) -> tuple[EarthSatellite, dict[str, Any]]:
    meta = fetch_celestrak_tle(norad=norad)
    if not meta.get("ok"):
        raise RuntimeError(meta.get("error") or "TLE unavailable")
    text = meta.get("tle_text") or TLE_TEXT_FILE.read_text()
    lines = [ln for ln in text.splitlines() if ln.strip()]
    ts = LOADER.timescale()
    if len(lines) >= 3:
        sat = EarthSatellite(lines[1], lines[2], lines[0].strip(), ts)
    else:
        sat = EarthSatellite(lines[0], lines[1], f"NORAD-{norad}", ts)
    return sat, meta


def predict_pass(
    norad: int = 25544,
    hours: float = 24.0,
    min_el_deg: float = 10.0,
    sun_alt_max_deg: float = -6.0,
    lat: float | None = None,
    lon: float | None = None,
    h_m: float | None = None,
) -> dict[str, Any]:
    lat = STATION["lat_deg"] if lat is None else lat
    lon = STATION["lon_deg"] if lon is None else lon
    h_m = STATION["h_ell_m"] if h_m is None else h_m
    sat, meta = _satellite_from_cache(norad)
    ts = LOADER.timescale()
    station = wgs84.latlon(lat, lon, elevation_m=h_m)
    t0 = ts.now()
    t1 = ts.utc(t0.utc_datetime() + timedelta(hours=hours))
    times, events = sat.find_events(station, t0, t1, altitude_degrees=min_el_deg)
    names = {0: "rise", 1: "culminate", 2: "set"}
    events_out = []
    first_culm = None
    for ti, ei in zip(times, events):
        top = (sat - station).at(ti)
        alt, az, dist = top.altaz()
        utc_iso = ti.utc_iso()
        # convert to Madrid
        dt_utc = ti.utc_datetime().replace(tzinfo=timezone.utc)
        madrid_iso = dt_utc.astimezone(MADRID).isoformat(timespec="seconds")
        row = {
            "event": names.get(int(ei), str(ei)),
            "t_utc": utc_iso,
            "t_madrid": madrid_iso,
            "az_deg": round(float(az.degrees), 3),
            "el_deg": round(float(alt.degrees), 3),
            "range_km": round(float(dist.km), 2),
        }
        events_out.append(row)
        if int(ei) == 1 and first_culm is None:
            first_culm = row

    from .visibility import CLASS_OPT, classify_passes
    passes = classify_passes(sat, lat, lon, h_m, hours=hours, min_el_deg=min_el_deg, sun_alt_max_deg=sun_alt_max_deg)
    meteo_pases = _attach_pass_meteo(passes, CLASS_OPT, lat, lon)
    epoch_s = (meta.get("gp") or {}).get("EPOCH", "")
    tle_age_h = None
    if epoch_s:
        ep = datetime.fromisoformat(epoch_s).replace(tzinfo=timezone.utc)
        tle_age_h = round((datetime.now(timezone.utc) - ep).total_seconds() / 3600.0, 2)
    for ps in passes:
        cu = datetime.fromisoformat(ps["culm_utc"].replace("Z", "+00:00"))
        dt_d = (cu - ep).total_seconds() / 86400.0 if epoch_s else None
        ps["dias_desde_epoch_tle"] = None if dt_d is None else round(dt_d, 2)
        ps["confianza_orbita"] = "alta_<=2d" if dt_d is not None and dt_d <= 2 else "reducida_>2d_recalcular"
    # topocentric now
    now_top = (sat - station).at(t0)
    n_alt, n_az, n_dist = now_top.altaz()
    return {
        "ok": True,
        "modo": "calculo_catalogo",
        "norad": norad,
        "nombre": (meta.get("gp") or {}).get("OBJECT_NAME", ""),
        "tle_epoch": (meta.get("gp") or {}).get("EPOCH", ""),
        "tle_epoch_utc": ((meta.get("gp") or {}).get("EPOCH", "") + "Z") if (meta.get("gp") or {}).get("EPOCH") else "",
        "tle_age_h": tle_age_h,
        "tle_stale": tle_age_h is None or tle_age_h > 72,
        "tle_cache_hit": bool(meta.get("cache_hit")),
        "pases": passes,
        "pases_visibles_opticos": [x for x in passes if x["clase"] == "potencialmente_visible_optico"],
        "meteo_pases": meteo_pases,
        "criterio_visibilidad": {"min_el_deg": min_el_deg, "sun_alt_max_deg": sun_alt_max_deg, "satelite_iluminado": True, "muestreo_s": 10, "brillo": "no_calculado"},
        "nota_events": "events = geometria pura (>= min_el_deg); NO implica visibilidad optica",
        "tle_fuente": meta.get("fuente", ""),
        "tle_http_status": meta.get("http_status", meta.get("http_status_json", "")),
        "station": {
            "lat_deg": lat,
            "lon_deg": lon,
            "h_m": h_m,
            "coord_status": STATION["coord_status"],
        },
        "min_el_deg": min_el_deg,
        "now": {
            "t_utc": t0.utc_iso(),
            "az_deg": round(float(n_az.degrees), 3),
            "el_deg": round(float(n_alt.degrees), 3),
            "range_km": round(float(n_dist.km), 2),
            "above_horizon": bool(float(n_alt.degrees) > 0),
        },
        "next_culmination": first_culm or {},
        "events": events_out,
        "fetched_at_madrid": _now_madrid_iso(),
        "equations": "SGP4 via skyfield EarthSatellite.find_events; topocentric altaz",
    }


def _attach_pass_meteo(passes: list[dict[str, Any]], class_opt: str, lat: float, lon: float) -> dict[str, Any]:
    """Attach the hourly cloud-cover FORECAST (model, not observation) to each optical pass.

    Reference time: visible_start_utc (start of the interval meeting the optical criteria).
    Sets pase['meteo'] to 'incertidumbre_meteo_nubosidad_<n>_pct_pronostico' and adds
    pase['meteo_detalle'] with source, forecast hour, query time and
    naturaleza='modelo_pronostico_no_observacion'. If there is no sample for that hour or the
    API fails, pase['meteo'] stays exactly 'incertidumbre_meteo_sin_dato'. Never raises.
    Does not promise visibility or brightness.
    """
    opt = [p for p in passes if p.get("clase") == class_opt]
    summary: dict[str, Any] = {"naturaleza": "modelo_pronostico_no_observacion", "pases_opticos": len(opt),
                               "con_dato": 0, "sin_dato": 0}
    if not opt:
        summary["estado"] = "sin_pases_opticos_no_consultado"
        return summary
    try:
        from .meteo import get_hourly_cloud_forecast, cloud_forecast_at
        fc = get_hourly_cloud_forecast(lat, lon)
    except Exception as e:  # noqa: BLE001
        fc = {"ok": False, "http_status": f"error:{type(e).__name__}", "error": str(e)[:200]}
    summary.update({"fuente": fc.get("fuente", "open_meteo"), "ok": bool(fc.get("ok")),
                    "http_status": fc.get("http_status", ""),
                    "consultado_madrid": fc.get("fetched_at_madrid", ""),
                    "cache_hit": bool(fc.get("cache_hit"))})
    if not fc.get("ok"):
        summary["error"] = fc.get("error", "")
    for p in opt:
        ref = p.get("visible_start_utc") or p.get("culm_utc") or ""
        m = None
        try:
            m = cloud_forecast_at(fc, ref)
        except Exception:  # noqa: BLE001
            m = None
        if m is None:
            p["meteo"] = "incertidumbre_meteo_sin_dato"
            summary["sin_dato"] += 1
            continue
        p["meteo"] = "incertidumbre_meteo_nubosidad_%d_pct_pronostico" % round(m["cloud_cover_pct"])
        p["meteo_detalle"] = m
        summary["con_dato"] += 1
    return summary


def satellite_azel_at(
    t_utc: datetime,
    norad: int = 25544,
    lat: float | None = None,
    lon: float | None = None,
    h_m: float | None = None,
) -> dict[str, Any]:
    lat = STATION["lat_deg"] if lat is None else lat
    lon = STATION["lon_deg"] if lon is None else lon
    h_m = STATION["h_ell_m"] if h_m is None else h_m
    sat, meta = _satellite_from_cache(norad)
    ts = LOADER.timescale()
    if t_utc.tzinfo is None:
        t_utc = t_utc.replace(tzinfo=timezone.utc)
    t = ts.from_datetime(t_utc.astimezone(timezone.utc))
    station = wgs84.latlon(lat, lon, elevation_m=h_m)
    alt, az, dist = (sat - station).at(t).altaz()
    try:
        from .astro import _ephemeris
        sunlit = bool(sat.at(t).is_sunlit(_ephemeris()))
    except Exception:  # noqa: BLE001
        sunlit = None
    return {
        "sunlit": sunlit,
        "norad": norad,
        "t_utc": t.utc_iso(),
        "az_deg": float(az.degrees),
        "el_deg": float(alt.degrees),
        "range_km": float(dist.km),
        "tle_fuente": meta.get("fuente", ""),
    }
