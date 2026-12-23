#!/usr/bin/env bash
# Wrapper resiliente para la verificacion diaria de Ojo de Dios / NNC Consola.
# Comprueba que .venv/bin/python exista y pueda importar las dependencias; si una
# restauracion del workspace borro .venv, lo recrea automaticamente desde requirements.txt,
# registra lo ocurrido y ejecuta scripts/daily_verify.py propagando su codigo de salida.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_PY="${ROOT}/.venv/bin/python"
REQ_FILE="${ROOT}/requirements.txt"
LOG_DIR="${ROOT}/data/runs"
LOG_FILE="${LOG_DIR}/venv_recovery.log"

mkdir -p "${LOG_DIR}"

check_venv() {
  if [[ ! -x "${VENV_PY}" ]]; then
    return 1
  fi
  "${VENV_PY}" -c "import httpx, fastapi, uvicorn, skyfield, pytest, pydantic" >/dev/null 2>&1
}

if ! check_venv; then
  TS="$(date -Iseconds)"
  echo "[${TS}] run_daily_verify.sh: .venv ausente o incompleto en ${ROOT}; recreando entorno..." | tee -a "${LOG_FILE}" >&2
  if ! command -v python3 >/dev/null 2>&1; then
    echo "[${TS}] run_daily_verify.sh: ERROR python3 no disponible en PATH" | tee -a "${LOG_FILE}" >&2
    exit 3
  fi
  if [[ ! -f "${REQ_FILE}" ]]; then
    echo "[${TS}] run_daily_verify.sh: ERROR no existe ${REQ_FILE}" | tee -a "${LOG_FILE}" >&2
    exit 3
  fi
  python3 -m venv "${ROOT}/.venv"
  "${ROOT}/.venv/bin/pip" install -q -r "${REQ_FILE}"
  TS_DONE="$(date -Iseconds)"
  echo "[${TS_DONE}] run_daily_verify.sh: .venv recreado e instalado correctamente." | tee -a "${LOG_FILE}" >&2
fi

cd "${ROOT}"
exec "${VENV_PY}" "${ROOT}/scripts/daily_verify.py" "$@"
