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


STATIONS_CACHE_FILE = CACHE_DIR / "tle_stations.json"
STATIONS_TLE_TEXT_FILE = CACHE_DIR / "tle_stations.txt"


def _parse_tle_catalog(tle_text: str) -> list[dict[str, Any]]:
    """Parse 3-line (or 2-line) TLE catalog text into a list of satellite entries."""
    lines = [ln.rstrip() for ln in tle_text.splitlines() if ln.strip()]
    entries: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        if lines[i].startswith("1 ") and i + 1 < len(lines) and lines[i + 1].startswith("2 "):
            l1, l2 = lines[i], lines[i + 1]
            name = f"NORAD-{l1[2:7].strip()}"
            i += 2
        elif i + 2 < len(lines) and lines[i + 1].startswith("1 ") and lines[i + 2].startswith("2 "):
            name, l1, l2 = lines[i].strip(), lines[i + 1], lines[i + 2]
            i += 3
        else:
            i += 1
            continue
        try:
            norad = int(l1[2:7].strip())
        except ValueError:
            continue
        entries.append({"norad": norad, "name": name, "line1": l1, "line2": l2})
    return entries


def fetch_celestrak_stations(force: bool = False) -> dict[str, Any]:
    """
    Fetch and cache (6h via TLE_CACHE_S) Celestrak GROUP=stations TLE catalog
    (ISS, CSS/Tiangong, and other bright space stations) for multi-satellite H2 exclusion.
    Falls back cleanly to stale cache or single-satellite ISS (25544) if Celestrak fails.
    """
    if STATIONS_CACHE_FILE.exists() and not force:
        cached = json.loads(STATIONS_CACHE_FILE.read_text())
        age = time.time() - cached.get("_cached_at", 0)
        if age < TLE_CACHE_S and cached.get("satellites"):
            cached["cache_hit"] = True
            cached["cache_age_s"] = round(age, 1)
            return cached

    url = "https://celestrak.org/NORAD/elements/gp.php?GROUP=stations&FORMAT=tle"
    http_status: int | str
    tle_text = ""
    try:
        with httpx.Client(timeout=httpx.Timeout(15.0, connect=5.0), headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
            r = client.get(url)
            http_status = r.status_code
            if r.status_code == 200:
                tle_text = r.text.strip()
    except httpx.HTTPError as e:
        http_status = f"error:{type(e).__name__}"

    entries = _parse_tle_catalog(tle_text) if tle_text else []
    if http_status == 200 and entries:
        STATIONS_TLE_TEXT_FILE.write_text(tle_text + "\n")
        out = {
            "ok": True,
            "http_status": 200,
            "fuente": "celestrak_stations",
            "count": len(entries),
            "satellites": entries,
            "fetched_at_madrid": _now_madrid_iso(),
            "_cached_at": time.time(),
            "cache_hit": False,
        }
        STATIONS_CACHE_FILE.write_text(json.dumps(out, ensure_ascii=False, indent=2))
        return out

    # Fallback 1: stale stations cache
    if STATIONS_CACHE_FILE.exists():
        cached = json.loads(STATIONS_CACHE_FILE.read_text())
        if cached.get("satellites"):
            cached["ok"] = True
            cached["stale"] = True
            cached["fuente"] = "celestrak_stations|local_stale"
            cached["http_status"] = http_status
            cached["cache_age_s"] = round(time.time() - cached.get("_cached_at", 0), 1)
            return cached

    # Fallback 2: single-satellite ISS (25544)
    iss_meta = fetch_celestrak_tle(norad=25544)
    if iss_meta.get("ok"):
        iss_entries = _parse_tle_catalog(iss_meta.get("tle_text") or "")
        return {
            "ok": True,
            "http_status": http_status,
            "fuente": "fallback_solo_iss",
            "count": len(iss_entries),
            "satellites": iss_entries,
            "fetched_at_madrid": iss_meta.get("fetched_at_madrid", _now_madrid_iso()),
            "cache_hit": bool(iss_meta.get("cache_hit")),
            "fallback": True,
        }

    return {
        "ok": False,
        "http_status": http_status,
        "fuente": "celestrak_stations",
        "count": 0,
        "satellites": [],
        "error": "stations fetch failed and ISS fallback unavailable",
    }


def crosscheck_satellites_at(
    t_utc: datetime,
    az_deg: float,
    el_deg: float,
    *,
    sep_deg_max: float = 0.3,
    dt_s_max: int = 3,
    norad_hint: int | None = None,
    use_stations_catalog: bool = True,
    lat: float | None = None,
    lon: float | None = None,
    h_m: float | None = None,
) -> dict[str, Any]:
    """
    Quantitative multi-satellite angular crosscheck against Celestrak 'stations' catalog
    (plus optional norad_hint). Uses Vincenty great-circle angular separation over t +/- dt_s_max.
    """
    from .track_analysis import great_circle_sep_deg

    lat = STATION["lat_deg"] if lat is None else lat
    lon = STATION["lon_deg"] if lon is None else lon
    h_m = STATION["h_ell_m"] if h_m is None else h_m
    if t_utc.tzinfo is None:
        t_utc = t_utc.replace(tzinfo=timezone.utc)
    else:
        t_utc = t_utc.astimezone(timezone.utc)

    entries: list[dict[str, Any]] = []
    fuente = ""
    if use_stations_catalog:
        cat = fetch_celestrak_stations()
        fuente = cat.get("fuente", "celestrak_stations")
        if cat.get("ok"):
            entries = list(cat.get("satellites") or [])

    seen_norads = {e["norad"] for e in entries}
    if norad_hint is not None and norad_hint not in seen_norads:
        try:
            meta = fetch_celestrak_tle(norad=norad_hint)
            if meta.get("ok"):
                parsed_hint = _parse_tle_catalog(meta.get("tle_text") or "")
                for e in parsed_hint:
                    if e["norad"] not in seen_norads:
                        entries.append(e)
                        seen_norads.add(e["norad"])
                if not fuente:
                    fuente = meta.get("fuente", "celestrak")
        except Exception:  # noqa: BLE001
            pass

    if not entries:
        return {
            "ok": False,
            "fuente": fuente or "sin_catalogo",
            "satelites_evaluados": 0,
            "matches": [],
            "best": None,
            "motivo": "tle_no_disponible",
        }

    ts = LOADER.timescale()
    station = wgs84.latlon(lat, lon, elevation_m=h_m)
    t_center = ts.from_datetime(t_utc)
    ephem = None
    try:
        from .astro import _ephemeris
        ephem = _ephemeris()
    except Exception:  # noqa: BLE001
        ephem = None

    matches: list[dict[str, Any]] = []
    best: dict[str, Any] | None = None
    prefilter_deg = max(12.0, sep_deg_max * 20.0)
    dt_range = range(-int(dt_s_max), int(dt_s_max) + 1)

    for e in entries:
        try:
            sat = EarthSatellite(e["line1"], e["line2"], e["name"], ts)
            alt0, az0, dist0 = (sat - station).at(t_center).altaz()
            el0 = float(alt0.degrees)
            az0_d = float(az0.degrees)
            sep0 = great_circle_sep_deg(az_deg, el_deg, az0_d, el0)
        except Exception:  # noqa: BLE001
            continue

        cand_sep, cand_dt, cand_az, cand_el, cand_km = sep0, 0, az0_d, el0, float(dist0.km)
        if el0 > -5.0 and sep0 <= prefilter_deg:
            for k in dt_range:
                if k == 0:
                    continue
                tk = ts.from_datetime(t_utc + timedelta(seconds=k))
                altk, azk, distk = (sat - station).at(tk).altaz()
                elk = float(altk.degrees)
                azk_d = float(azk.degrees)
                sepk = great_circle_sep_deg(az_deg, el_deg, azk_d, elk)
                if sepk < cand_sep:
                    cand_sep, cand_dt, cand_az, cand_el, cand_km = sepk, k, azk_d, elk, float(distk.km)

        row = {
            "norad": e["norad"],
            "name": e["name"],
            "sep_min_deg": round(cand_sep, 4),
            "dt_s_at_min": cand_dt,
            "sat_az_deg": round(cand_az, 3),
            "sat_el_deg": round(cand_el, 3),
            "range_km": round(cand_km, 2),
        }
        if best is None or cand_sep < best["sep_min_deg"]:
            best = row
        if cand_sep < sep_deg_max and cand_el > 0.0:
            sunlit = None
            if ephem is not None:
                try:
                    t_best = ts.from_datetime(t_utc + timedelta(seconds=cand_dt))
                    sunlit = bool(sat.at(t_best).is_sunlit(ephem))
                except Exception:  # noqa: BLE001
                    sunlit = None
            row_hit = {**row, "sat_sunlit": sunlit}
            matches.append(row_hit)

    matches.sort(key=lambda m: m["sep_min_deg"])
    return {
        "ok": True,
        "fuente": fuente,
        "satelites_evaluados": len(entries),
        "matches": matches[:5],
        "best": best,
    }
