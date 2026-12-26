# AirGuard AI｜正式網站（`air-guard-ai` ＋ `air-guard-ai-pm7m`）真實 W3 ML 整合與切流操作書

**最後更新**：2026-12-26（基準 `main` `e4ecab69358acbe18e627116ab2d2b6603b77ecd`）  
**核心原則**：把已驗證的真實 18 模型 Private Blob Runtime 與 Neon Pooled TLS Reader 整合回既有正式後端 `air-guard-ai-pm7m`，保留唯一正式前端 `air-guard-ai`（`https://air-guard-ai-mu.vercel.app/`），停止擴充多餘 Preview 專案，並在正式切流穩定後再行清理多餘 Vercel 專案。

---

## 1. 現有 Vercel 專案架構與建議保留／清理清單（Team `cwa-weather-project`）

| 專案名稱 | Project ID | 類型／Root | Production Domain | Git 連動 | 建議處置 |
|---|---|---|---|---|---|
| **`air-guard-ai`** | `prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn` | Next.js / `app` | `https://air-guard-ai-mu.vercel.app` | `sam052003/AirGuard-AI` (`main`) | **永久保留（唯一正式前端）**；零重構，延續既有 Live/Synthetic 隔離、fail-closed `X-AirGuard-Data-Mode`、跨站驗證與 AbortController 防護 |
| **`air-guard-ai-pm7m`** | `prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95` | FastAPI / `.` | `https://air-guard-ai-pm7m.vercel.app` | `sam052003/AirGuard-AI` (`main`) | **永久保留（唯一正式後端）**；整合 Private Blob 18 模型＋Neon Reader 後成為唯一正式 API |
| **`airguard-w3-ml-canary`** | `prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll` | FastAPI / 隔離封裝 | `airguard-w3-ml-canary-*.vercel.app`（`ssoProtection=all`） | 手動 `stage-canary` | **切流前保留作為隔離回歸／Smoke 環境**；正式站穩定通過驗收後於 Phase 7 評估移除或保留為回歸站 |
| **`airguard-w3-ml-preview`** | `prj_IwDkaD084D9kQYxdWcjcVEbEBgAT` | Next.js / `app` | `airguard-w3-ml-preview.vercel.app`（`ssoProtection=all`） | `sam052003/AirGuard-AI` (`main`) | **凍結不再投入**；正式站 ML 整合驗收通過後於 Phase 7 由 Owner 移除 |
| **`air-guard-ai-v8rv`** | `prj_pCec44yVZxaBt7aWtRX1NKW32s7D` | FastAPI / `.` | `air-guard-ai-v8rv.vercel.app` | `sam052003/AirGuard-AI` (`main`) | **無正式依賴之歷史雜項專案**；Phase 7 確認無外部引用後由 Owner 移除 |

---

## 2. 最小化正式後端 ML 整合方案（兩階段零風險切流）

### 階段 A：本 PR（預先修復整合缺口，Production 維持 Lite / HOLD）
不改動根目錄 `pyproject.toml`、`vercel.json` 或任何 Production 環境變數，僅補強 `api/index.py` 直接重用 `CanaryModelRuntime` 與 Neon 唯讀角色的三個程式缺口：
1. **`src/airguard/api/service.py`（動態解析受信任模型服務）**：當啟用 `private_model_runtime` 時，`_get_provider()` 改採動態委派 `_get_trusted_forecast_service()`，避免冷啟動首次短暫下載逾時永久毒化 `_live_provider_instance`，維持與 Canary 相同的有界冷卻自動復原契約。
2. **`src/airguard/api/service.py`（唯讀資料庫安全預設）**：呼叫 `create_hourly_store_from_env(default_auto_migrate=False)`，確保正式後端使用最小權限 `airguard_api_reader` 時絕不意外執行 `CREATE TABLE`。
3. **`src/airguard/canary_model_delivery.py`（正式環境變數對齊）**：支援正式語義變數 `AIRGUARD_MODEL_DELIVERY_SOURCE`、`AIRGUARD_MODEL_BLOB_URL`、`AIRGUARD_MODEL_BLOB_READ_TOKEN`、`AIRGUARD_MODEL_ALLOW_BLOB_RW_TOKEN_FALLBACK`，並 100% 向後相容既有 `AIRGUARD_CANARY_*`。

