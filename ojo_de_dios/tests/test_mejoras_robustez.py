"""Regresion de las 4 mejoras locales (offline: respuestas y archivos simulados)."""
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
_VENV_PY = ROOT / ".venv" / "bin" / "python"
# En CI (GitHub Actions) no existe .venv: se usa el interprete que ejecuta pytest.
HELP_PY = _VENV_PY if _VENV_PY.exists() else Path(sys.executable)


def _load_daily(tmp_path):
    """Load scripts/daily_verify.py with ROOT redirected to tmp_path (no real data touched)."""
    spec = importlib.util.spec_from_file_location("daily_verify_test", ROOT / "scripts" / "daily_verify.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.ROOT = tmp_path
    mod.RUNS = tmp_path / "data" / "runs"
    mod.STATE = tmp_path / "data" / "state" / "daily_state.json"
    mod.ENV = {**mod.ENV, "PYTHONPATH": str(ROOT / "src")}
    return mod


def _fallos(tmp_path):
    d = tmp_path / "data" / "runs"
    return sorted(d.glob("daily_*_FALLO.json")) if d.exists() else []


# ---------------- Mejora 1: robustez daily_verify ----------------
def test_daily_verify_help_exit_0_sin_ejecutar():
    before = set((ROOT / "data" / "runs").glob("*"))
    for flag in ("--help", "-h"):
        r = subprocess.run([str(HELP_PY), str(ROOT / "scripts" / "daily_verify.py"), flag],
                           cwd=ROOT, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0
        assert "usage" in r.stdout.lower()
    assert set((ROOT / "data" / "runs").glob("*")) == before


def test_daily_verify_preflight_interprete_inexistente(tmp_path, monkeypatch, capsys):
    dv = _load_daily(tmp_path)
    monkeypatch.setattr(dv, "PY", str(tmp_path / "no_venv" / "bin" / "python"))
    monkeypatch.setattr(dv, "main", lambda *a, **k: pytest.fail("main no debe ejecutarse"))
    assert dv.cli([]) == 3
    fs = _fallos(tmp_path)
    assert len(fs) == 1
    j = json.loads(fs[0].read_text())
    assert j["estado"] == "FALLO" and j["fase"] == "preflight" and j["exit_code"] == 3
    assert j["motivo"]["motivo"] == "interprete_inexistente"
    assert "preflight" in capsys.readouterr().err
    assert not (tmp_path / "data" / "state" / "daily_state.json").exists()


def test_daily_verify_preflight_modulos_faltantes(tmp_path, monkeypatch):
    dv = _load_daily(tmp_path)
    fake = tmp_path / "fakepy"
    fake.write_text("#!/bin/sh\necho '{\"python\": \"x\", \"faltan\": {\"skyfield\": \"ModuleNotFoundError: skyfield\"}}'\n")
    fake.chmod(0o755)
    monkeypatch.setattr(dv, "PY", str(fake))
    pf = dv.preflight()
    assert pf["ok"] is False and pf["motivo"] == "modulos_no_importables"
    assert "skyfield" in pf["modulos_faltantes"]


def test_daily_verify_preflight_ok_con_venv_real():
    spec = importlib.util.spec_from_file_location("daily_verify_pf", ROOT / "scripts" / "daily_verify.py")
    dv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dv)
    if not Path(dv.PY).exists():
        pytest.skip(".venv ausente")
    assert dv.preflight()["ok"] is True


def test_daily_verify_excepcion_no_capturada(tmp_path, monkeypatch, capsys):
    dv = _load_daily(tmp_path)
    monkeypatch.setattr(dv, "preflight", lambda *a, **k: {"ok": True})

    def boom(*a, **k):
        raise RuntimeError("fallo simulado")

    monkeypatch.setattr(dv, "main", boom)
    assert dv.cli([]) == 2
    fs = _fallos(tmp_path)
    assert len(fs) == 1
    j = json.loads(fs[0].read_text())
    assert j["fase"] == "ejecucion" and j["exit_code"] == 2
    assert j["motivo"]["tipo_error"] == "RuntimeError" and "fallo simulado" in j["motivo"]["mensaje"]
    assert "Traceback" in j["motivo"]["traceback"]
    assert "RuntimeError" in capsys.readouterr().err


def test_daily_verify_api_row_incluye_diagnostico_sin_cambiar_ok():
    spec = importlib.util.spec_from_file_location("daily_verify_row", ROOT / "scripts" / "daily_verify.py")
    dv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dv)
    base = dv.api_row({"api": "met_norway", "ok": True, "http_status": 200, "fuente": "met_norway", "time_madrid": "t"})
    assert set(base) == {"api", "ok", "http_status", "fuente", "time_madrid"}
    row = dv.api_row({"api": "airplanes_live", "ok": False, "http_status": 403, "detalle_error": "Missing or invalid API key",
                      "requiere_api_key": True, "estado_proveedor": "requiere_api_key"})
    assert row["ok"] is False and row["requiere_api_key"] is True and row["detalle_error"] == "Missing or invalid API key"


