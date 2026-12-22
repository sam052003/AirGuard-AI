# AirGuard AI｜W6c2b2b-P1 Live-first 與真實 ML 上線前置準備

**對應 Issue**：`#41`（W6c2b2b-P1｜預設 Live 與真實 ML 上線前置準備）  
**關聯授權門檻**：`Issue #40`（Owner Approval **HOLD** — 本階段**不授權**亦**不關閉** `#40`）  
**最後更新**：2026-12-22  
**目前階段**：**Live-first UI 與離線 ML 上線準備完成（可供 Code Review）；不代表真實 W3 模型、雲端 PostgreSQL 或每小時排程已於 Production 上線**

---

## 1. Live-first 介面與誠實狀態界線（Task A）

| 介面與功能項目 | 首次開啟預設模式（Live Mode） | 手動切換模式（離線合成示範） |
|---|---|---|
| **預設入口與重新整理** | 網站首次載入與重新整理預設進入 **`mode=live`**（`app/src/components/DashboardClient.tsx`），所有請求嚴格核對 `data_mode=live`、`is_synthetic=false` | 使用者可點擊頁首「離線合成示範」手動切換；切換後強制顯示琥珀色「**合成示範資料，非即時監測**」橫幅（固定基準 `2026-12-01 14:00 TST`） |
| **環境部官方監測（AQX_P_07 / 432 / 13）** | 串接既有已驗證之正式後端 MOENV API，顯示臺中六站座標、官方即時 AQI、當小時 PM2.5、移動平均 PM2.5、發布／擷取時間、新鮮度與官方活動指引（`moenv-aqi-rules-2025.1`） | 提供 8 種確定性展示情境（正常、誤差內接近、過期 AQI、快取 AQI、API 503、缺模型、缺值、缺座標）供完整功能與失效演示 |
| **真實 W3 1／3／6h PM2.5 預測** | **尚未部署**：頁首與預測卡同步顯示「**官方監測正常、真實 ML 預測仍未部署**」，`/api/v1/forecast` 安全回傳 HTTP 503；**絕不**以合成數值、當下濃度或歷史觀測冒充未來預測 | 顯示合成 1／3／6h 離散預測與 ±Validation MAE 參考，圖例明示虛線僅為視覺連接，不內插 2／4／5h |
| **活動時段比較與濃度×時間估算** | **安全降級**：無已驗證未來預測時顯示「無法計算」、未來覆蓋率 `0%`，不以現在／過去觀測補填未來時段 | 展示 FR-06 誤差內保守不強制排名與 FR-08 2h `50%` 離散覆蓋（缺值未補 0，明示非個人吸入劑量） |
| **W4 Domain Agent** | 以確定性 **Rule-only** 模式運作，引用官方 AQI 與規則並誠實說明缺少未來預測；**不冒充外部 LLM** | 完整展示 Rule-only、`verify_output：通過` 與可展開之去敏 Tool Trace |
| **API 故障與非同步競態防護** | Live API 503／離線／無金鑰時保持 `live-mode-banner` 並顯示錯誤狀態，**絕不自動回退至 Synthetic Demo**；維持 `AbortController`、monotonic sequence ID 與 `matchesMode`／`matchesStationAndMode` 隔離舊回覆 | 同左，快速切換模式或測站時舊請求一律中止或丟棄 |

---

## 2. 真實 W3 模型信任根稽核與停用 Canary 範本（Task B）

1. **受信任載入器強化（`src/airguard/agent/adapters.py::resolve_trusted_forecast_service`）**：
   - 強制核對 64 位 `AIRGUARD_MODEL_MANIFEST_SHA256`（非合成封包缺失或格式錯誤必 fail-closed）。
   - 支援選用雙重來源鎖定 `AIRGUARD_MODEL_PARENT_MANIFEST_SHA256`，與精選封包內 `parent_bundle_manifest_sha256` 交叉核對。
   - 支援 `AIRGUARD_MODEL_REQUIRE_TAICHUNG6_18=1`，強制確認非合成封包完整涵蓋臺中六站（`28, 29, 30, 31, 32, 88`）× `1/3/6h` 共 18 組最佳模型與 `w3.features.v1` 42 維特徵順序（缺站／缺時距回傳 `model_bundle_incomplete_taichung6`）。
   - 捕捉跨版本 `joblib` 反序列化／ABI 例外（如 `ModuleNotFoundError`、`AttributeError`），統一 fail-closed 回傳 `model_runtime_incompatible`，確保 `/api/v1/health` 維持 HTTP 200、`/api/v1/forecast` 維持 HTTP 503，絕不觸發 HTTP 500 或洩露本機路徑／堆疊。
2. **停用隔離 ML Canary 設定範本**：
   - 存於 [`docs/templates/w6c2b2-ml-canary.vercel.json.example`](templates/w6c2b2-ml-canary.vercel.json.example)（**非啟用範本**，絕不覆寫根目錄 Lite `vercel.json` 與 `pyproject.toml` 預設依賴）。