### 階段 B：正式切流 PR（須等 Release Gate 全過且 Owner 獨立核准 Go）
1. **根目錄 `pyproject.toml` 啟用已驗證之 CPU-only ML ＋ PostgreSQL Reader 依賴**（與已於 Vercel Linux Py3.12 實測 `47.10 MiB` artifact／`244.11 MB` 未壓縮／`228.86 MiB RSS`／`0.0 MiB CUDA` 之 `canary/pyproject.toml` 完全一致，嚴禁導入 `nvidia-nccl-cu12`）：
   - `psycopg[binary]>=3.2.0,<4.0.0`
   - `numpy>=2.2.0,<3.0.0`、`scipy>=1.15.0,<2.0.0`、`scikit-learn>=1.7.0,<2.0.0`、`joblib>=1.5.0,<2.0.0`、`xgboost-cpu>=3.1.0,<4.0.0; platform_system == 'Linux'`、`xgboost>=3.1.0,<4.0.0; platform_system != 'Linux'`
   - 保留 `api/index.py` 延遲匯入（Lazy Import），且於 Vercel PR Preview 實測建置大小與啟動正常。
2. **於既有 `air-guard-ai-pm7m` 設定正式後端環境變數（僅列名稱、用途、適用環境與目前是否存在；絕不含值）**：

| 環境變數名稱 | 型別 | 用途 | 適用環境 | 目前於 `air-guard-ai-pm7m` |
|---|---|---|---|---|
| `MOENV_API_KEY` | Sensitive | 環境部 `AQX_P_07`/`432`/`13` 官方即時資料 | `production` | **已存在** |
| `AIRGUARD_DATA_MODE` | Plain/Sensitive | 預設模式 `live` | `production`, `preview` | **已存在** |
| `AIRGUARD_CORS_ORIGINS` | Plain/Sensitive | 僅允許 `https://air-guard-ai-mu.vercel.app` | `production`, `preview` | **已存在** |
| `AIRGUARD_DATABASE_URL` | **Sensitive** | Neon Pooled TLS 唯讀連線（`airguard_api_reader`） | `production` | 尚未設定（待核准） |
| `AIRGUARD_POSTGRES_AUTO_MIGRATE` | Plain | 設為 `false`（禁止 API 執行 DDL） | `production` | 尚未設定（待核准） |
| `AIRGUARD_MODEL_DELIVERY_SOURCE` | Plain | 設為 `vercel_private_blob`（緊急回滾改 `disabled`） | `production` | 尚未設定（待核准） |
| `AIRGUARD_MODEL_BLOB_URL` | **Sensitive** | Private Blob Store `store_6rjozj7KUJf091XU` 之 `w3_taichung6_selected18.tar.gz` URL | `production` | 尚未設定（待核准） |
| `BLOB_READ_WRITE_TOKEN`（連結同一 Store）＋ `AIRGUARD_MODEL_ALLOW_BLOB_RW_TOKEN_FALLBACK=true`（或獨立唯讀 Token `AIRGUARD_MODEL_BLOB_READ_TOKEN`） | **Sensitive** | Private Blob 僅 GET 讀取授權 | `production` | 尚未設定（待核准） |
| `AIRGUARD_MODEL_VERSION` | Plain | 鎖定 `w3-v1-f25afb32-ffca6a0b` | `production` | 尚未設定（待核准） |
| `AIRGUARD_MODEL_MANIFEST_SHA256` | Plain | 鎖定精選 18 模型 Manifest SHA256 | `production` | 尚未設定（待核准） |
| `AIRGUARD_MODEL_PARENT_MANIFEST_SHA256` | Plain | 鎖定原始 54 模型 Manifest SHA256 | `production` | 尚未設定（待核准） |
| `AIRGUARD_MODEL_SPLIT_MANIFEST_SHA256` | Plain | 鎖定 W2 Frozen Split Manifest SHA256 | `production` | 尚未設定（待核准） |
| `AIRGUARD_ATTESTATION_HMAC_KEY`＋`AIRGUARD_LIVE_SMOKE_ATTESTATION_JSON` | **Sensitive** | 正式切流後綁定 `VERCEL_DEPLOYMENT_ID` 之 7/7 Smoke HMAC 驗收憑證 | `production` | 切流驗收後寫入 |

