"""El dashboard 3D de NNC usa PBR, entorno PMREM, bloom sutil y HUD adaptable a móvil.

Autoría: Lázaro López Paz (ORCID 0000-0001-8601-1963), con asistencia de IA. Licencia MIT.
"""
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "NNC" / "sistema-nnc-ags-core-corregido-1.0.0" / "nnc_system" / "dashboard_server.py"


def test_dashboard_pbr_y_adaptable():
    s = SRC.read_text(encoding="utf-8")
    for token in ('content="width=device-width, initial-scale=1, viewport-fit=cover"', "100dvw", "100dvh",
                  "touch-action: none", "MeshPhysicalMaterial", "clearcoat", "PMREMGenerator", "RoomEnvironment",
                  "PCFSoftShadowMap", "ACESFilmicToneMapping", "UnrealBloomPass", "TOUCH.DOLLY_PAN",
                  "enableDamping", "nnc-hud-toggle", "@media (max-width: 768px)", "NNC_TACTIL ? 1.5 : 2", "fps >= 45"):
        assert token in s, token


def test_dashboard_mantiene_etiquetado_simulado():
    s = SRC.read_text(encoding="utf-8")
    assert "SIMULADO" in s and "/api/live" in s
