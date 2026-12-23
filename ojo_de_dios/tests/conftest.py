import shutil

import pytest

from ojo_de_dios import hypotheses as hy


@pytest.fixture
def offline(monkeypatch):
    """Deterministic offline catalog: ISS fixed at az=100 el=30; no astro; no ADS-B match."""
    calls = {"adsb": 0}

    def sat(t, norad=25544, **k):
        return {"az_deg": 100.0, "el_deg": 30.0, "range_km": 800.0, "tle_fuente": "test"}

    def adsb(**k):
        calls["adsb"] += 1
        return {"ok": True, "fuente": "test", "matches": []}

    monkeypatch.setattr(hy, "satellite_azel_at", sat)
    monkeypatch.setattr(hy, "check_h3", lambda *a, **k: {"matched": False, "hits": []})
    monkeypatch.setattr(hy, "adsb_crosscheck", adsb)
    return calls


@pytest.fixture(autouse=True)
def _cache_aislada(monkeypatch, tmp_path):
    """A2: los tests nunca escriben en data/cache real (TLE/meteo/ADS-B); usan una copia en tmp_path."""
    from ojo_de_dios import adsb, meteo, tle
    for mod, attrs in ((tle, ("CACHE_FILE", "TLE_TEXT_FILE", "STATIONS_CACHE_FILE", "STATIONS_TLE_TEXT_FILE")), (meteo, ("CACHE_FILE", "HOURLY_CACHE_FILE")), (adsb, ("CACHE_FILE",))):
        for attr in attrs:
            real = getattr(mod, attr)
            copia = tmp_path / real.name
            if real.exists() and not copia.exists():
                shutil.copy2(real, copia)
            monkeypatch.setattr(mod, attr, copia)
