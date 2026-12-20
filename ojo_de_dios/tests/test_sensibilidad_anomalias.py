"""
Banco de pruebas offline de sensibilidad estadistica, exclusion multi-satelite,
endpoint POST /track/analyze y wrapper scripts/run_daily_verify.sh.
"""
from __future__ import annotations

import math
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ojo_de_dios import hypotheses as hy
from ojo_de_dios import tle as tle_mod
from ojo_de_dios.api import app
from ojo_de_dios.track_analysis import (
    analyze_track,
    great_circle_bearings_deg,
    great_circle_sep_deg,
)

ROOT = Path(__file__).resolve().parents[1]
CLIENT = TestClient(app)


# ---------------------------------------------------------------------------
# 1. Precision numerica de gran circulo (Vincenty esferico) y rumbos
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "az1,el1,az2,el2,expected",
    [
        (45.0, 30.0, 45.0, 30.0, 0.0),
        (120.0, 0.0, 120.001, 0.0, 0.001),
        (0.0, 0.0, 0.0, 0.001, 0.001),
        (0.0, 0.0, 90.0, 0.0, 90.0),
        (10.0, 0.0, 10.0, 90.0, 90.0),
        (0.0, 0.0, 180.0, 0.0, 180.0),
        (35.0, 25.0, 215.0, -25.0, 180.0),
    ],
)
def test_vincenty_gran_circulo_precision(az1, el1, az2, el2, expected):
    got = great_circle_sep_deg(az1, el1, az2, el2)
    assert math.isclose(got, expected, rel_tol=1e-9, abs_tol=1e-9), f"got={got} expected={expected}"


def test_rumbos_gran_circulo_coincidentes_y_ecuador():
    assert great_circle_bearings_deg(10.0, 20.0, 10.0, 20.0) == (None, None)
    b1, b2 = great_circle_bearings_deg(0.0, 0.0, 90.0, 0.0)
    assert b1 is not None and b2 is not None
    assert math.isclose(b1, 90.0, abs_tol=1e-6)
    assert math.isclose(b2, 90.0, abs_tol=1e-6)


# ---------------------------------------------------------------------------
# 2. Pista lineal suave dentro de 3*sigma -> desviacion_medible: False
# ---------------------------------------------------------------------------
def _make_linear_track(n: int = 6, sigma: float = 0.05, r_m: float | None = None, sr_m: float | None = None):
    t0 = datetime(2026, 12, 20, 6, 0, 0, tzinfo=timezone.utc)
    # Perturbaciones diminutas (< 0.2 sigma) sobre trayectoria lineal suave
    jitter = [0.0, 0.005, -0.004, 0.003, -0.005, 0.002]
    pts = []
    for i in range(n):
        pt = {
            "t_utc": (t0 + timedelta(seconds=2 * i)).isoformat().replace("+00:00", "Z"),
            "az_deg": 100.0 + 0.4 * i + jitter[i % len(jitter)],
            "el_deg": 35.0 + 0.2 * i - 0.5 * jitter[i % len(jitter)],
            "sigma_az_deg": sigma,
            "sigma_el_deg": sigma,
        }
        if r_m is not None:
            pt["r_medido_m"] = r_m
        if sr_m is not None:
            pt["sigma_r_m"] = sr_m
        pts.append(pt)
    return pts


def test_pista_lineal_suave_dentro_3sigma():
    pts = _make_linear_track(n=6, sigma=0.05)
    res = analyze_track(pts)
    assert res["n_puntos"] == 6
    assert res["desviacion_medible"] is False
    assert res["sigma_calibrado"] is False
    assert res["anomaly_claim"] is False
    assert res["ajuste_lineal_tangente"]["dof"] == 8
    assert res["ajuste_lineal_tangente"]["max_z_sigma"] < 3.0
    assert res["omega_r_calculado"] is False


