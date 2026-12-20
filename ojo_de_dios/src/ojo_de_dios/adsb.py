"""ADS-B clients: adsb.lol → OpenSky → airplanes.live."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .config import CACHE_DIR, STATION, USER_AGENT
import math

from .math_geo import bearing_deg, ecef_to_enu_azel, haversine_km

CACHE_FILE = CACHE_DIR / "adsb.json"
MADRID = ZoneInfo("Europe/Madrid")


def _now_madrid() -> str:
    return datetime.now(MADRID).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Diagnostico de errores por fuente ADS-B (detalle breve y saneado).
# No cambia el User-Agent ni la cadena de fallback.
# ---------------------------------------------------------------------------
_SECRET_RE = re.compile(
    r"(?i)((?:api[_-]?key|apikey|access[_-]?token|token|authorization|bearer|secret|password|passwd|key)=)[^&\s\"']+"
    r"|((?:authorization|bearer)\s*[:=]?\s+)[^\s\"',]+"
)


def sanitize_detail(text: Any, limit: int = 160) -> str:
    """Short, single-line detail with credential-looking values redacted."""
    s = "" if text is None else str(text)
    s = _SECRET_RE.sub(lambda m: (m.group(1) or m.group(2) or "") + "<redacted>", s)
    s = " ".join(s.split())
    return s[:limit]


def _extract_message(resp: httpx.Response) -> str:
    try:
        j = resp.json()
    except Exception:  # noqa: BLE001
        j = None
    if isinstance(j, dict):
        for k in ("message", "error", "detail", "reason"):
            v = j.get(k)
            if isinstance(v, str) and v.strip():
                return v
            if isinstance(v, dict) and isinstance(v.get("message"), str):
                return v["message"]
    return resp.text or ""


def diagnose_http_error(resp: httpx.Response) -> dict[str, Any]:
    """Detail for a non-200 HTTP response."""
    msg = sanitize_detail(_extract_message(resp))
    low = msg.lower()
    requiere = resp.status_code in (401, 403) and ("api key" in low or "apikey" in low or "api_key" in low)
    out: dict[str, Any] = {"detalle_error": msg, "tipo_error": f"HTTP{resp.status_code}", "requiere_api_key": requiere}
    if requiere:
        out["estado_proveedor"] = "requiere_api_key"
    elif resp.status_code == 429:
        out["estado_proveedor"] = "limite_de_tasa"
    elif resp.status_code in (401, 403):
        out["estado_proveedor"] = "acceso_denegado"
    else:
        out["estado_proveedor"] = f"http_{resp.status_code}"
    return out


def diagnose_network_error(e: BaseException) -> dict[str, Any]:
    """Detail for a transport error; keeps the specific class (ConnectTimeout, ReadTimeout, ConnectError...)."""
    name = type(e).__name__
    if isinstance(e, httpx.TimeoutException):
        estado = "timeout_red"
    elif isinstance(e, httpx.ConnectError):
        estado = "error_conexion"
    else:
        estado = "error_red"
    return {"detalle_error": sanitize_detail(str(e)), "tipo_error": name, "requiere_api_key": False,
            "estado_proveedor": estado}



def _normalize_aircraft(raw: dict[str, Any], station_lat: float, station_lon: float, fuente: str) -> dict[str, Any]:
    lat = raw.get("lat")
    lon = raw.get("lon")
    if lat is None or lon is None:
        return {}
    on_ground = raw.get("on_ground")
    if raw.get("alt_baro") == "ground":
        on_ground = True
    alt_ft, datum = None, ""
    for key, dat in (("alt_geom", "geometrica_wgs84_elipsoidal"), ("geo_altitude_ft", "geometrica_wgs84_elipsoidal"),
                     ("alt_baro", "barometrica_presion_estandar_no_geometrica"), ("baro_altitude", "barometrica_presion_estandar_no_geometrica")):
        v = raw.get(key)
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(v):
            alt_ft, datum = v, dat
            break
    dist_km = haversine_km(station_lat, station_lon, float(lat), float(lon))
    az = bearing_deg(station_lat, station_lon, float(lat), float(lon))
    el = None
    slant_km = None
    if alt_ft is not None and not on_ground:
        geo = ecef_to_enu_azel(station_lat, station_lon, STATION["h_ell_m"], float(lat), float(lon), alt_ft * 0.3048)
        az, el, slant_km = geo["az_deg"], geo["el_deg"], geo["slant_m"] / 1000.0
    flight = (raw.get("flight") or raw.get("callsign") or "").strip()
    return {
        "hex": (raw.get("hex") or raw.get("icao24") or "").strip().lower(),
        "flight": flight,
        "lat": float(lat),
        "lon": float(lon),
        "alt_ft": alt_ft,
        "alt_datum": datum,
        "alt_incertidumbre": "baro_vs_geom_puede_diferir_cientos_de_ft" if datum.startswith("barometrica") else "",
        "slant_km": None if slant_km is None else round(slant_km, 3),
        "on_ground": bool(on_ground) if on_ground is not None else False,
        "gs_kt": raw.get("gs", raw.get("velocity")),
        "track_deg": raw.get("track", raw.get("true_track")),
        "dist_km": round(dist_km, 3),
        "az_deg": round(az, 3),
        "el_deg": None if el is None else round(el, 3),
        "fuente": fuente,
    }


def _fetch_adsb_lol_raw(client: httpx.Client, lat: float, lon: float, radius_nm: float) -> dict[str, Any]:
    url = f"https://api.adsb.lol/v2/point/{lat}/{lon}/{int(radius_nm)}"
    resp = client.get(url)
    if resp.status_code != 200:
        return {"ok": False, "http_status": resp.status_code, "fuente": "adsb_lol", "aircraft": [], **diagnose_http_error(resp)}
    data = resp.json()
    acs = []
    for raw in data.get("ac") or []:
        n = _normalize_aircraft(raw, lat, lon, "adsb_lol")
        if n:
            acs.append(n)
    return {
        "ok": True,
        "http_status": 200,
        "fuente": "adsb_lol",
        "aircraft": acs,
        "count": len(acs),
        "fetched_at_madrid": _now_madrid(),
    }


def _fetch_opensky_raw(client: httpx.Client, lat: float, lon: float, radius_nm: float) -> dict[str, Any]:
    # approximate bounding box: 1 deg lat ~ 111 km; 1 nm = 1.852 km
    ddeg = (radius_nm * 1.852) / 111.0
    params = {
        "lamin": lat - ddeg,
        "lamax": lat + ddeg,
        "lomin": lon - ddeg,
        "lomax": lon + ddeg,
    }
    resp = client.get("https://opensky-network.org/api/states/all", params=params)
    if resp.status_code != 200:
        return {"ok": False, "http_status": resp.status_code, "fuente": "opensky", "aircraft": [], **diagnose_http_error(resp)}
    data = resp.json()
    acs = []
    for s in data.get("states") or []:
        # icao24, callsign, origin_country, time_position, last_contact,
        # longitude, latitude, baro_altitude, on_ground, velocity, true_track, ...
        raw = {
            "icao24": s[0],
            "callsign": (s[1] or "").strip(),
            "lon": s[5],
            "lat": s[6],
            "baro_altitude": None if s[7] is None else float(s[7]) / 0.3048,  # m → ft
            "geo_altitude_ft": None if len(s) < 14 or s[13] is None else float(s[13]) / 0.3048,
            "on_ground": s[8],
            "velocity": None if s[9] is None else float(s[9]) * 1.94384,  # m/s → kt
            "true_track": s[10],
        }
        n = _normalize_aircraft(raw, lat, lon, "opensky")
        if n:
            acs.append(n)
    return {
        "ok": True,
        "http_status": 200,
        "fuente": "opensky",
        "aircraft": acs,
        "count": len(acs),
        "fetched_at_madrid": _now_madrid(),
        "opensky_time": data.get("time"),
    }


def _fetch_airplanes_live_raw(client: httpx.Client, lat: float, lon: float, radius_nm: float) -> dict[str, Any]:
    url = f"https://api.airplanes.live/v2/point/{lat}/{lon}/{int(radius_nm)}"
    resp = client.get(url)
    if resp.status_code != 200:
        return {
            "ok": False,
            "http_status": resp.status_code,
            "fuente": "airplanes_live",
            "aircraft": [],
            "error": sanitize_detail(resp.text, 200),
            **diagnose_http_error(resp),
        }
    data = resp.json()
    acs = []
    for raw in data.get("ac") or []:
        n = _normalize_aircraft(raw, lat, lon, "airplanes_live")
        if n:
            acs.append(n)
    return {
        "ok": True,
        "http_status": 200,
        "fuente": "airplanes_live",
        "aircraft": acs,
        "count": len(acs),
        "fetched_at_madrid": _now_madrid(),
    }


def get_adsb(lat: float | None = None, lon: float | None = None, radius_nm: float = 50.0, force: bool = False) -> dict[str, Any]:
    lat = STATION["lat_deg"] if lat is None else lat
    lon = STATION["lon_deg"] if lon is None else lon
    if CACHE_FILE.exists() and not force:
        cached = json.loads(CACHE_FILE.read_text())
        age = time.time() - cached.get("_cached_at", 0)
        if age < 30 and cached.get("ok"):
            cached = dict(cached)
            cached["cache_hit"] = True
            cached["cache_age_s"] = round(age, 1)
            return cached

    with httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0), headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        result = _fetch_adsb_lol(client, lat, lon, radius_nm)
        fallbacks = [_fallback_row("adsb_lol", result)]
        if not result.get("ok"):
            os_res = _fetch_opensky(client, lat, lon, radius_nm)
            fallbacks.append(_fallback_row("opensky", os_res))
            if os_res.get("ok"):
                result = os_res
            else:
                al = _fetch_airplanes_live(client, lat, lon, radius_nm)
                fallbacks.append(_fallback_row("airplanes_live", al))
                result = al

    result["fallbacks_tried"] = fallbacks if "fallbacks" not in result else result.get("fallbacks_tried", fallbacks)
    # Always record that we tried adsb.lol first when ok
    if result.get("fuente") == "adsb_lol":
        result["fallbacks_tried"] = [_fallback_row("adsb_lol", result)]
    result["_cached_at"] = time.time()
    result["cache_hit"] = False
    result["station"] = {"lat_deg": lat, "lon_deg": lon, "coord_status": STATION["coord_status"]}
    result["radius_nm"] = radius_nm
    if result.get("ok"):
        result["aircraft"] = sorted(result.get("aircraft") or [], key=lambda a: a.get("dist_km") or 1e9)
        CACHE_FILE.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def _fallback_row(fuente: str, res: dict[str, Any]) -> dict[str, Any]:
    row = {"fuente": fuente, "http_status": res.get("http_status"), "ok": res.get("ok")}
    for k in ("detalle_error", "tipo_error", "requiere_api_key", "estado_proveedor"):
        if k in res and not res.get("ok"):
            row[k] = res[k]
    return row


def crosscheck(
    t_iso: str,
    az_deg: float,
    el_deg: float,
    radius_nm: float = 50.0,
    sep_deg_max: float = 0.5,
    dt_s_max: float = 5.0,
) -> dict[str, Any]:
    from .math_geo import angular_sep_azel_deg

    snap = get_adsb(radius_nm=radius_nm)
    matches = []
    for ac in snap.get("aircraft") or []:
        if ac.get("el_deg") is None or ac.get("on_ground"):
            continue
        sep = angular_sep_azel_deg(az_deg, el_deg, ac["az_deg"], ac["el_deg"])
        row = {
            **ac,
            "sep_deg": round(sep, 4),
            "within_cone": sep < sep_deg_max,
            "dt_s": "PENDIENTE_DE_VERIFICACION",  # snapshot time vs detection time needs synced clocks
            "dt_note": f"threshold ±{dt_s_max}s; station GNSS/NTP={False}",
        }
        if sep < sep_deg_max:
            matches.append(row)
    matches.sort(key=lambda r: r["sep_deg"])
    return {
        "ok": snap.get("ok", False),
        "fuente": snap.get("fuente", ""),
        "http_status": snap.get("http_status", ""),
        "fetched_at_madrid": snap.get("fetched_at_madrid", ""),
        "query": {"t": t_iso, "az_deg": az_deg, "el_deg": el_deg, "sep_deg_max": sep_deg_max},
        "matches": matches,
        "nearest_airborne": [
            a for a in (snap.get("aircraft") or [])
            if not a.get("on_ground") and a.get("el_deg") is not None and (a.get("alt_ft") or 0) > 0 and (a.get("el_deg") or -1) > 0
        ][:5],
        "ezy95fn_present": any(
            "EZY95FN" in (a.get("flight") or "").upper().replace(" ", "") for a in (snap.get("aircraft") or [])
        ),
    }


def _fetch_adsb_lol(client, lat, lon, radius_nm):
    try:
        return _fetch_adsb_lol_raw(client, lat, lon, radius_nm)
    except httpx.HTTPError as e:
        return {"ok": False, "http_status": f"error:{type(e).__name__}", "fuente": "adsb_lol", "aircraft": [], "error": sanitize_detail(str(e), 200), **diagnose_network_error(e)}


def _fetch_opensky(client, lat, lon, radius_nm):
    try:
        return _fetch_opensky_raw(client, lat, lon, radius_nm)
    except httpx.HTTPError as e:
        return {"ok": False, "http_status": f"error:{type(e).__name__}", "fuente": "opensky", "aircraft": [], "error": sanitize_detail(str(e), 200), **diagnose_network_error(e)}


def _fetch_airplanes_live(client, lat, lon, radius_nm):
    try:
        return _fetch_airplanes_live_raw(client, lat, lon, radius_nm)
    except httpx.HTTPError as e:
        return {"ok": False, "http_status": f"error:{type(e).__name__}", "fuente": "airplanes_live", "aircraft": [], "error": sanitize_detail(str(e), 200), **diagnose_network_error(e)}
