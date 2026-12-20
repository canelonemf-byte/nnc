"""Pruebas de precisión geodésica, protocolo HTTP/CORS y validaciones API para NNC / Ojo de Dios.

Autoría: Lázaro López Paz, El Prat de Llobregat, Barcelona, España (ORCID 0000-0001-8601-1963), con asistencia de IA.
Licencia: MIT.
"""
from __future__ import annotations

import io
import math

import pytest
from fastapi.testclient import TestClient

from api import health as api_health
from api._common import send
from ojo_de_dios.api import app as ojo_app
from ojo_de_dios.math_geo import ecef_to_enu_azel, haversine_km, wgs84_to_ecef


class _FakeHandler:
    def __init__(self, origin: str = ""):
        self.headers = {"Origin": origin} if origin else {}
        self.status = None
        self.out_headers: dict[str, str] = {}
        self.wfile = io.BytesIO()

    def send_response(self, code: int):
        self.status = code

    def send_header(self, k: str, v: str):
        self.out_headers[k] = v

    def end_headers(self):
        pass


def test_send_204_sin_cuerpo_y_nosniff():
    h = _FakeHandler("https://quartz-trail-summit-turbo.grok.me")
    send(h, 204, {"ignored": True})
    assert h.status == 204
    assert h.wfile.getvalue() == b""
    assert h.out_headers["Content-Length"] == "0"
    assert h.out_headers["X-Content-Type-Options"] == "nosniff"
    assert h.out_headers["Access-Control-Allow-Origin"] == "https://quartz-trail-summit-turbo.grok.me"


def test_api_health_soporta_options_y_get():
    h_opt = _FakeHandler("https://quartz-trail-summit-turbo.grok.me")
    api_health.handler.do_OPTIONS(h_opt)
    assert h_opt.status == 204
    assert h_opt.wfile.getvalue() == b""

    h_get = _FakeHandler()
    api_health.handler.do_GET(h_get)
    assert h_get.status == 200
    body = h_get.wfile.getvalue().decode("utf-8")
    assert "0000-0001-8601-1963" in body
    assert '"status": "ok"' in body


def test_wgs84_to_ecef_validaciones_estrictas():
    with pytest.raises(ValueError):
        wgs84_to_ecef(95.0, 2.0, 10.0)
    with pytest.raises(ValueError):
        wgs84_to_ecef(41.3, 185.0, 10.0)
    with pytest.raises(ValueError):
        wgs84_to_ecef(float("nan"), 2.0, 10.0)
    with pytest.raises(ValueError):
        wgs84_to_ecef(41.3, 2.0, float("inf"))

    # Coordenadas válidas de El Prat de Llobregat
    e = wgs84_to_ecef(41.3278, 2.0947, 5.0)
    assert math.isfinite(e["x_m"]) and e["x_m"] > 4.7e6
    enu = ecef_to_enu_azel(41.3278, 2.0947, 5.0, 41.3278, 2.0947, 1005.0)
    assert pytest.approx(enu["el_deg"], abs=1e-4) == 90.0
    assert pytest.approx(enu["slant_m"], abs=1e-2) == 1000.0
    assert haversine_km(41.3278, 2.0947, 41.3278, 2.0947) == 0.0


def test_ojo_api_valida_norad_y_wind_drift():
    client = TestClient(ojo_app)
    r_bad_norad = client.post("/api/v1/hypotheses/check", json={
        "az_deg": 100.0, "el_deg": 30.0, "norad_hint": -1,
    })
    assert r_bad_norad.status_code == 422

    r_bad_wind = client.post("/api/v1/hypotheses/check", json={
        "az_deg": 100.0, "el_deg": 30.0, "wind_drift_error_pct": -5.0,
    })
    assert r_bad_wind.status_code == 422

    r_status = client.get("/api/v1/status")
    assert r_status.status_code == 200
    assert r_status.json()["proyecto"] == "ojo_de_dios_nnc"
