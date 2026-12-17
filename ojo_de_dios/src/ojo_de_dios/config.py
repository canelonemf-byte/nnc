"""Station and threshold configuration for Ojo de Dios / NNC Consola v2."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# El Prat de Llobregat — approx town centre, NOT a surveyed station position.
STATION: dict[str, Any] = {
    "name": "El Prat de Llobregat (approx)",
    "lat_deg": 41.3275,
    "lon_deg": 2.0950,
    "h_m": 10.0,
    "h_datum": "aprox_sobre_nivel_del_mar_no_elipsoidal",
    "geoid_n_m": 49.0,  # EGM96 aprox. Barcelona; PENDIENTE_DE_VERIFICACION
    "h_ell_m": 59.0,  # h_m + geoid_n_m (WGS84 elipsoidal aprox.)
    "coord_status": "PENDIENTE_DE_VERIFICACION",
    "coord_note": "Approximate town-centre WGS84; not a real surveyed NNC station.",
    "timezone": "Europe/Madrid",
}


STATION_FILE = DATA_DIR / "state" / "station.json"
_STATION_DEFAULTS: dict[str, Any] = dict(STATION)


def load_station_override(path: Path | str | None = None) -> dict[str, Any]:
    """Load measured station coordinates from data/state/station.json, if present and valid.

    Expected format (to be provided by Lazaro Lopez Paz once the station is surveyed):

        {
          "lat": 41.3xxx,              # grados decimales WGS84, -90..90
          "lon": 2.0xxx,               # grados decimales WGS84, -180..180
          "h_ell_m": 5x.x,             # altura ELIPSOIDAL WGS84 en metros (alias aceptado: "altura_elipsoidal_m")
          "origen": "...",             # quien/que aporto la medida
          "metodo_medida": "...",      # p.ej. GNSS diferencial, nivelacion + geoide declarado
          "verificado": true           # solo true si la medida es real y verificada
        }

    The override is applied ONLY if the file exists, parses as a JSON object, has
    verificado == true, finite lat/lon in range, a finite ellipsoidal height, and non-empty
    origen and metodo_medida. Otherwise (file absent, invalid, or not verified) the
    approximate defaults are kept with coord_status = "PENDIENTE_DE_VERIFICACION".
    A plain "altura" without an explicit ellipsoidal datum is NOT accepted (datum ambiguity).
    Mutates STATION in place so modules that imported it see the change.
    Returns a small report {"aplicado": bool, "motivo": str, "archivo": str}.
    """
    p = Path(path) if path is not None else STATION_FILE
    STATION.clear()
    STATION.update(_STATION_DEFAULTS)
    rep = {"aplicado": False, "archivo": str(p), "motivo": ""}
    if not p.exists():
        rep["motivo"] = "sin_archivo_station_json"
        return rep
    try:
        d = json.loads(p.read_text())
    except Exception as e:  # noqa: BLE001
        rep["motivo"] = f"json_invalido:{type(e).__name__}"
        return rep
    if not isinstance(d, dict):
        rep["motivo"] = "no_es_objeto_json"
        return rep
    if d.get("verificado") is not True:
        rep["motivo"] = "no_marcado_verificado"
        return rep

    def _num(v):
        if isinstance(v, bool):
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if math.isfinite(f) else None

    lat, lon = _num(d.get("lat")), _num(d.get("lon"))
    h = _num(d.get("h_ell_m")) if d.get("h_ell_m") is not None else _num(d.get("altura_elipsoidal_m"))
    origen = str(d.get("origen") or "").strip()
    metodo = str(d.get("metodo_medida") or "").strip()
    if lat is None or not -90.0 <= lat <= 90.0 or lon is None or not -180.0 <= lon <= 180.0:
        rep["motivo"] = "lat_lon_invalidas"
        return rep
    if h is None:
        rep["motivo"] = "altura_elipsoidal_ausente_o_invalida"
        return rep
    if not origen or not metodo:
        rep["motivo"] = "origen_o_metodo_medida_ausente"
        return rep
    STATION.update({
        "name": str(d.get("name") or "Estacion NNC (coordenadas medidas)"),
        "lat_deg": lat,
        "lon_deg": lon,
        "h_ell_m": h,
        "h_datum": "wgs84_elipsoidal_medido",
        "coord_status": "MEDIDA_VERIFICADA",
        "coord_note": "Coordenadas medidas cargadas desde station.json (verificado=true).",
        "coord_origen": origen,
        "coord_metodo_medida": metodo,
        "coord_fuente": "data/state/station.json",
    })
    rep.update({"aplicado": True, "motivo": "coordenadas_medidas_verificadas"})
    return rep


STATION_LOAD = load_station_override()

HARDWARE: dict[str, Any] = {
    "camaras": 1,
    "camaras_duales": False,
    "baseline_m": None,
    "gnss": False,
    "gnss_pps": False,
    "ntp": False,
    "espectro": False,
    "polarimetria": False,
    "lora": False,
    "rtl_sdr_1090": False,
}

# Deterministic exclusion thresholds (initial; mark for calibration).
THRESHOLDS: dict[str, Any] = {
    "h1_sep_deg": 0.5,
    "h1_dt_s": 5.0,
    "h2_sep_deg": 0.3,
    "h2_dt_s": 3.0,
    "h3_sep_deg": 0.2,
    "h4_wind_tol": 0.20,  # ±20%
    "h6_max_duration_s": 3.0,
    "h_kin_accel_g": 50.0,
    "thresholds_status": "PENDIENTE_DE_VERIFICACION",
}

METEO_CACHE_S = 15 * 60
TLE_CACHE_S = 6 * 60 * 60
ADSB_CACHE_S = 30
USER_AGENT = "OjoDeDiosNNC/2.0 (ElPrat; research; local-dev)"

EVIDENCE_RULES = {
    "E0": "sin datos validos",
    "E1": "observacion unica no corroborada",
    "E2": "simulacion o modelo sin medida",
    "E3": "medida un sensor con tiempo sincronizado",
    "E4": "multisensor (2 camaras + GNSS/NTP)",
    "E5": "multisensor + fuente independiente",
    "E6": "replicada y revisada externamente",
}


@dataclass
class RuntimeState:
    """Mutable runtime flags recorded at boot / probe time."""

    modo: str = "experimento"  # or simulacion when forced
    sources_last: dict[str, Any] = field(default_factory=dict)
    live_probes: dict[str, Any] = field(default_factory=dict)


STATE = RuntimeState()
