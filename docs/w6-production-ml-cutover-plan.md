# AirGuard AI｜正式網站（`air-guard-ai` ＋ `air-guard-ai-pm7m`）最終 ML 整合、Cutover 與 Rollback 操作書

**最後更新**：2026-12-26（Final Integration Sprint，分支 `feat/final-production-ml-integration`，基準 `main` `c6dfb78d3e09bab578115a264b7a13645f139841`）  
**核心原則**：把已驗證的 18 模型 Private Blob Runtime、Neon Pooled TLS 唯讀 Reader 與 Rule-only 8 工具 Agent 整合回唯一正式後端 `air-guard-ai-pm7m`，保留唯一正式前端 `air-guard-ai`（`https://air-guard-ai-mu.vercel.app/`），不新建專案、不重訓模型、不升級付費方案，且切流全程保留 Lite 回滾能力（操作目標 `< 2 分鐘`，尚未經正式 Production 實測計時）。

> **重要合併與部署風險聲明（Release Safety）**：
> - `air-guard-ai-pm7m`（`prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`）已 Git 連動 `sam052003/AirGuard-AI` 的 `main` 分支（`productionBranch: "main"`, `rootDirectory: null`）。
> - **合併 PR #71 至 `main` 將自動觸發 `air-guard-ai-pm7m` 的正式建置與部署**（於 Vercel Hobby 建置額度可用時），並將根目錄 `pyproject.toml` 預設依賴由原本 4 項 Lite 套件變更為 12 項 CPU-only ML ＋ PostgreSQL Reader 套件。
> - **不得將「尚未配置 ML 環境變數」等同於「沒有正式部署風險」**：即便未設 ML 環境變數時 `api.index:app` 會安全降級維持 Lite API 行為，建置體積、Vercel Python Builder 打包結果與線上冷啟動仍存在實質變更。**合併前必須確認 `air-guard-ai-pm7m` 自身之 PR Preview 建置實測為 `READY`（非 Rate Limited），並核對實際 Vercel Build Log 封裝體積 `< 500 MB` 與零 Runtime Import Error**。

---

## 1. 現有 Vercel 專案與 Git 自動部署盤點（Team `cwa-weather-project`）

| 專案名稱 | Project ID | 類型／Root | Production Domain | Git 連動（目前） | 建議處置（未獲 Owner 核准前絕不刪除或更動） |
|---|---|---|---|---|---|
| **`air-guard-ai`** | `prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn` | Next.js / `app` | `https://air-guard-ai-mu.vercel.app` | `sam052003/AirGuard-AI` (`main`) | **永久保留（唯一正式前端）**；零重構，延續既有 API Proxy、Live/Synthetic 隔離、`X-AirGuard-Data-Mode` fail-closed、跨站驗證與 AbortController 防護 |
| **`air-guard-ai-pm7m`** | `prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95` | FastAPI / `.` | `https://air-guard-ai-pm7m.vercel.app` | `sam052003/AirGuard-AI` (`main`) | **永久保留（唯一正式後端）**；本次已將 CPU-only ML + Postgres Reader 納入根目錄 `pyproject.toml`，待 Owner 核准合併並設定環境變數即可切流 |
| **`airguard-w3-ml-canary`** | `prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll` | FastAPI / 隔離封裝 | `airguard-w3-ml-canary-*.vercel.app`（`ssoProtection=all`） | 手動 `stage-canary`（不佔 Git 自動建置） | **切流前保留作為隔離回歸站**（`dpl_597v61FMteJaxnR4os4KmB5W2nFp` READY）；正式站穩定後於 Phase 7 評估去留 |
| **`airguard-w3-ml-preview`** | `prj_IwDkaD084D9kQYxdWcjcVEbEBgAT` | Next.js / `app` | `airguard-w3-ml-preview.vercel.app`（`ssoProtection=all`） | `sam052003/AirGuard-AI` (`main`) | **優先停用 Git 自動部署**（減少 Hobby 額度消耗）；正式站驗收穩定後於 Phase 7 由 Owner 移除 |
| **`air-guard-ai-v8rv`** | `prj_pCec44yVZxaBt7aWtRX1NKW32s7D` | FastAPI / `.` | `air-guard-ai-v8rv.vercel.app` | `sam052003/AirGuard-AI` (`main`) | **優先停用 Git 自動部署**（無正式依賴）；正式站驗收穩定後於 Phase 7 由 Owner 移除 |