# ---------------------------------------------------------------------------
# 3. Pista sintetica con maniobra brusca (> 3*sigma) -> E2 max, sin FANI
# ---------------------------------------------------------------------------
def test_pista_maniobra_brusca_gt_3sigma_tope_e2_sin_fani(monkeypatch):
    monkeypatch.setattr(hy, "crosscheck_satellites_at", lambda *a, **k: {
        "ok": True, "fuente": "test_stations", "satelites_evaluados": 10, "matches": [], "best": None
    })
    monkeypatch.setattr(hy, "check_h3", lambda *a, **k: {"matched": False, "hits": []})

    t0 = datetime(2026, 12, 20, 6, 10, 0, tzinfo=timezone.utc)
    # 5 puntos: 3 en linea recta hacia el este y luego quiebro brusco de ~90 grados hacia arriba
    pts = [
        {"t_utc": (t0 + timedelta(seconds=0)).isoformat().replace("+00:00", "Z"), "az_deg": 150.0, "el_deg": 40.0, "sigma_az_deg": 0.02, "sigma_el_deg": 0.02},
        {"t_utc": (t0 + timedelta(seconds=1)).isoformat().replace("+00:00", "Z"), "az_deg": 151.0, "el_deg": 40.0, "sigma_az_deg": 0.02, "sigma_el_deg": 0.02},
        {"t_utc": (t0 + timedelta(seconds=2)).isoformat().replace("+00:00", "Z"), "az_deg": 152.0, "el_deg": 40.0, "sigma_az_deg": 0.02, "sigma_el_deg": 0.02},
        {"t_utc": (t0 + timedelta(seconds=3)).isoformat().replace("+00:00", "Z"), "az_deg": 152.0, "el_deg": 41.5, "sigma_az_deg": 0.02, "sigma_el_deg": 0.02},
        {"t_utc": (t0 + timedelta(seconds=4)).isoformat().replace("+00:00", "Z"), "az_deg": 152.0, "el_deg": 43.0, "sigma_az_deg": 0.02, "sigma_el_deg": 0.02},
    ]
    out = hy.evaluate_track({"id": "sim_maniobra", "origen": "simulacion", "points": pts})
    assert out["desviacion_medible"] is True
    assert out["track"]["ajuste_lineal_tangente"]["max_z_sigma"] > 3.0
    assert out["track"]["cinematica"]["max_cambio_rumbo_deg"] > 60.0
    assert out["evidencia"] == "E2"
    assert out["anomaly_claim"] is False
    assert out["sigma_calibrado"] is False
    assert "desviacion_cinematica_gt_3sigma_sigma_no_calibrado" in out["banderas"]


# ---------------------------------------------------------------------------
# 4. Regla estricta de omega * R
# ---------------------------------------------------------------------------
def test_regla_estricta_omega_r():
    # Sin r_medido_m -> bloqueado
    res_no_r = analyze_track(_make_linear_track(n=4, sigma=0.05))
    assert res_no_r["omega_r_calculado"] is False
    assert res_no_r["omega_r"]["v_tangencial_m_s"] is None

    # Con r_medido_m pero sin sigma_r_m -> bloqueado (no inventar sigma_R)
    res_no_sr = analyze_track(_make_linear_track(n=4, sigma=0.05, r_m=5000.0, sr_m=None))
    assert res_no_sr["omega_r_calculado"] is False
    assert res_no_sr["omega_r"]["v_tangencial_m_s"] is None

    # Con r_medido_m > 0 y sigma_r_m > 0 -> calculado con propagacion de error
    res_ok = analyze_track(_make_linear_track(n=4, sigma=0.05, r_m=10000.0, sr_m=200.0))
    assert res_ok["omega_r_calculado"] is True
    vt = res_ok["omega_r"]["v_tangencial_m_s"]
    svt = res_ok["omega_r"]["sigma_v_tangencial_m_s"]
    omega_rad = res_ok["cinematica"]["omega_fit_rad_s"]
    assert vt is not None and svt is not None
    assert math.isclose(vt, omega_rad * 10000.0, rel_tol=1e-3)
    assert svt > 0.0


