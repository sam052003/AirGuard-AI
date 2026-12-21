#!/usr/bin/env bash
# AirGuard AI W6c2b2a｜Linux x86_64 Python 3.12 [ml-cpu] 真實 W3 18 模型 Parity 驗證腳本（唯讀掛載專用）
set -euo pipefail

SELECTED_DIR="${1:-models/w3_taichung6_selected18}"
BASELINE_JSON="${2:-experiments/outputs/w6c2b2a_win_baseline_local_only.json}"
EXPECTED_SELECTED_SHA="${3:-15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa}"
EXPECTED_MODEL_VERSION="${4:-w3-v1-f25afb32-ffca6a0b}"
VENV_DIR="/tmp/airguard-w6c2b2a-py312-venv"

if [ ! -f "${SELECTED_DIR}/bundle_manifest.json" ]; then
  echo "ERROR: selected bundle manifest missing at ${SELECTED_DIR}" >&2
  exit 2
fi
if [ ! -f "${BASELINE_JSON}" ]; then
  echo "ERROR: Windows baseline JSON missing at ${BASELINE_JSON}" >&2
  exit 2
fi

python3.12 -m venv "${VENV_DIR}" 2>/dev/null || python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/python" -m pip install --upgrade pip >/dev/null
"${VENV_DIR}/bin/python" -m pip install -c requirements.lock.txt --no-cache-dir -e ".[ml-cpu]" >/dev/null

# 確認 Linux CPU-only 環境零 NVIDIA CUDA 輪子
"${VENV_DIR}/bin/python" -c "
import importlib.metadata, sys
nv = [d.metadata.get('Name') for d in importlib.metadata.distributions() if (d.metadata.get('Name') or '').lower().startswith('nvidia-')]
if nv:
    print('ERROR: NVIDIA CUDA wheels detected in [ml-cpu] venv:', nv, file=sys.stderr)
    sys.exit(1)
"

"${VENV_DIR}/bin/python" scripts/w6c2_model_linux_parity.py \
  --mode verify-parity \
  --selected-bundle-dir "${SELECTED_DIR}" \
  --baseline-json "${BASELINE_JSON}" \
  --expected-manifest-sha256 "${EXPECTED_SELECTED_SHA}" \
  --require-linux-py312