### 一次性安全停用冗餘 Git 自動部署方案（防 Hobby 24h Build Rate Limit，不刪除專案）
因上述 4 個專案同時 Git 連動本倉庫，每次 Push 觸發 4 倍 Vercel Hobby 建置並曾於 PR #70 導致 `air-guard-ai-pm7m` 遭遇 `Deployment rate limited — retry in 24 hours`。待 Owner 核准後，僅需於 Vercel Dashboard（或單次授權 API）執行：
1. `air-guard-ai-v8rv` → Settings → Git → **Disconnect Git Repository**（保留現有部署紀錄、不刪除專案）。
2. `airguard-w3-ml-preview` → Settings → Git → **Disconnect Git Repository**（保留現有部署紀錄、不刪除專案）。
3. 完成後每次 Push 僅建置 `air-guard-ai` ＋ `air-guard-ai-pm7m`（立即節省 **50%** Hobby 建置額度，維持 `$0` 免費方案）。

---

## 2. 正式後端整合架構（已於本 PR 完成全部程式碼整合）

1. **`pyproject.toml`（正式後端 CPU-only 依賴）**：
   - 納入已於 Vercel Linux Python 3.12 實測通過（`47.10 MiB` Lambda Artifact、`244.11 MB` 未壓縮、`228.86 MiB` Peak RSS、`0.0 MiB` CUDA）之 `psycopg[binary]`、`numpy`、`scipy`、`scikit-learn`、`joblib`、`threadpoolctl`、`xgboost-cpu; platform_system == 'Linux'`、`xgboost; platform_system != 'Linux'`。
   - 嚴格禁止 `nvidia-*`、`PyNaCl` 與未設平台保護之 Linux `xgboost`；並由 `tests/test_vercel_deployment.py`、`scripts/w6c2b2a_canary_build_manifest.py`、`scripts/w6_realml_g2_canary_probe.py` 三重自動化守門。
2. **`api/index.py` ＋ `src/airguard/api/service.py` ＋ `src/airguard/canary_model_delivery.py`**：
   - 維持冷啟動延遲匯入（Lazy Import：`test_cold_start_import_does_not_eagerly_import_heavy_ml_packages` 驗證 `api.index` 匯入時 `heavy_loaded == []`）。
   - 預設 `AIRGUARD_MODEL_DELIVERY_SOURCE` 未設或設為 `disabled` 時，立即以 Lite 安全降級模式運作（**內建無痛回滾能力**，`test_production_lite_rollback_when_model_delivery_disabled` 已驗證）。
   - 啟用 `AIRGUARD_MODEL_DELIVERY_SOURCE=vercel_private_blob` 時，透過 `_PrivateRuntimeLiveProvider` 動態委派 `CanaryModelRuntime`（18/18 SHA256、雙重 Manifest Pinning、42 維特徵、0 MiB CUDA、暫時逾時冷卻自動復原）並以 `default_auto_migrate=False` 安全連接 Neon 唯讀 `airguard_api_reader`。
3. **正式前端 `air-guard-ai`（零變更、零新專案）**：
   - 延續既有 `AIRGUARD_API_BASE_URL` → `https://air-guard-ai-pm7m.vercel.app`，保有 Live-first 預設、Synthetic Demo 隔離、fail-closed `X-AirGuard-Data-Mode`、跨站驗證、AbortController 競態保護、結構化 Agent 證據卡片與模型／MAE／新鮮度揭露。

---

## 3. 正式後端 `air-guard-ai-pm7m` 所需環境變數清單（只列名稱、用途與狀態，絕無明文）

| 環境變數名稱 | 型別 | 用途 | 適用環境 | 目前於 `air-guard-ai-pm7m` |
|---|---|---|---|---|
| `MOENV_API_KEY` | Sensitive | 環境部 `AQX_P_07`/`432`/`13` 官方即時資料 | `production` | **已存在** |
| `AIRGUARD_DATA_MODE` | Plain/Sensitive | 預設模式 `live` | `production`, `preview` | **已存在** |
| `AIRGUARD_CORS_ORIGINS` | Plain/Sensitive | 僅允許 `https://air-guard-ai-mu.vercel.app` | `production`, `preview` | **已存在** |
| `AIRGUARD_DATABASE_URL` | **Sensitive** | Neon Pooled TLS 唯讀連線（`airguard_api_reader`） | `production` | 尚未設定（待 Owner 核准） |
| `AIRGUARD_POSTGRES_AUTO_MIGRATE` | Plain | 設為 `false`（程式層亦已預設 `False`） | `production` | 尚未設定（待 Owner 核准） |
| `AIRGUARD_MODEL_DELIVERY_SOURCE` | Plain | 設為 `vercel_private_blob`（緊急回滾改 `disabled`） | `production` | 尚未設定（待 Owner 核准） |
| `AIRGUARD_MODEL_BLOB_URL` | **Sensitive** | Private Blob Store `store_6rjozj7KUJf091XU` 之 `w3_taichung6_selected18.tar.gz` URL | `production` | 尚未設定（待 Owner 核准） |
| `BLOB_READ_WRITE_TOKEN`（於 Vercel Storage 連結同一 Store）＋ `AIRGUARD_MODEL_ALLOW_BLOB_RW_TOKEN_FALLBACK=true`（或獨立唯讀 `AIRGUARD_MODEL_BLOB_READ_TOKEN`） | **Sensitive** | Private Blob GET-only 讀取授權 | `production` | 尚未設定（待 Owner 核准） |
| `AIRGUARD_MODEL_VERSION` | Plain | `w3-v1-f25afb32-ffca6a0b` | `production` | 尚未設定（待 Owner 核准） |
| `AIRGUARD_MODEL_MANIFEST_SHA256` | Plain | 精選 18 模型 Manifest SHA256 | `production` | 尚未設定（待 Owner 核准） |
| `AIRGUARD_MODEL_PARENT_MANIFEST_SHA256` | Plain | 原始 54 模型 Manifest SHA256 | `production` | 尚未設定（待 Owner 核准） |
| `AIRGUARD_MODEL_SPLIT_MANIFEST_SHA256` | Plain | W2 Frozen Split Manifest SHA256 | `production` | 尚未設定（待 Owner 核准） |
| `AIRGUARD_ATTESTATION_HMAC_KEY`＋`AIRGUARD_LIVE_SMOKE_ATTESTATION_JSON` | **Sensitive** | 正式切流後綁定該次 `VERCEL_DEPLOYMENT_ID` 之 7/7 Smoke HMAC 驗收憑證 | `production` | 切流 Smoke 通過後寫入 |