# ---------------- Mejora 2: meteo por pase ----------------
def _fc():
    return {
        "ok": True, "fuente": "open_meteo", "fetched_at_madrid": "2026-12-17T20:00:00+01:00",
        "horas": {
            "2026-12-18T05:00": {"cloud_cover": 80, "cloud_cover_low": 10, "cloud_cover_mid": 20, "cloud_cover_high": 70},
            "2026-12-18T06:00": {"cloud_cover": 25, "cloud_cover_low": 0, "cloud_cover_mid": 5, "cloud_cover_high": 25},
        },
    }


def test_cloud_forecast_at_hora_mas_cercana():
    from ojo_de_dios import meteo
    m = meteo.cloud_forecast_at(_fc(), "2026-12-18T05:40:26Z")
    assert m["hora_pronostico_utc"] == "2026-12-18T06:00Z" and m["cloud_cover_pct"] == 25.0
    assert m["naturaleza"] == "modelo_pronostico_no_observacion" and m["fuente"] == "open_meteo"
    assert m["consultado_madrid"]
    m2 = meteo.cloud_forecast_at(_fc(), "2026-12-18T05:10:00Z")
    assert m2["hora_pronostico_utc"] == "2026-12-18T05:00Z"


def test_cloud_forecast_at_sin_dato():
    from ojo_de_dios import meteo
    assert meteo.cloud_forecast_at(_fc(), "2026-12-19T05:40:26Z") is None  # fuera de rango (>30 min)
    assert meteo.cloud_forecast_at({"ok": False, "horas": {}}, "2026-12-18T05:40:26Z") is None
    fc = _fc()
    fc["horas"]["2026-12-18T06:00"]["cloud_cover"] = None
    assert meteo.cloud_forecast_at(fc, "2026-12-18T05:50:00Z") is None


def test_hourly_forecast_fallo_api_sin_cache(monkeypatch, tmp_path):
    from ojo_de_dios import meteo
    monkeypatch.setattr(meteo, "HOURLY_CACHE_FILE", tmp_path / "h.json")

    def boom(request):
        raise httpx.ConnectError("simulado", request=request)

    real = httpx.Client
    monkeypatch.setattr(meteo.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(boom)))
    out = meteo.get_hourly_cloud_forecast(41.3, 2.1)
    assert out["ok"] is False and out["http_status"] == "error:ConnectError" and out["horas"] == {}


def test_hourly_forecast_mock_ok_y_cache(monkeypatch, tmp_path):
    from ojo_de_dios import meteo
    monkeypatch.setattr(meteo, "HOURLY_CACHE_FILE", tmp_path / "h.json")
    calls = {"n": 0}

    def ok(request):
        calls["n"] += 1
        assert request.url.params["timezone"] == "UTC"
        assert "cloud_cover_high" in request.url.params["hourly"]
        return httpx.Response(200, json={"hourly": {"time": ["2026-12-18T06:00"], "cloud_cover": [12],
                                                    "cloud_cover_low": [0], "cloud_cover_mid": [0], "cloud_cover_high": [12]}})

    real = httpx.Client
    monkeypatch.setattr(meteo.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(ok)))
    a = meteo.get_hourly_cloud_forecast(41.3, 2.1)
    b = meteo.get_hourly_cloud_forecast(41.3, 2.1)
    assert a["ok"] and a["naturaleza"] == "modelo_pronostico_no_observacion"
    assert b["cache_hit"] is True and calls["n"] == 1


