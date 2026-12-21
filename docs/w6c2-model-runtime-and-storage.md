# AirGuard AI｜W6c2a 真實 W3 模型部署可行性、強制信任根與逐時資料持久化設計

**對應 Issue**：`#32`（W6c2a｜真實 W3 模型 Linux ABI／CPU-only 封包實測、強制 Manifest 鎖定與逐時資料持久化離線契約）  
**最後更新**：2026-12-21  
**目前階段**：**W6c2a 部署前離線 Gate（本機 18 模型匯出與 Windows 基線、CPU-only `[ml-cpu]` Linux Python 3.12 隔離實測、強制 Manifest SHA256 信任根、SQLite 逐時持久化契約與跨模組負向測試均已完成；真實 18 檔 Linux ABI 因開發機無 Docker／WSL 標記 `blocked`；雲端 `ml_live_verified=not_run`）**

> **誠實狀態邊界（絕不互相冒充）**：
> - **W6c2a 僅為離線與 CI Gate，不是 W6c2b Production ML 上線授權**。
> - 未修改既有 Vercel Production 環境變數／Secrets／Project Settings、未建立雲端資料庫／Blob／Cron／付費服務、未將任何 `.joblib` 或原始快照提交進 Git、亦未解封 W3 Test。
> - **main 合併後線上基線核對**（Commit `ab6e93bba973775c523f0114df5ebcf58b1c9b09`）：前端 `air-guard-ai`（[`CMtTo29nLVy32x3UYxEdJdbV14TR`](https://vercel.com/cwa-weather-project/air-guard-ai/CMtTo29nLVy32x3UYxEdJdbV14TR)）與後端 `air-guard-ai-pm7m`（[`46RPDqmy3ujnJvP9YiEzf3Skah7d`](https://vercel.com/cwa-weather-project/air-guard-ai-pm7m/46RPDqmy3ujnJvP9YiEzf3Skah7d)）均已確認為 **READY**（Lite API）。

---

## 1. W6c2a 各項 Gate 狀態總覽

| Gate 項目 | 狀態 | 實測證據與誠實邊界 |
|---|---|---|
| `w6c2a_local_w3_selected18_export_and_baseline` | **`passed`（本機實測）** | 自 `models/w3_taichung6/`（54 檔，Manifest SHA `c27baa80...`）經 `export_selected_model_bundle()` 匯出 18 檔最小封包（新 Manifest SHA `15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa`，磁碟 `12.73 MiB`），於 Windows Python `3.14.3` 產出 18 組因果基準預測（冷載 `685.95 ms`、單站平均推論 `32.64 ms`、峰值 RSS `356.34 MiB`） |
| `w6c2a_real_w3_linux_py312_abi_parity` | **`blocked`** | 本機 Windows 11 開發環境**無 Docker、WSL 或 Podman**（亦僅安裝 Python `3.14.3`），且真實 `.joblib` 不可上傳至 GitHub Actions；已交付可重現工具 `scripts/w6c2_model_linux_parity.py` 與單行 Docker 指令供負責人於 Linux 容器實測，**絕不以合成測試冒充真實 W3 ABI PASS** |
| `w6c2a_linux_py312_cpu_ml_venv_probe` | **`passed`（GitHub Actions Linux Python 3.12 實測）** | 以 `pyproject.toml` `[project.optional-dependencies].ml-cpu`（`xgboost-cpu==3.2.0`、`5.34 MB` 輪子、零 `nvidia-nccl-cu12`）於乾淨 `ubuntu-latest` Python `3.12` venv 實測解壓體積與合成 18 模型載入／推論（數據見第 3 節；不等同 Vercel 部署後 bundle 體積） |
| `w6c2a_vercel_ml_deployed_function_bundle` | **`not_run`** | 為不破壞既有 Lite Production／Preview，Vercel Preview 維持 Lite `pyproject.toml`（無 `[ml-cpu]`）；實際 Vercel 部署後 ML Function 體積須於 W6c2b 核准後實測 |
| `w6c2a_mandatory_manifest_sha256_trust_root` | **`passed`** | `src/airguard/api/service.py` 正式 Live 載入非合成模型強制要求 64 位 `AIRGUARD_MODEL_MANIFEST_SHA256`（缺失／格式錯／SHA 錯／竄改／未授權合成封包一律 fail-closed 回 503，零路徑與環境變數值洩漏）；`/api/v1/health` 嚴格分離 7 項信任與可用性旗標 |
| `w6c2a_offline_sqlite_hourly_persistence` | **`passed`** | 實作 `HourlyObservationStore` 介面、`SQLiteHourlyObservationStore`（離線專用）、`scripts/w6c2_hourly_ingest.py` 與完整 7 大跨模組負向情境驗證 |
| `ml_live_verified`（Vercel Production） | **`not_run`** | 僅於 W6c2b 完成所有雲端前置授權並通過 `.github/workflows/w6c-live-ml-smoke.yml` 後始可變更 |
| `w3_test_split` | **`sealed_not_evaluated`** | 全程未觸碰、未重訓、未解封 |

---

## 2. 真實 W3 精選 18 模型匯出與跨平台一致性（Task A）

### 2.1 本機真實封包匯出與 Windows Python `3.14.3` 基線實測（2026-12-21）

已以 [`scripts/w6c2_model_linux_parity.py`](../scripts/w6c2_model_linux_parity.py) 對本機 Git-ignored `models/w3_taichung6/` 執行 `export-and-baseline`（輸出僅存本機暫存目錄，未提交任何二進位至 Git）：

- **模型版本**：`w3-v1-f25afb32-ffca6a0b`
- **原始 54 檔 Manifest SHA256 (`parent_bundle_manifest_sha256`)**：`c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced`
- **精選 18 檔 Manifest SHA256 (`selected_manifest_sha256`)**：`15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa`
- **Frozen Split Manifest SHA256**：`ffca6a0b446d7ea68298eef9f64c5fca0546f568ab92e47b5fdb368bb96c6b92`
- **特徵規格**：`w3.features.v1`（42 維嚴格因果特徵順序）
- **固定因果輸入 Fixture SHA256**（`origin_at_utc = 2026-12-01T06:00:00+00:00`，每站 48h 含 1 筆缺值）：`51e0d33381878f556664d4592f78fe9cfd5d12ad6cced48f97f7fb84ecf93f30`
- **精選 18 檔磁碟大小**：**`12.73 MiB`**（18 個 `.joblib` ＋ 最小 `bundle_manifest.json`）
- **Windows 實測環境與效能**：Windows 11 AMD64 / Python `3.14.3`、`numpy==2.4.4`、`scipy==1.17.1`、`scikit-learn==1.7.2`、`joblib==1.5.3`、`xgboost==3.2.0`
  - 冷啟動載入 18 模型：**`685.95 ms`**
  - 單站（1/3/6h）推論延遲：平均 **`32.64 ms`**（最大 `66.12 ms`）
  - 峰值記憶體：Peak RSS **`356.34 MiB`**（Python `tracemalloc` 峰值 `20.62 MiB`）

| 測站 | 時距 | 最佳模型 | `.joblib` SHA256（前 16 位） | Windows 3.14.3 基準預測（μg/m³） | 離線 Validation MAE（μg/m³） | Linux Python 3.12 差值 |
|---|---:|---|---|---:|---:|---|
| `28` 豐原 | 1h | `random_forest` | `92a3d6c8c6c514fa` | `27.2742` | `2.5202` | `blocked`（缺本機 Linux 容器） |
| `28` 豐原 | 3h | `ridge` | `60bfef0a48034dfe` | `28.6735` | `3.3517` | `blocked` |
| `28` 豐原 | 6h | `ridge` | `c309c824fb985372` | `26.0529` | `4.0199` | `blocked` |
| `29` 沙鹿 | 1h | `xgboost` | `b14398a414d9c4e6` | `26.1329` | `2.8336` | `blocked` |
| `29` 沙鹿 | 3h | `xgboost` | `51bcae714e5d5e36` | `24.7294` | `3.7902` | `blocked` |
| `29` 沙鹿 | 6h | `xgboost` | `153e6d2319f18144` | `25.4363` | `4.5015` | `blocked` |
| `30` 大里 | 1h | `xgboost` | `8af0806620e42fad` | `29.2807` | `2.8135` | `blocked` |
| `30` 大里 | 3h | `xgboost` | `9f83e304b6390541` | `25.7804` | `3.6933` | `blocked` |
| `30` 大里 | 6h | `random_forest` | `465eb43d4ae5a51e` | `26.7531` | `4.3933` | `blocked` |
| `31` 忠明 | 1h | `xgboost` | `bf91e3b290310738` | `28.9120` | `2.7023` | `blocked` |
| `31` 忠明 | 3h | `xgboost` | `4d2fb65a0c267b91` | `25.8612` | `3.4710` | `blocked` |
| `31` 忠明 | 6h | `xgboost` | `a734c51c9b751d9a` | `24.9066` | `4.1123` | `blocked` |
| `32` 西屯 | 1h | `xgboost` | `4b544f807146a679` | `31.0386` | `2.8424` | `blocked` |
| `32` 西屯 | 3h | `xgboost` | `3ce8fbe80bded6fe` | `27.9726` | `3.8455` | `blocked` |
| `32` 西屯 | 6h | `random_forest` | `d8c0d4707add20bc` | `25.6538` | `4.6629` | `blocked` |
| `88` 臺灣大道 | 1h | `ridge` | `9ed1f72ab35f9c83` | `31.9742` | `2.4469` | `blocked` |
| `88` 臺灣大道 | 3h | `ridge` | `42348a8465585a47` | `29.7009` | `3.1730` | `blocked` |
| `88` 臺灣大道 | 6h | `ridge` | `29d0ab3340f51f29` | `27.5541` | `3.6853` | `blocked` |

### 2.2 負責人於 Linux Python 3.12 容器執行真實 W3 Parity 的可重現指令

當主機備有 Docker Desktop 或 WSL2 Linux 環境時，僅需執行以下兩步即可解除 `w6c2a_real_w3_linux_py312_abi_parity` 阻擋（容差：`abs_tol=1e-4 μg/m³`、`rel_tol=1e-4`）：

```powershell
# 1. 於本機 Windows 匯出 18 檔精選封包與基準 JSON（位於 Git-ignored 暫存目錄）
py scripts/w6c2_model_linux_parity.py `
  --mode export-and-baseline `
  --source-bundle-dir models/w3_taichung6 `
  --output-selected-dir models/w3_taichung6_selected18 `
  --expected-source-manifest-sha256 c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced `
  --expected-model-version w3-v1-f25afb32-ffca6a0b `
  --json-out models/w3_win314_baseline.json

# 2. 於隔離 Linux x86_64 Python 3.12 容器安裝 [ml-cpu] (xgboost-cpu==3.2.0) 並執行跨平台數值一致性比對
docker run --rm -v "${PWD}:/work:ro" -w /work python:3.12-slim bash -c '
  python -m venv /tmp/venv &&
  /tmp/venv/bin/pip install -c requirements.lock.txt --no-cache-dir -e ".[ml-cpu]" &&
  /tmp/venv/bin/python scripts/w6c2_model_linux_parity.py \
    --mode verify-parity \
    --selected-bundle-dir models/w3_taichung6_selected18 \
    --baseline-json models/w3_win314_baseline.json \
    --expected-manifest-sha256 15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa \
    --require-linux-py312
'
```

> 若 Linux Python 3.12 反序列化出現 pickle protocol 或數值誤差超限，**禁止直接視為等價**；應先記錄失敗證據，再經負責人核准於 Linux Python 3.12 以既有 `experiments/w2_frozen_split_manifest_taichung6.json` 與固定種子 `42` 重產並重新簽署 SHA256（嚴格維持 Test 密封）。

---

## 3. CPU-only ML 打包可行性與部署架構比較（Task B）

### 3.1 `xgboost` vs `xgboost-cpu` 互斥解方與單一 Lockfile 策略

- **PyPI 實測輪子差異（`3.2.0` Linux x86_64）**：
  - `xgboost==3.2.0`：`125.65 MB` 輪子 ＋ 強制宣告 `nvidia-nccl-cu12; platform_system == "Linux"`（導致先前後端 Preview 衝破 `511.78 MB > 500 MB`）。
  - `xgboost-cpu==3.2.0`：官方 CPU-only Linux 輪子僅 **`5.34 MB`**，相依僅 `numpy`、`scipy`，**零 `nvidia-nccl-cu12`**，且提供相同 `import xgboost` 命名空間。
- **不破壞 Lite 與現有 CI 的分離宣告**：
  - `pyproject.toml` 核心 `[project].dependencies` 維持輕量 API（FastAPI／Uvicorn／HTTPX／python-dotenv），確保現行 Lite Preview 與 W6b2 Live GET 完全不受影響。
  - 新增 `[project.optional-dependencies].ml-cpu`：Linux 裝 `xgboost-cpu>=3.1.0,<4.0.0`、非 Linux 裝 `xgboost>=3.1.0,<4.0.0`。
  - `requirements.lock.txt` 維持單一約束檔，新增一行 `xgboost-cpu==3.2.0; platform_system == "Linux"`（僅在請求 `[ml-cpu]` 時生效，與 `[ml]` 互不衝突）。

### 3.2 Linux x86_64 Python 3.12 隔離實測數據（GitHub Actions `cpu-ml-packaging-probe`）

實測來源：GitHub Actions [Run #50793627867 / Job #156749820184](https://github.com/sam052003/AirGuard-AI/actions/runs/50793627867/job/156749820184)（`ubuntu-latest` x86_64、Python `3.12.16` 乾淨隔離 venv 安裝 `pip install -c requirements.lock.txt --no-cache-dir -e ".[ml-cpu]"` 並執行 `scripts/w6c2_cpu_ml_probe.py --require-no-nvidia-on-linux`）：

| 量測項目 | 實測數值（Linux x86_64 Python 3.12.16） | 備註 |
|---|---:|---|
| 核心 API 相依（`fastapi`/`pydantic`/`uvicorn`/`httpx` 等） | **`16.64 MB`** | 未安裝 ML 時之 Lite 執行期相依 |
| `scipy==1.17.1` | **`133.96 MB`** | 最大單一套件 |
| `numpy==2.4.4` | **`65.08 MB`** | — |
| `scikit-learn==1.7.2` | **`45.56 MB`** | — |
| **`xgboost-cpu==3.2.0`** | **`18.32 MB`** | 解壓僅 `18.32 MB`，正常提供 `import xgboost` (`3.2.0`) |
| `joblib==1.5.3` ＋ `threadpoolctl==3.8.0` | **`2.06 MB`** | `1.87 MB` + `0.19 MB` |
| **`nvidia-*` / `nvidia-nccl-cu12`** | **`0.00 MB`** | 100% 消除 Linux CUDA 相依 |
| **Linux Python 3.12 `[ml-cpu]` 執行期套件總解壓體積** | **`281.63 MB`** | `core_api_mb (16.64)` + `ml_packages_mb (264.98)` |
| 加上本機真實 W3 精選 18 檔磁碟體積（`12.73 MiB = 13.35 MB`） | **`294.98 MB`** | 距 500 MB 上限規劃餘裕 `205.02 MB`（**規劃加總，非 Vercel 實測 bundle**） |
| 加上本機真實 W3 精選 18 檔估算解壓體積（`41.00 MiB = 42.99 MB`） | **`324.62 MB`** | 距 500 MB 上限規劃餘裕 `175.38 MB`（**規劃加總，非 Vercel 實測 bundle**） |
| 合成 18 模型（10 XGB + 5 Ridge + 3 RF）冷載／推論／Peak RSS | **`56.66 ms` / `14.24 ms` avg / `156.58 MiB`** | `selected_models_loaded=18`, `predictions_succeeded=18`, `peak_tracemalloc=1.48 MiB` |

> **誠實界線**：
> 1. 上述 `281.63 MB` 係乾淨 Linux Python 3.12 venv 之真實解壓套件量測，**不是 Vercel 部署後實際 Serverless Function bundle 體積**（`is_vercel_deployed_bundle_measurement=false`、`w6c2a_vercel_ml_deployed_function_bundle=not_run`）。
> 2. 合成 18 模型基準僅驗證 `xgboost-cpu==3.2.0` 工具鏈與載入流程可行，**絕不冒充本機真實 W3 `.joblib` 檔案之 Linux Python 3.12 ABI 數值一致性**（`is_real_w3_joblib_abi_verification=false`、`w6c2a_real_w3_linux_py312_abi_parity=blocked`）。

### 3.3 兩種 W6c2b 推論部署架構比較

| 比較項目 | 方案 A：既有 Vercel Python 3.12（`[ml-cpu]`）＋ 私有模型 Artifact Store | 方案 B：獨立受控推論微服務（Stateless Linux Python 3.12 Container，如 Cloud Run / Fly.io） |
|---|---|---|
| **500 MB 上限風險** | 2026-12 Vercel Standard Python 上限為 **500 MB**（Large Functions 5 GB 屬可選 Beta，須另行申請／核准，**不得預設啟用**）。移去 NVIDIA CUDA 後雖大幅縮減，但加上 `scipy`/`numpy`/`scikit-learn` ＋ 18 檔（磁碟 `12.73 MiB`／估算解壓 `41.00 MiB`）仍須於 W6c2b 實際 Vercel 建置驗證總 Function bundle 體積 | **無 500 MB Serverless 上限**，可直接固定 Linux x86_64 Python 3.12 映像與精選 18 檔模型 |
| **冷啟動與記憶體** | Vercel Fluid Compute 受專案記憶體與冷啟動影響（W3 18 檔於 Windows 實測 Peak RSS `356 MiB`）；須於 W6c2b 實測冷啟動與記憶體上限 | 可設定最低 512 MiB–1 GiB RAM，冷啟動與記憶體可控 |
| **授權、費用與營運** | 維持既有雙 Vercel 專案（$0 Hobby／依現有方案）＋ 私有 GitHub Release Asset 或私有 Vercel Blob（須負責人授權） | 須新開外部容器平台帳號並綁定帳單（Cloud Run 免費額度外按次計費），超出目前雙專案架構 |
| **回滾方式** | 移除 `AIRGUARD_MODEL_BUNDLE_DIR`／`AIRGUARD_MODEL_MANIFEST_SHA256` 並 Redeploy 或 Instant Rollback 至 Lite | 切回原 Vercel 後端（Lite 模式安全降級 503） |

---

## 4. 強制模型 Manifest 安全信任根（Task C）

`src/airguard/api/service.py::_get_trusted_forecast_service()` 已全面收緊為 fail-closed 信任鏈：
1. **非合成模型強制外部鎖定**：未設定 `AIRGUARD_MODEL_MANIFEST_SHA256` 時立即拒絕（`model_manifest_sha256_required`），絕不允許未鎖定的 `bundle_manifest.json` 自述可信。
2. **嚴格格式與雜湊驗簽**：非 64 位十六進位立即回 `model_manifest_sha256_invalid_format`；SHA 不符、`.joblib` 竄改、缺選定檔、特徵順序非 42 維、`test_excluded!=true` 或 `AIRGUARD_MODEL_VERSION` 不符一律回 `model_bundle_untrusted`。
3. **禁止合成模型混入 Live**：Live 模式預設拒絕 `data_origin ∈ {synthetic, synthetic_fixture}` 或含合成版號之封包（僅允許離線測試程式明確傳入建構參數 `allow_synthetic_model_bundle=True`）。
4. **零洩漏**：任何健康檢查或 `503 unavailable` 回應絕不含本機絕對路徑、環境變數原值或金鑰。
5. **信任與可用性旗標分離**（`GET /api/v1/health` `readiness`）：明確拆開 `model_bundle_ready`、`model_bundle_present`、`manifest_pinned`、`model_trust_status`、`model_rejection_reason`、`linux_abi_verified`、`hourly_history_fresh_verified`、`ml_live_verified`，互不冒充。

---

## 5. 逐時 PM2.5 持久化管線、SLI 與排程規劃（Task D，W6c2a 僅離線契約）

### 5.1 Repository Interface 與統一 Schema（`w6c2.hourly_store.v1`）

- 實作位置：[`src/airguard/hourly_store.py`](../src/airguard/hourly_store.py)（`HourlyObservationStore` Protocol ＋ 離線 `SQLiteHourlyObservationStore`）與單次寫入工具 [`scripts/w6c2_hourly_ingest.py`](../scripts/w6c2_hourly_ingest.py)。
- **核心資料表 `hourly_pm25_observations`**：
  - 欄位：`arrival_seq`、`station_id`、`source_id`、`observed_at_utc`、`published_at_utc`、`retrieved_at_utc`、`available_at_utc`、`quality_flag`、`value_ug_m3`（nullable，絕不補 0）、`unit`、`averaging_window`、`payload_sha256`、`ingest_version`、`ingested_at_utc`。
  - 唯一鍵與索引：`UNIQUE(station_id, source_id, observed_at_utc, payload_sha256)`、`idx_hourly_station_obs_avail(station_id, observed_at_utc, available_at_utc)`、`idx_hourly_source_obs(source_id, observed_at_utc)`。
  - **稽核表 `hourly_ingest_audit`**：逐筆記錄 `inserted`、`deduplicated_idempotent`、`conflicting_redelivery_preserved`、`rejected` 與拒收原因。
- **因果與品質不變條件**：
  - 寫入前即拒絕非官方來源、移動平均（`moving_avg_24h`）、AQI、缺值補 0 及時間戳矛盾（`published_at < observed_at`、`retrieved_at < observed_at`、`available_at < max(obs, pub, ret)`）。
  - 查詢與融合直接呼叫 `src/airguard/live_history.py::fuse_hourly_pm25_observations()`，保證站點嚴格隔離與 `available_at_utc <= as_of_utc` 防未來回放。
- **嚴禁誤用暫存空間**：`SQLiteHourlyObservationStore` 僅供本機與 CI 離線測試；**禁止將 Vercel `/tmp`、Serverless 記憶體、GitHub Actions Artifacts 或短生命週期 Runner 磁碟當作 Production 持久資料庫**。
- **資料與來源溯源（W6c2a 強化）**：`LiveW1W3ToolProvider.fetch_pm25_history()`、`AirGuardAPIService`（`/history`、`/forecast`、`/activity/estimate`）、`AirGuardAgent` 與 `scripts/w6c_live_ml_smoke.py` 一律由實際融合結果之 `source_id`、`source_breakdown`、`published_at_utc` 與 `retrieved_at_utc` 建構 `sources`（支援純 `AQX_P_432`、純 `AQX_P_13`、雙來源融合與空結果 `[]`），絕不對純 `AQX_P_432` 歷史或被 `as_of` 拒收之未來資料捏造 `AQX_P_13`。
- **單一信任根無繞過路徑**：`AirGuardAPIService` 與 `LiveW1W3ToolProvider` 共用 `resolve_trusted_forecast_service()`，直接建構 Provider 或透過 `live_provider` 依賴注入亦強制核對 `AIRGUARD_MODEL_MANIFEST_SHA256`。
- **嚴格 18 組官方覆蓋**：`scripts/w6c2_model_linux_parity.py` 對非合成封包強制要求臺中六站（`28, 29, 30, 31, 32, 88`）× `1/3/6h` ＝ 精確 18 組唯一模型與預測及 42 維 `w3.features.v1`，缺站、缺時距、重複或額外站點一律失敗且絕不標記 `linux_py312_verified=true`。
- **嚴格統一牆鐘新鮮度政策**：`SQLiteHourlyObservationStore.compute_freshness_sli()`、`ToolRegistry` 與 Live Forecast／Activity／Agent 統一強制 `wall_clock_lag <= 2.0h` **且** `origin_age ∈ {0,1,2}` **且** `valid_24h >= 6`（例如 `16:59Z` 查 `14:00Z` 觀測 `2.983h > 2.0h` 一律判定過期拒算；`16:00Z` 查 `14:00Z` 觀測 `2.000h == 2.0h` 為合法邊界並附缺 `lag_0h` 警示）。

### 5.2 資料新鮮度與品質 SLI、留存與慢性滯後處理

| SLI 指標 | 定義 | 目標門檻 | 異常降級行為 |
|---|---|---|---|
| `freshness_lag_hours` | `as_of_utc - latest_valid_observed_at_utc` | `<= 2.0h`（`origin_observation_age_hours ∈ {0,1,2}`） | 逾 2h 時 W3 `/forecast` 自動回 `HTTP 503 stale_observations`，絕不輸出過期預測 |
| `availability_delay_hours_median` | 過去 24h `available_at_utc - observed_at_utc` 中位數 | `<= 0.5h`（`AQX_P_432` 每小時寫入） | 延遲升高觸發告警；若缺 `lag_0h` 仍誠實回傳 `partial` ＋ `freshness_warning` |
| `completeness_ratio` | 過去 24h 有效整點觀測數 / 24 | `>= 95%`（硬門檻 `>= 6/24`） | `< 6` 筆回 `HTTP 503 insufficient_recent_history`，絕不以單筆數值填滿 24h |
| `error_or_invalid_ratio` & `conflict_count` | 24h `invalid` 比率與來源分歧數 | `< 5%` | 來源分歧預設 `flag_invalid`（`value=None`）並記錄稽核 |
| `retention_span_hours` | 單站持久保存跨度 | `>= 168h`（7 天滾動，超過可由 `prune_older_than` 清理） | 確保 `/history` 與 48h 推論回溯窗完整 |

### 5.3 W6c2b 持久資料庫與定時收集排程候選比較（**本階段未啟用，須負責人核准**）

| 項目 | 候選方案 | 優點與配額 | 風險、機密授權與費用 |
|---|---|---|---|
| **耐久資料庫** | **Supabase Postgres Free Tier** 或 **Neon Postgres Free Tier** | 臺中 6 站 × 168h ≈ `1,008` 列（`< 1 MB`），遠低於免費額度（500 MB）；原生支援索引、ACID 與與 `HourlyObservationStore` 同構 SQL Schema | 須負責人開立受控專案並於後端設定唯讀／寫入連線 Secret；免費層閒置休眠需注意連線逾時與冷啟動（**$0/月** 額度內） |
| **收集排程 A** | **GitHub Actions Scheduled Collector**（每小時 1 次呼叫 `AQX_P_432` 寫入外部 Postgres） | 免費額度高（公開倉無分鐘費或私有倉每月 2,000 分鐘）、零改動 Vercel 專案；每天僅 24 次 MOENV API 請求 | GitHub `schedule` 在尖峰可能有 5–15 分鐘排程抖動；須於 GitHub Repo Secrets 授權 `MOENV_API_KEY` 與 DB 寫入憑證（**注意：絕不用 GitHub Artifacts 當資料庫**） |
| **收集排程 B** | **Vercel Cron Jobs / Schedules** | 與後端同平台、可觸發受保護內部端點 | 免費 Hobby 方案傳統 Cron 僅限每日 1 次（無法每小時寫入）；較高頻或新制 Schedules 依 Pro 方案與 Beta 可用性計費，須先核對帳號方案 |
| **收集排程 C** | **獨立輕量排程 Worker（如 Cloudflare Workers Cron Trigger → 外部 Postgres/HTTP）** | 精準每小時觸發、免費額度 100k req/day | 需額外管理第三方帳號與機密 |

---

## 6. W6c2b 上線前必須由專案負責人親自核准的項目與回滾程序

### 6.1 W6c2b Owner Approval Checklist（缺一不可）
1. **真實 W3 18 檔 Linux Python 3.12 ABI Parity 實測通過**：於具備 Docker／Linux 主機跑完 §2.2 指令，確認 18/18 數值差異在容差內（`linux_py312_verified=true`）。
2. **核准受控私有模型資產存放位置與權杖**：私有 GitHub Release Asset 或私有 Vercel Blob，嚴禁公開 URL，並鎖定 18 檔 `AIRGUARD_MODEL_MANIFEST_SHA256`（`15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa`，若重產則更新為新版 SHA）與 `AIRGUARD_MODEL_VERSION`（`w3-v1-f25afb32-ffca6a0b`）。
3. **核准 CPU-only 推論部署目標並實測實際部署體積**：於 Vercel Preview（或核准之獨立容器）實測含 `[ml-cpu]` ＋ 18 檔的實際 Function bundle 體積低於 500 MB、冷啟動與峰值記憶體可控。
4. **核准雲端耐久資料庫與每小時 `AQX_P_432` 收集排程**：建立外部 Postgres 並跑滿至少 6–24 小時新鮮度 SLI 確認 `eligible_for_w3_ml=true`。
5. **上線後手動執行三套雲端驗收**：依序觸發 `w6c-live-ml-smoke.yml`（帶 `--expected-model-version` 與目標站 `--expected-station-series-sha256`）、`w6b-live-moenv-smoke.yml`（`moenv_only`）與 `w6a-cloud-smoke.yml`（`synthetic_only`）。

### 6.2 緊急回滾方案
- 移除 `AIRGUARD_MODEL_BUNDLE_DIR`／`AIRGUARD_MODEL_MANIFEST_SHA256`（或於 Vercel 執行 Instant Rollback 至 Lite Deployment）並停用每小時收集排程，即可於數十秒內退回已驗證之 W6b2 狀態：Synthetic Demo（10/10）與 Live MOENV（`AQX_P_07`/`432`/`13`）持續正常服務，Live `/forecast` 與 `/activity/estimate` 誠實安全降級回傳 `HTTP 503 unavailable`。