> `air-guard-ai`（正式前端）**無需修改任何環境變數或 Proxy 設定**：既有 `AIRGUARD_API_BASE_URL` 已指向 `https://air-guard-ai-pm7m.vercel.app`。

---

## 3. Production Cutover 前置 Release Gate（缺一不可）
1. **G3 外部排程連續 ≥ 3 小時四向交叉驗收**：交叉核對 (1) Cloudflare Worker 原始 Scheduled Event Logs、(2) GitHub Run ID／觸發時間／身分、(3) Neon 六站最新觀測／去重／`freshness <= 2.0h`、`valid_history_24h >= 6`、`all_stations_42_features_ready=true`，經 `scripts/w6_realml_g3_schedule_crosscheck.py` 產出 `passed`。**絕不以手動執行或 `trigger_source` 自述欄位冒充自動排程成功**。
2. **18/18 模型完整性與 Linux CPU-only 限制**：`w3_taichung6_selected18.tar.gz` SHA256 驗證通過、`0.0 MiB CUDA`、`peak_rss_mib < 512 MiB`、Vercel Function 建置低於 500 MB 上限。
3. **隔離環境重跑 7/7 Live ML Smoke ＋ Deployment-bound HMAC Attestation**：確認最新 `main` 通過 7/7 `passed` 與正負向驗簽。
4. **Owner 明確簽署 Go**：核准合併切流 PR 並於 `air-guard-ai-pm7m` 設定上述環境變數。

---

## 4. Cutover 驗收與 `< 2 分鐘` 緊急回滾程序

### 切流後立即驗收（對正式前端同源網址 `https://air-guard-ai-mu.vercel.app`）
1. `GET /api/v1/health?mode=live`：確認 `moenv_ready=true`、`model_bundle_ready=true`、`manifest_pinned=true`、`hourly_store_configured=true`、`hourly_history_fresh_verified=true`、`ml_runtime_ready=true`、`planner_mode="rule_only"`。
2. 執行 `py scripts/w6c_live_ml_smoke.py --base-url https://air-guard-ai-mu.vercel.app ...` 達 **7/7 PASS**，並簽發綁定該次 `VERCEL_DEPLOYMENT_ID` 之 HMAC Attestation。
3. 以瀏覽器實際開啟 `https://air-guard-ai-mu.vercel.app/`，抽測臺中六站（`28/29/30/31/32/88`）即時 AQI、`+1/+3/+6h` PM2.5 預測＋MAE、自然語言 Agent 問答、運動時段比較、活動暴露估算、敏感族群官方指引、超過 `+6h` 誠實拒答，以及 Synthetic Demo 隔離。

### 緊急回滾至 Lite API（`< 2 分鐘`，零資料遺失）
- **方法 1（最快，~30 秒）**：於 Vercel Dashboard → `air-guard-ai-pm7m` → Deployments → 對前一筆穩定 Lite Deployment 點選 **Promote to Production**。
- **方法 2（不改部署快速降級）**：將 `air-guard-ai-pm7m` 之 `AIRGUARD_MODEL_DELIVERY_SOURCE` 設為 `disabled` 並 Redeploy，即時恢復 Lite 安全降級（官方即時 AQI、歷史查詢、Rule-only Agent、Synthetic Demo 全數正常，Neon Collector 持續運作不受影響）。