3. **既有 GitHub Actions Linux Py3.12 合成 Parity CI 持續運作**：
   - 維持 `cpu-ml-packaging-probe (linux-py3.12)` 的 `[ml-cpu,postgres]` 零 CUDA 驗證、Canary 三層容量清單與 `--mode ci-synthetic-parity --require-linux-py312`；堅持 `synthetic passed != real_w3_linux_py312_abi_parity passed`，絕不上傳真實 `.joblib` 至任何 Runner。

---

## 3. PostgreSQL 與逐時 Collector 離線狀態（Task C）

- **清楚區分兩者**：
  - **`AQX_P_13` 官方歷史 API 查詢成功（已上線）**：目前 Live Mode 透過環境部 `AQX_P_13` 取得每日批次更新之逐時歷史 PM2.5，用於歷史趨勢圖表，但因日更延遲不單獨滿足 W3 線上 `<=2h` 新鮮度門檻。
  - **雲端持久化 PostgreSQL Hourly Collector（尚未設定 `cloud_postgres=not_configured`、`hourly_collector_schedule=disabled`）**：僅於 GitHub Actions 暫時性 PostgreSQL 16 容器驗證三角色最小權限（[`docs/sql/w6c2b_postgres_least_privilege.sql`](sql/w6c2b_postgres_least_privilege.sql)）、並行 `pg_advisory_xact_lock` 與六站 Readiness（`valid_count >= 6` 且 `<=2h` 鮮度），停用排程範本留存於 [`docs/templates/w6c2b2-hourly-collector.workflow.yml.example`](templates/w6c2b2-hourly-collector.workflow.yml.example)。

---

## 4. 強制維持之 Release Gates 狀態（須待 Issue #40 逐項書面核准）

> **強制維持之狀態摘要（絕不可誤標為 `passed`）**：
> `real_w3_linux_py312_abi_parity=blocked`、`private_model_delivery=not_run`、`vercel_real_ml_function_size=not_run`、`cloud_postgres=not_configured`、`hourly_collector_schedule=disabled`、`ml_live_verified=not_run`、`external_llm_verified=not_run`、`w3_test_split=sealed_not_evaluated`。

| Gate | 狀態 | 說明 |
|---|---|---|
| `real_w3_linux_py312_abi_parity` | **`blocked`** | 不安裝本機 WSL2／Docker／Podman 且未授權私有 `.joblib` 傳輸；尚未有真實 18 檔在 Linux Py3.12 的數值實測 |
| `private_model_delivery` | **`not_run`** | 尚未核准私有 Artifact Store 與唯讀權杖 |
| `vercel_real_ml_function_size` | **`not_run`** | 隔離 Linux venv `302.95 MiB` 與推估 `360.66 MB` 非實際 Vercel Function 500 MB 部署體積 |
| `cloud_postgres` | **`not_configured`** | 尚未建立 Neon／Supabase 實體資料庫與正式三角色 |
| `hourly_collector_schedule` | **`disabled`** | 尚未啟用自動排程收集 |
| `ml_live_verified` | **`not_run`** | 待隔離 Canary 實測與 7-Case Live ML Smoke 通過 |
| `external_llm_verified` | **`not_run`** | 維持確定性 Rule-only Planner |
| `w3_test_split` | **`sealed_not_evaluated`** | 維持密封未參與調參或評分 |

### 授權後手動上線順序（Manual Runbook，僅供 Issue #40 核准後依序執行）
1. **Owner 核准私有資產交付**（Private GitHub Release Asset 或 Private Vercel Blob＋唯讀最小權限 Token＋雙重 SHA 鎖定）。
2. **受控 Linux Python 3.12 真實 18 檔 Windows-to-Linux Parity**（驗證 `abs_tol/rel_tol <= 1e-4` 與 `0.00 MiB` CUDA）。
3. **建立隔離 ML Canary Preview**（套用 `docs/templates/w6c2b2-ml-canary.vercel.json.example` 與 `[ml-cpu,postgres]`，實測未壓縮 Function `< 500 MB`、冷啟動 `< 10s`、Peak RSS `< 1,500 MiB`）。
4. **建立最小權限雲端 PostgreSQL 與啟用每小時 Collector**（`migrator`/`collector`/`api_reader`、`sslmode=require`、`168h`/`30d` 清理，累計 `>= 6–24h` 確認 6/6 站 `ml_history_ready=true`）。
5. **執行 7-Case Live ML Smoke ＋ W6a／W6b 回歸**（`w6c-live-ml-smoke.yml`、`w6b-live-moenv-smoke.yml`、`w6a-cloud-smoke.yml`）。
6. **Production 切流與 6–15 分鐘 RTO 回滾預案**（異常立即停用 Collector、移除 ML/DB 變數並 Rollback 至 W6b2 Lite Deployment）。