def _passes():
    return [
        {"clase": "potencialmente_visible_optico", "visible_start_utc": "2026-12-18T05:40:26Z", "culm_utc": "2026-12-18T05:40:01Z",
         "meteo": "incertidumbre_meteo_sin_dato"},
        {"clase": "potencialmente_visible_optico", "visible_start_utc": "2026-12-19T05:40:26Z", "culm_utc": "2026-12-19T05:40:01Z",
         "meteo": "incertidumbre_meteo_sin_dato"},
        {"clase": "solo_geometrico", "culm_utc": "2026-12-18T04:03:01Z", "meteo": ""},
    ]


def test_attach_pass_meteo_con_dato(monkeypatch):
    from ojo_de_dios import meteo, tle
    monkeypatch.setattr(meteo, "get_hourly_cloud_forecast", lambda *a, **k: _fc())
    ps = _passes()
    s = tle._attach_pass_meteo(ps, "potencialmente_visible_optico", 41.3, 2.1)
    assert ps[0]["meteo"] == "incertidumbre_meteo_nubosidad_25_pct_pronostico"
    assert ps[0]["meteo_detalle"]["naturaleza"] == "modelo_pronostico_no_observacion"
    assert ps[1]["meteo"] == "incertidumbre_meteo_sin_dato" and "meteo_detalle" not in ps[1]
    assert ps[2]["meteo"] == ""
    assert s["con_dato"] == 1 and s["sin_dato"] == 1


def test_attach_pass_meteo_fallo_api(monkeypatch):
    from ojo_de_dios import meteo, tle
    monkeypatch.setattr(meteo, "get_hourly_cloud_forecast",
                        lambda *a, **k: {"ok": False, "http_status": "error:ConnectTimeout", "horas": {}, "error": "x"})
    ps = _passes()
    s = tle._attach_pass_meteo(ps, "potencialmente_visible_optico", 41.3, 2.1)
    assert all(p["meteo"] == "incertidumbre_meteo_sin_dato" for p in ps[:2])
    assert s["ok"] is False and s["sin_dato"] == 2


def test_attach_pass_meteo_excepcion(monkeypatch):
    from ojo_de_dios import meteo, tle

    def boom(*a, **k):
        raise ValueError("simulado")

    monkeypatch.setattr(meteo, "get_hourly_cloud_forecast", boom)
    ps = _passes()
    tle._attach_pass_meteo(ps, "potencialmente_visible_optico", 41.3, 2.1)
    assert ps[0]["meteo"] == "incertidumbre_meteo_sin_dato"


# ---------------- Mejora 3: diagnostico ADS-B ----------------
def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_adsb_airplanes_live_403_api_key():
    from ojo_de_dios import adsb

    def h(request):
        return httpx.Response(403, json={"message": "Missing or invalid API key"})

    with _client(h) as c:
        r = adsb._fetch_airplanes_live(c, 41.3, 2.1, 50)
    assert r["ok"] is False and r["http_status"] == 403
    assert r["detalle_error"] == "Missing or invalid API key"
    assert r["requiere_api_key"] is True and r["estado_proveedor"] == "requiere_api_key"


def test_adsb_distingue_timeouts_y_connect_error():
    from ojo_de_dios import adsb
    seen = {}
    for exc_cls in (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ConnectError):
        def h(request, exc_cls=exc_cls):
            raise exc_cls("simulado", request=request)

        with _client(h) as c:
            r = adsb._fetch_opensky(c, 41.3, 2.1, 50)
        seen[exc_cls.__name__] = r
        assert r["http_status"] == f"error:{exc_cls.__name__}" and r["tipo_error"] == exc_cls.__name__
        assert r["requiere_api_key"] is False
    assert seen["ConnectTimeout"]["estado_proveedor"] == "timeout_red"
    assert seen["ReadTimeout"]["estado_proveedor"] == "timeout_red"
    assert seen["ConnectError"]["estado_proveedor"] == "error_conexion"


