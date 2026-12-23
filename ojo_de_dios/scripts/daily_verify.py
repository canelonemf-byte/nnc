#!/usr/bin/env python3
"""
Daily verification for Ojo de Dios. Usage:
  cd /workspace/ojo_de_dios && .venv/bin/python scripts/daily_verify.py
  .venv/bin/python scripts/daily_verify.py --help
Writes data/runs/daily_<stamp>.json (never overwrites history) + data/daily_verif_latest.json,
compares with data/state/daily_state.json and only flags NEW alerts (dedup by key).
Starts its own uvicorn on a free port and stops only that PID.

Exit codes:
  0  flujo completado (el resultado ok/fallo de tests/endpoints va dentro del JSON)
  2  excepcion no capturada -> data/runs/daily_<stamp>_FALLO.json
  3  preflight fallido (interprete .venv ausente o modulos no importables) -> data/runs/daily_<stamp>_FALLO.json

Note: if the .venv interpreter itself does not exist, this script cannot start when invoked
with .venv/bin/python (the shell fails before Python runs). Invoke it with any Python 3 that
has the stdlib; the preflight then checks the .venv interpreter and records the failure.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

ROOT = Path(__file__).resolve().parents[1]
PY = str(ROOT / ".venv" / "bin" / "python")
MADRID = ZoneInfo("Europe/Madrid")
RUNS = ROOT / "data" / "runs"
STATE = ROOT / "data" / "state" / "daily_state.json"
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
REQUIRED_MODULES = ("httpx", "fastapi", "uvicorn", "skyfield", "pytest")
EXIT_UNCAUGHT = 2
EXIT_PREFLIGHT = 3
API_KEYS = ("api", "ok", "http_status", "fuente", "time_madrid")
API_DIAG_KEYS = ("detalle_error", "tipo_error", "requiere_api_key", "estado_proveedor", "diagnostico_fallbacks")


def now() -> str:
    return datetime.now(MADRID).isoformat(timespec="seconds")


def _stamp() -> str:
    return datetime.now(MADRID).strftime("%Y%m%dT%H%M%S")


def write_failure(stamp: str, fase: str, exit_code: int, motivo: dict) -> Path:
    """Write an explicit failure record; never touches daily_state.json nor daily_verif_latest.json."""
    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / f"daily_{stamp}_FALLO.json"
    k = 1
    while out.exists():  # never overwrite history
        out = RUNS / f"daily_{stamp}_{k}_FALLO.json"
        k += 1
    payload = {
        "run_at_madrid": now(),
        "estado": "FALLO",
        "fase": fase,
        "exit_code": exit_code,
        "motivo": motivo,
        "interprete_esperado": PY,
        "nota": "Verificacion NO completada; no usar datos anteriores como si fueran de esta ejecucion.",
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    return out


def preflight(py: str | None = None) -> dict:
    """Check that the .venv interpreter exists and can import the required modules."""
    py = PY if py is None else py
    res: dict = {"interprete": py, "modulos_requeridos": list(REQUIRED_MODULES), "ok": False}
    if not Path(py).exists():
        res.update({"motivo": "interprete_inexistente", "detalle": f"no existe {py}"})
        return res
    code = (
        "import importlib, json, sys\n"
        "bad = {}\n"
        f"for m in {list(REQUIRED_MODULES)!r}:\n"
        "    try:\n"
        "        importlib.import_module(m)\n"
        "    except Exception as e:\n"
        "        bad[m] = type(e).__name__ + ': ' + str(e)[:200]\n"
        "print(json.dumps({'python': sys.version.split()[0], 'faltan': bad}))\n"
    )
    try:
        r = subprocess.run([py, "-c", code], cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=120)
    except Exception as e:  # noqa: BLE001
        res.update({"motivo": "interprete_no_ejecutable", "detalle": f"{type(e).__name__}: {str(e)[:200]}"})
        return res
    res["exit_code"] = r.returncode
    if r.returncode != 0:
        res.update({"motivo": "interprete_error", "detalle": (r.stderr or r.stdout)[-500:]})
        return res
    try:
        info = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        res.update({"motivo": "preflight_salida_no_json", "detalle": r.stdout[-500:]})
        return res
    res["python"] = info.get("python", "")
    if info.get("faltan"):
        res.update({"motivo": "modulos_no_importables", "modulos_faltantes": info["faltan"]})
        return res
    res["ok"] = True
    return res


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def run_pytest() -> dict:
    cmd = [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    r = subprocess.run(cmd, cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=600)
    lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
    return {"cmd": " ".join(cmd), "exit_code": r.returncode, "ok": r.returncode == 0,
            "summary": lines[-1] if lines else "", "failures": [ln for ln in lines if ln.startswith("FAILED")]}


def check(name, cond) -> dict:
    return {"check": name, "ok": bool(cond)}


def smoke(port: int) -> list[dict]:
    b = f"http://127.0.0.1:{port}/api/v1"
    c = httpx.Client(timeout=90)
    out = []

    def call(method, path, expect=200, checks=lambda j: [], **kw):
        t0 = now()
        try:
            r = c.request(method, b + path, **kw)
            j = r.json()
            cs = checks(j) if r.status_code == expect else []
            ok = r.status_code == expect and all(x["ok"] for x in cs)
            out.append({"method": method, "path": path, "t_madrid": t0, "http_status": r.status_code,
                        "expected": expect, "checks": cs, "ok": ok})
            return j
        except Exception as e:  # noqa: BLE001
            out.append({"method": method, "path": path, "t_madrid": t0, "http_status": f"error:{type(e).__name__}",
                        "expected": expect, "ok": False, "error": str(e)[:200]})
            return {}

    call("GET", "/status", checks=lambda j: [check("coord_pendiente", j["estacion"]["coord_status"] == "PENDIENTE_DE_VERIFICACION"),
                                             check("lora_sin_hw", j["ags_lora"]["hardware"] is False)])
    call("POST", "/audit/ecef", json={"lat_deg": 0, "lon_deg": 0, "h_m": 0},
         checks=lambda j: [check("x_eq_a", abs(j["ecef"]["x_m"] - 6378137.0) < 1e-3), check("sha256", len(j["input_sha256"]) == 64)])
    call("POST", "/audit/ecef", expect=422, json={"lat_deg": 91, "lon_deg": 0})
    call("GET", "/radar", checks=lambda j: [check("aircraft_list", isinstance(j.get("aircraft"), list))])
    call("GET", "/meteo", checks=lambda j: [check("fuente", bool(j.get("fuente")))])
    call("GET", "/tle/pass", params={"norad": 25544, "hours": 36},
         checks=lambda j: [check("pases_clasificados", all(p["clase"] in ("solo_geometrico", "potencialmente_visible_optico") for p in j["pases"])),
                           check("tle_no_stale", j["tle_stale"] is False)])
    call("GET", "/adsb/crosscheck", params={"az": 90, "el": 5}, checks=lambda j: [check("matches_list", isinstance(j.get("matches"), list))])
    call("POST", "/hypotheses/check", json={"id": "sim", "az_deg": 42, "el_deg": 55, "modo": "simulacion"},
         checks=lambda j: [check("no_anomaly", j["anomaly_claim"] is False), check("e_cap", j["evidencia"] == "E2"),
                           check("insuf", j["resultado"] == "no_identificado_insuficiente")])
    call("POST", "/hypotheses/check", expect=422, json={"az_deg": 1, "el_deg": 1, "origen": "observacion_optica", "force_h1": True})
    call("POST", "/hypotheses/check", expect=422, json={"az_deg": 400, "el_deg": 1})

    # Root-level POST /track/analyze (motor de sensibilidad multi-frame)
    root_url = f"http://127.0.0.1:{port}"
    def call_root(method, path, expect=200, checks=lambda j: [], **kw):
        t0 = now()
        try:
            r = c.request(method, root_url + path, **kw)
            j = r.json()
            cs = checks(j) if r.status_code == expect else []
            ok = r.status_code == expect and all(x["ok"] for x in cs)
            out.append({"method": method, "path": path, "t_madrid": t0, "http_status": r.status_code,
                        "expected": expect, "checks": cs, "ok": ok})
            return j
        except Exception as e:  # noqa: BLE001
            out.append({"method": method, "path": path, "t_madrid": t0, "http_status": f"error:{type(e).__name__}",
                        "expected": expect, "ok": False, "error": str(e)[:200]})
            return {}

    call_root(
        "POST",
        "/track/analyze",
        json={
            "id": "daily_smoke_track",
            "origen": "simulacion",
            "usar_catalogo_estaciones": False,
            "points": [
                {"t_utc": "2026-12-20T05:00:00Z", "az_deg": 120.0, "el_deg": 30.0, "sigma_az_deg": 0.05, "sigma_el_deg": 0.05},
                {"t_utc": "2026-12-20T05:00:02Z", "az_deg": 121.0, "el_deg": 30.5, "sigma_az_deg": 0.05, "sigma_el_deg": 0.05},
                {"t_utc": "2026-12-20T05:00:04Z", "az_deg": 122.0, "el_deg": 31.0, "sigma_az_deg": 0.05, "sigma_el_deg": 0.05},
                {"t_utc": "2026-12-20T05:00:06Z", "az_deg": 123.0, "el_deg": 31.5, "sigma_az_deg": 0.05, "sigma_el_deg": 0.05},
            ],
        },
        checks=lambda j: [
            check("no_anomaly", j.get("anomaly_claim") is False),
            check("e_cap_e2", j.get("evidencia") == "E2"),
            check("sigma_no_calibrado", j.get("sigma_calibrado") is False),
            check("omega_r_bloqueado", j.get("omega_r_calculado") is False),
            check("desviacion_bool", isinstance(j.get("desviacion_medible"), bool)),
        ],
    )
    call_root(
        "POST",
        "/track/analyze",
        expect=422,
        json={
            "id": "daily_smoke_invalid",
            "origen": "simulacion",
            "points": [
                {"t_utc": "2026-12-20T05:00:05Z", "az_deg": 120.0, "el_deg": 30.0, "sigma_az_deg": 0.0, "sigma_el_deg": 0.05},
            ],
        },
    )
    return out


def api_row(r: dict) -> dict:
    """API table row: base keys as before + diagnostic keys only when present."""
    row = {k: r.get(k) for k in API_KEYS}
    for k in API_DIAG_KEYS:
        if k in r:
            row[k] = r[k]
    return row


def main(stamp: str | None = None) -> int:
    stamp = stamp or _stamp()
    RUNS.mkdir(parents=True, exist_ok=True)
    STATE.parent.mkdir(parents=True, exist_ok=True)
    rep: dict = {"run_at_madrid": now(), "pytest": run_pytest()}
    port = free_port()
    log = open(RUNS / f"uvicorn_{stamp}.log", "w")
    srv = subprocess.Popen([PY, "-m", "uvicorn", "ojo_de_dios.api:app", "--host", "127.0.0.1", "--port", str(port)],
                           cwd=ROOT, env=ENV, stdout=log, stderr=subprocess.STDOUT)
    try:
        for _ in range(50):
            try:
                httpx.get(f"http://127.0.0.1:{port}/api/v1/status", timeout=1)
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        rep["server"] = {"port": port, "pid": srv.pid}
        rep["endpoints"] = smoke(port)
    finally:
        srv.send_signal(signal.SIGTERM)  # only our own PID
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
            srv.wait(timeout=10)
        log.close()
    rep["endpoints_all_ok"] = all(e["ok"] for e in rep["endpoints"])
    lc = subprocess.run([PY, "scripts/live_cycle.py"], cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=600)
    rep["live_cycle"] = {"exit_code": lc.returncode, "ok": lc.returncode == 0, "stderr_tail": lc.stderr[-500:]}
    cyc = json.loads((ROOT / "data" / "live_cycle_result.json").read_text()) if lc.returncode == 0 else {}
    apis = [api_row(r) for r in cyc.get("live_api_table", [])]
    rep["apis"] = apis
    passes = (cyc.get("iss_pass") or {}).get("pases") or []
    rep["iss_pases"] = passes
    vis = [p for p in passes if p["clase"] == "potencialmente_visible_optico"]
    rep["iss_visible_optico"] = vis
    rep["iss_solo_geometrico_count"] = len(passes) - len(vis)
    rep["detecciones_resumen"] = [{k: d.get(k) for k in ("id", "origen", "excluido_por", "resultado", "evidencia")} for d in cyc.get("detecciones", [])]

    prev = json.loads(STATE.read_text()) if STATE.exists() else {"alert_keys": [], "apis": {}}
    cur_api = {a["api"]: a["ok"] for a in apis}
    changes = [{"api": k, "antes": prev["apis"].get(k), "ahora": v} for k, v in cur_api.items() if prev["apis"].get(k) is not None and prev["apis"].get(k) != v]
    keys = []
    if not rep["pytest"]["ok"]:
        keys.append("pytest_fail:" + rep["pytest"]["summary"])
    if not rep["endpoints_all_ok"]:
        keys.append("endpoint_fail:" + ",".join(e["path"] for e in rep["endpoints"] if not e["ok"]))
    keys += [f"api_change:{c['api']}:{c['ahora']}" for c in changes]
    keys += [f"iss_visible:{p['visible_start_utc'][:16]}" for p in vis]
    new = [k for k in keys if k not in set(prev["alert_keys"])]
    rep["comparacion"] = {"estado_previo": str(STATE), "api_changes": changes, "alert_keys": keys, "alertas_nuevas": new}
    rep["wake_parent"] = bool(new)
    out = RUNS / f"daily_{stamp}.json"
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    (ROOT / "data" / "daily_verif_latest.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    STATE.write_text(json.dumps({"updated_madrid": now(), "apis": cur_api,
                                 "alert_keys": sorted(set(prev["alert_keys"]) | set(keys))[-200:]}, ensure_ascii=False, indent=2))
    print(json.dumps({"file": str(out), "pytest": rep["pytest"]["summary"], "endpoints_all_ok": rep["endpoints_all_ok"],
                      "visibles": len(vis), "alertas_nuevas": new}, ensure_ascii=False))
    return 0


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="daily_verify.py",
        description="Verificacion diaria de Ojo de Dios / NNC Consola: preflight, pytest, endpoints, ciclo en vivo y comparacion de alertas.",
        epilog="Codigos de salida: 0 = flujo completado; 2 = excepcion no capturada; 3 = preflight fallido. "
               "Los fallos escriben data/runs/daily_<stamp>_FALLO.json.",
    )
    parser.parse_args(argv)  # --help / -h prints usage and exits 0 before running anything
    stamp = _stamp()
    try:
        pf = preflight()
    except Exception as e:  # noqa: BLE001
        pf = {"ok": False, "motivo": "preflight_excepcion", "detalle": f"{type(e).__name__}: {str(e)[:200]}"}
    if not pf.get("ok"):
        out = write_failure(stamp, "preflight", EXIT_PREFLIGHT, pf)
        print(f"daily_verify FALLO preflight: {pf.get('motivo')} -> {out}", file=sys.stderr)
        print(json.dumps(pf, ensure_ascii=False), file=sys.stderr)
        return EXIT_PREFLIGHT
    try:
        return main(stamp)
    except Exception as e:  # noqa: BLE001
        tb = traceback.format_exc()
        out = write_failure(stamp, "ejecucion", EXIT_UNCAUGHT,
                            {"tipo_error": type(e).__name__, "mensaje": str(e)[:500], "traceback": tb[-4000:]})
        print(f"daily_verify FALLO ejecucion: {type(e).__name__}: {e} -> {out}", file=sys.stderr)
        print(tb, file=sys.stderr)
        return EXIT_UNCAUGHT


if __name__ == "__main__":
    sys.exit(cli())