---

## 4. Cutover 驗證與緊急回滾 Checklist（回滾時間均為操作目標，待正式演練實測）

### 合併與切流安全順序（避免未驗證建置直接進入正式環境）
1. **解除冗餘 Git 自動部署並等待 Hobby 額度恢復**：先由 Owner 停用 `air-guard-ai-v8rv` 與 `airguard-w3-ml-preview` 的 Git 自動部署（不刪除專案、不升級付費），待 Vercel Hobby 24h 建置速率限制解除。
2. **先驗證 PR #71 在 `air-guard-ai-pm7m` 的 Vercel Preview 建置 READY**：於合併至 `main` 之前，重觸發 PR #71 的 `air-guard-ai-pm7m` Preview 部署，核對真實 Vercel Build Log（確認無 `LAMBDA_SIZE_EXCEEDED`、無 `nvidia-nccl-cu12`、Lambda Artifact 與未壓縮體積符合 500 MB 限制且 `/api/v1/health?mode=live` 回傳 200 Lite 狀態）。
3. **完成 G3 連續 3 小時四向交叉驗收並由 Owner 合併 PR #71 至 `main`**：合併後 `air-guard-ai-pm7m` 將自動部署新版 CPU-only 映像（此時尚未配置 ML 環境變數，確認正式站仍維持正常 Lite 服務）。
4. **Owner 核准後於 `air-guard-ai-pm7m` 設定第 3 節所列環境變數並觸發單次 Production Redeploy**。
5. **立即驗證正式前端同源網址 `https://air-guard-ai-mu.vercel.app`**：
   - `GET /api/v1/health?mode=live`：`moenv_ready=true`、`model_bundle_ready=true`、`manifest_pinned=true`、`hourly_store_configured=true`、`hourly_history_fresh_verified=true`、`ml_runtime_ready=true`、`planner_mode="rule_only"`。
   - 執行 `py scripts/w6c_live_ml_smoke.py --base-url https://air-guard-ai-mu.vercel.app --expected-model-version w3-v1-f25afb32-ffca6a0b ...` 達 **7/7 PASS**，並簽發綁定新 `VERCEL_DEPLOYMENT_ID` 之 HMAC Attestation。
   - 瀏覽器實際檢核臺中六站（`28/29/30/31/32/88`）即時 AQI、`+1/+3/+6h` 預測與 MAE、Agent 問答、活動時段比較、暴露估算、敏感族群官方指引、超過 `+6h` 誠實拒答與 Synthetic Demo 隔離。

### 緊急回滾至 Lite API（操作目標 `< 2 分鐘`，目前尚無正式 Production 實測耗時證據，零資料遺失）
- **方式 A（操作目標約 30 秒，待正式環境實測計時）**：於 Vercel Dashboard → `air-guard-ai-pm7m` → Deployments → 對合併前之穩定 Lite Deployment（例如 `dpl_22MgWWJUgnmPQ7JaRdiQKYFemQin`）點選 **Promote to Production**。
- **方式 B（環境變數快速降級，操作目標 `< 2 分鐘`，待正式環境實測計時）**：將 `air-guard-ai-pm7m` 之 `AIRGUARD_MODEL_DELIVERY_SOURCE` 設為 `disabled` 並 Redeploy，立即恢復 Lite 安全降級；官方 AQI、歷史查詢、Rule-only Agent、Synthetic Demo 與 Neon G3 Collector 均不受影響。