def test_adsb_sanitize_redacta_credenciales():
    from ojo_de_dios import adsb
    s = adsb.sanitize_detail("fallo api_key=ABC123XYZ&x=1 " + "a" * 500)
    assert "ABC123XYZ" not in s and "<redacted>" in s and len(s) <= 160


def test_adsb_fallbacks_registran_detalle(monkeypatch, tmp_path):
    from ojo_de_dios import adsb
    monkeypatch.setattr(adsb, "CACHE_FILE", tmp_path / "adsb.json")

    def h(request):
        host = request.url.host
        if "opensky" in host:
            raise httpx.ConnectTimeout("simulado", request=request)
        if "airplanes.live" in host:
            return httpx.Response(403, json={"message": "Missing or invalid API key"})
        return httpx.Response(500, text="boom")

    real = httpx.Client
    monkeypatch.setattr(adsb.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(h)))
    out = adsb.get_adsb(force=True)
    fb = {f["fuente"]: f for f in out["fallbacks_tried"]}
    assert fb["opensky"]["tipo_error"] == "ConnectTimeout"
    assert fb["airplanes_live"]["requiere_api_key"] is True
    assert fb["adsb_lol"]["http_status"] == 500
    assert out["ok"] is False


# ---------------- Mejora 4: coordenadas medidas opcionales ----------------
def test_station_sin_archivo_mantiene_pendiente(tmp_path):
    from ojo_de_dios import config
    try:
        rep = config.load_station_override(tmp_path / "station.json")
        assert rep["aplicado"] is False and rep["motivo"] == "sin_archivo_station_json"
        assert config.STATION["coord_status"] == "PENDIENTE_DE_VERIFICACION"
        assert config.STATION["lat_deg"] == 41.3275 and config.STATION["lon_deg"] == 2.095 and config.STATION["h_ell_m"] == 59.0
    finally:
        config.load_station_override(tmp_path / "station.json")


def test_station_valida_carga_medidas(tmp_path):
    from ojo_de_dios import config
    f = tmp_path / "station.json"
    # valores SINTETICOS de prueba, no una medida real
    f.write_text(json.dumps({"lat": 41.3, "lon": 2.1, "h_ell_m": 55.0, "origen": "test_sintetico",
                             "metodo_medida": "test_sintetico", "verificado": True}))
    try:
        rep = config.load_station_override(f)
        assert rep["aplicado"] is True
        assert config.STATION["lat_deg"] == 41.3 and config.STATION["lon_deg"] == 2.1 and config.STATION["h_ell_m"] == 55.0
        assert config.STATION["coord_status"] == "MEDIDA_VERIFICADA"
        assert config.STATION["coord_origen"] == "test_sintetico" and config.STATION["coord_metodo_medida"] == "test_sintetico"
    finally:
        config.load_station_override(tmp_path / "no_existe.json")
    assert config.STATION["coord_status"] == "PENDIENTE_DE_VERIFICACION"


def test_station_invalida_o_no_verificada(tmp_path):
    from ojo_de_dios import config
    casos = [
        ({"lat": 41.3, "lon": 2.1, "h_ell_m": 55.0, "origen": "x", "metodo_medida": "y", "verificado": False}, "no_marcado_verificado"),
        ({"lat": 141.3, "lon": 2.1, "h_ell_m": 55.0, "origen": "x", "metodo_medida": "y", "verificado": True}, "lat_lon_invalidas"),
        ({"lat": 41.3, "lon": 2.1, "altura": 10.0, "origen": "x", "metodo_medida": "y", "verificado": True}, "altura_elipsoidal_ausente_o_invalida"),
        ({"lat": 41.3, "lon": 2.1, "h_ell_m": 55.0, "verificado": True}, "origen_o_metodo_medida_ausente"),
    ]
    try:
        for d, motivo in casos:
            f = tmp_path / "station.json"
            f.write_text(json.dumps(d))
            rep = config.load_station_override(f)
            assert rep["aplicado"] is False and rep["motivo"] == motivo
            assert config.STATION["coord_status"] == "PENDIENTE_DE_VERIFICACION"
        (tmp_path / "station.json").write_text("{no json")
        assert config.load_station_override(tmp_path / "station.json")["motivo"].startswith("json_invalido")
    finally:
        config.load_station_override(tmp_path / "no_existe.json")