# ---------------------------------------------------------------------------
# 5. Exclusion H1 (ADS-B), silencio ADS-B (nunca anomalia) y H2 multi-satelite
# ---------------------------------------------------------------------------
def test_exclusion_h1_adsb_y_silencio_adsb(monkeypatch):
    monkeypatch.setattr(hy, "crosscheck_satellites_at", lambda *a, **k: {
        "ok": True, "fuente": "test_stations", "satelites_evaluados": 12, "matches": [], "best": None
    })
    monkeypatch.setattr(hy, "check_h3", lambda *a, **k: {"matched": False, "hits": []})

    now = datetime.now(timezone.utc)
    pts = [
        {"t_utc": (now - timedelta(seconds=6)).isoformat().replace("+00:00", "Z"), "az_deg": 90.0, "el_deg": 20.0, "sigma_az_deg": 0.05, "sigma_el_deg": 0.05},
        {"t_utc": (now - timedelta(seconds=3)).isoformat().replace("+00:00", "Z"), "az_deg": 90.5, "el_deg": 20.1, "sigma_az_deg": 0.05, "sigma_el_deg": 0.05},
        {"t_utc": now.isoformat().replace("+00:00", "Z"), "az_deg": 91.0, "el_deg": 20.2, "sigma_az_deg": 0.05, "sigma_el_deg": 0.05},
    ]

    # Caso A: match ADS-B -> excluido por H1
    monkeypatch.setattr(hy, "adsb_crosscheck", lambda **k: {
        "ok": True, "fuente": "adsb_lol_test", "matches": [{"flight": "VLG1234", "sep_deg": 0.12}]
    })
    out_hit = hy.evaluate_track({"id": "obs_avion", "origen": "observacion_optica", "points": pts})
    assert out_hit["hipotesis"]["h1"] is True
    assert out_hit["excluido_por"] == "h1"
    assert out_hit["resultado"] == "aeronave_identificada"
    assert out_hit["anomaly_claim"] is False

    # Caso B: silencio ADS-B -> H1 indeterminado, NUNCA anomalia
    monkeypatch.setattr(hy, "adsb_crosscheck", lambda **k: {
        "ok": True, "fuente": "adsb_lol_test", "matches": []
    })
    out_sil = hy.evaluate_track({"id": "obs_silencio", "origen": "observacion_optica", "points": pts})
    assert out_sil["hipotesis"]["h1"] == "indeterminado"
    assert out_sil["detalles"]["h1"]["silencio_adsb_es_anomalia"] is False
    assert out_sil["anomaly_claim"] is False
    assert out_sil["resultado"] == "no_identificado_insuficiente"


def test_exclusion_h2_catalogo_multisat_simulado(monkeypatch):
    monkeypatch.setattr(hy, "check_h3", lambda *a, **k: {"matched": False, "hits": []})
    monkeypatch.setattr(hy, "crosscheck_satellites_at", lambda *a, **k: {
        "ok": True,
        "fuente": "celestrak_stations",
        "satelites_evaluados": 34,
        "matches": [{
            "norad": 48274,
            "name": "CSS (TIANHE)",
            "sep_min_deg": 0.08,
            "dt_s_at_min": 0,
            "sat_az_deg": 100.8,
            "sat_el_deg": 35.4,
            "range_km": 620.0,
            "sat_sunlit": True,
        }],
        "best": None,
    })

    pts = _make_linear_track(n=4, sigma=0.05)
    out = hy.evaluate_track({"id": "sim_css", "origen": "sintetica_desde_catalogo", "points": pts})
    assert out["hipotesis"]["h2"] is True
    assert out["excluido_por"] == "h2"
    assert out["resultado"] == "satelite_identificado"
    assert out["detalles"]["h2"]["norad"] == 48274
    assert out["detalles"]["h2"]["satelites_evaluados"] == 34
    assert out["evidencia"] == "E2"
    assert out["anomaly_claim"] is False


