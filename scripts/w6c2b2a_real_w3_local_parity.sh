#!/usr/bin/env bash
# AirGuard AI W6c2b2a｜Linux x86_64 Python 3.12 [ml-cpu] 真實 W3 18 模型 Parity 驗證腳本（唯讀掛載專用）
# 統一呼叫 scripts/w6c2b2a_real_w3_local_parity.py --mode verify-linux，確保：
# - 強制驗證 Windows 來源基線（杜絕 Linux 自我比對）
# - 強制核對雙重外部 SHA256（source + selected）與模型版號
# - 強制實測零 NVIDIA CUDA 並經 sanitize_parity_report() 輸出已脫敏摘要（零絕對路徑／零未脫敏預測值）
set -euo pipefail

SELECTED_DIR="${1:-models/w3_taichung6_selected18}"
BASELINE_JSON="${2:-experiments/outputs/w6c2b2a_win_baseline_local_only.json}"
EXPECTED_SOURCE_SHA="${3:-c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced}"
EXPECTED_SELECTED_SHA="${4:-15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa}"
EXPECTED_MODEL_VERSION="${5:-w3-v1-f25afb32-ffca6a0b}"
VENV_DIR="/tmp/airguard-w6c2b2a-py312-venv"

if [ ! -f "${SELECTED_DIR}/bundle_manifest.json" ]; then
  echo "ERROR: selected bundle manifest missing" >&2
  exit 2
fi
if [ ! -f "${BASELINE_JSON}" ]; then
  echo "ERROR: Windows baseline JSON missing" >&2
  exit 2
fi

python3.12 -m venv "${VENV_DIR}" 2>/dev/null || python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/python" -m pip install --upgrade pip >/dev/null
"${VENV_DIR}/bin/python" -m pip install -c requirements.lock.txt --no-cache-dir -e ".[ml-cpu]" >/dev/null

"${VENV_DIR}/bin/python" scripts/w6c2b2a_real_w3_local_parity.py \
  --mode verify-linux \
  --selected-bundle-dir "${SELECTED_DIR}" \
  --baseline-json "${BASELINE_JSON}" \
  --expected-source-manifest-sha256 "${EXPECTED_SOURCE_SHA}" \
  --expected-selected-manifest-sha256 "${EXPECTED_SELECTED_SHA}" \
  --expected-model-version "${EXPECTED_MODEL_VERSION}"