def test_parse_tle_catalog_y_fallback_iss(monkeypatch):
    fixture_text = (ROOT / "tests" / "fixtures" / "iss_tle_epoch_20261104.txt").read_text()
    parsed = tle_mod._parse_tle_catalog(fixture_text)
    assert len(parsed) == 1
    assert parsed[0]["norad"] == 25544

    # Simular fallo de red en stations -> fallback limpio a solo ISS
    class _FailClient:
        def __init__(self, *a, **k):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def get(self, *a, **k):
            raise tle_mod.httpx.ConnectError("offline_test")

    if tle_mod.STATIONS_CACHE_FILE.exists():
        tle_mod.STATIONS_CACHE_FILE.unlink()
    monkeypatch.setattr(tle_mod.httpx, "Client", _FailClient)
    monkeypatch.setattr(tle_mod, "fetch_celestrak_tle", lambda norad=25544, force=False: {
        "ok": True, "fuente": "test_local", "tle_text": fixture_text, "cache_hit": True
    })
    res = tle_mod.fetch_celestrak_stations(force=True)
    assert res["ok"] is True
    assert res["fuente"] == "fallback_solo_iss"
    assert res["count"] == 1
    assert res["satellites"][0]["norad"] == 25544


# ---------------------------------------------------------------------------
# 6. Endpoint POST /track/analyze (200 valido y 422 invalido)
# ---------------------------------------------------------------------------
def test_endpoint_track_analyze_valido_e_invalido(monkeypatch):
    monkeypatch.setattr(hy, "crosscheck_satellites_at", lambda *a, **k: {
        "ok": True, "fuente": "test_stations", "satelites_evaluados": 5, "matches": [], "best": None
    })
    monkeypatch.setattr(hy, "check_h3", lambda *a, **k: {"matched": False, "hits": []})

    # Valido (200)
    r_ok = CLIENT.post("/track/analyze", json={
        "id": "api_valid",
        "origen": "simulacion",
        "points": _make_linear_track(n=4, sigma=0.05),
    })
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["anomaly_claim"] is False
    assert body["evidencia"] == "E2"
    assert body["sigma_calibrado"] is False
    assert body["omega_r_calculado"] is False

    # Menos de 2 puntos -> 422
    r_1pt = CLIENT.post("/track/analyze", json={
        "origen": "simulacion",
        "points": _make_linear_track(n=1, sigma=0.05),
    })
    assert r_1pt.status_code == 422

    # Angulo fuera de rango -> 422
    bad_ang = _make_linear_track(n=2, sigma=0.05)
    bad_ang[0]["el_deg"] = 95.0
    assert CLIENT.post("/track/analyze", json={"origen": "simulacion", "points": bad_ang}).status_code == 422

    # Timestamps desordenados -> 422
    bad_ts = _make_linear_track(n=2, sigma=0.05)
    bad_ts[0]["t_utc"], bad_ts[1]["t_utc"] = bad_ts[1]["t_utc"], bad_ts[0]["t_utc"]
    assert CLIENT.post("/track/analyze", json={"origen": "simulacion", "points": bad_ts}).status_code == 422

    # sigma <= 0 -> 422
    bad_sig = _make_linear_track(n=2, sigma=0.05)
    bad_sig[1]["sigma_az_deg"] = 0.0
    assert CLIENT.post("/track/analyze", json={"origen": "simulacion", "points": bad_sig}).status_code == 422


# ---------------------------------------------------------------------------
# 7. Verificacion sintactica de scripts/run_daily_verify.sh (bash -n)
# ---------------------------------------------------------------------------
def test_run_daily_verify_sh_sintaxis():
    sh = ROOT / "scripts" / "run_daily_verify.sh"
    assert sh.exists()
    r = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True, timeout=15)
    assert r.returncode == 0, f"bash -n fallo: {r.stderr}"
