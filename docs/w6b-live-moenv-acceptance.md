# AirGuard AI｜W6b Live MOENV 接入與正式驗收報告

**對應 Issues**：`#25`（W6b1 接入準備）及 `#27`（W6b2 正式驗收）  
**最後更新**：2026-12-09  
**目前階段**：**W6b2 Production Live MOENV 6/6 及 W6a Synthetic-only 10/10 正式雲端驗收已完成（`live_moenv_verified=passed`）；W6c Live W3 模型尚未部署**

> **誠實狀態聲明**：
> - **W6a Production Synthetic Demo**：已正式結案（PR #24 合併 `55e1aed`，2026-12-09 GitHub Actions [Run #48252207893](https://github.com/sam052003/AirGuard-AI/actions/runs/48252207893) 實測 `https://air-guard-ai-mu.vercel.app` **12/12 passed, 0 failed, 0 blocked**）。
> - **W6b2 Live MOENV 正式雲端驗收**：2026-12-09 已在既有後端 Production-only Sensitive Environment Variable 設定 `MOENV_API_KEY`，Redeploy 後以正式同源網域完成 [Live Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830) **6/6 passed**，以及 [Synthetic-only Run #48261195869](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869) **10/10 passed**。`live_moenv_verified=passed`；`ml_live_verified=not_run`、`external_llm_verified=not_run`。先前 W5 的 2026-12-01 本機 Smoke 與此次 Production 驗收互相獨立。

---

## W6b2 正式雲端驗收紀錄（2026-12-09）

| Case | HTTP | 真實執行結果 |
|---|---:|---|
| `LIVE_HEALTH` | 200 | Passed；MOENV Key 已配置，`model_bundle_ready=false`、Planner Rule-only |
| `LIVE_STATIONS_TAICHUNG` | 200 | Passed；`AQX_P_07` 臺中 6 站、6 個座標有效 |
| `LIVE_AQI_STATION` | 200 | Passed；`AQX_P_432` 西屯站 AQI 52、PM2.5 9.0 μg/m³、移動平均 12.7 μg/m³，2026-12-09 16:00 TST 發布 |
| `LIVE_HISTORY_STATION` | 200 | Passed；`AQX_P_13` 24 筆有效、0 筆缺值，最新觀測 2026-12-08 23:00 TST（滯後 **17.42h**） |
| `LIVE_FORECAST_GUARD` | 503 | Passed；正式模式無 W3 模型封包，預測安全降級，`forecasts=[]` |
| `LIVE_ACTIVITY_NO_FAKE_FUTURE_GUARD` | 503 | Passed；`coverage_ratio=0.0`、`verified_future_coverage_ratio=0.0`、`exposure_index_ug_h_m3=null` |

- 正式 Live 6/6 Passed（0 failed、0 blocked、0 degraded）：[GitHub Actions Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830)；[JSON／Markdown Artifact #16263465151](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830/artifacts/16263465151)。
- API Key 上線後的 Synthetic-only 回歸 10/10 Passed（0 failed、0 blocked）：[GitHub Actions Run #48261195869](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869)，`profile=synthetic_only`；[Artifact #16261923899](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869/artifacts/16261923899)。
- 兩項 GitHub Actions 使用相同 `main` Merge SHA：`52e1cda61cdb12c7c0399d4c74c9a1c286a0f8a7`；正式同源網址：`https://air-guard-ai-mu.vercel.app`。以上 AQI/PM2.5 數值為 **2026-12-09 的一次性驗收快照**，不能當成持續的即時數值。歷史 `AQX_P_13` 為每日批次更新，不應與即時 AQI 混淆。
- **驗收範圍**：`live_moenv_verified=passed`、`synthetic_only_regression=passed`，但 `ml_live_verified=not_run`、`external_llm_verified=not_run`。API Key **未被提交至 GitHub**，僅作為後端 Vercel Production Secret 保存。兩個 Artifacts 預計 2026-12-23 到期，請提前下載。

---

## 1. W6a 與 W6b 驗收狀態對照表

| 驗證項目 | 狀態 | 證據／說明 |
|---|---|---|
| `w6a_production_synthetic_demo` | **`passed`** | 2026-12-09 GitHub Actions [Run #48252207893](https://github.com/sam052003/AirGuard-AI/actions/runs/48252207893)：12/12 passed, 0 failed, 0 blocked（固定基準時間 2026-12-01 14:00 TST） |
| `w6b1_offline_readiness_ci` | **`passed`** | Python 91 項（含 `tests/test_w6b_live_moenv.py` 11 項）、Vitest 22 項、Playwright 4 組、ESLint／TypeScript／Build 全數通過 |
| `w6b2_cloud_live_moenv_verified`（Vercel 雲端） | **`passed`** | [Live Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830)：6/6 passed，三個官方來源 `verified=true`，兩個無 W3 模型的 HTTP 503 安全降級也通過；[Artifact #16263465151](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830/artifacts/16263465151) |
| `w6a_synthetic_only_post_key_regression` | **`passed`** | [Run #48261195869](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869) 10/10 passed（`profile=synthetic_only`）；[Artifact #16261923899](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869/artifacts/16261923899) |
| `ml_live_verified`（Vercel 雲端） | **`not_run`** | W6b 不部署 W3 模型封包；Live `/forecast` 與 `/activity/estimate` 維持安全降級 `503 unavailable`、`coverage_ratio=0` |
| `external_llm_verified` | **`not_run`** | W6b 不啟用外部 LLM Key；維持確定性 `Rule-only` |

---

## 2. 三項官方資料集接入契約與安全邊界

本階段完全重用 W1–W5 既有 Parser（`src/airguard/moenv.py`、`src/airguard/agent/adapters.py`、`src/airguard/api/service.py`），不另寫平行資料流程：

| 資料集 | 官方更新頻率與特性 | 端點 | 契約與安全防護 |
|---|---|---|---|
| **AQX_P_07**（測站地理） | 站點清單可隨官方調整 | `GET /api/v1/stations?county=臺中市&mode=live` | 不硬編碼固定 6 站；缺座標測站保留於清單且 `map_coordinates=null`（不捏造圖釘）；`is_synthetic=false` |
| **AQX_P_432**（即時 AQI） | 每小時發布 | `GET /api/v1/aqi?station_id=32&mode=live` | 嚴格分欄 `official_aqi`、`observed_pm25_ug_m3`、`pm25_moving_avg_ug_m3`（已於 W6b1 補齊 `parse_aqi` 擷取 `pm2.5_avg`）、`published_at_utc`、`retrieved_at_utc`、`freshness_status`；過期（`>3h`）或缺值誠實降級為 `degraded`／`unavailable`，絕不補 0 |
| **AQX_P_13**（逐時 PM2.5） | **每日批次更新**（非每小時即時流） | `GET /api/v1/history?station_id=32&hours=24&mode=live` | 暴露 `accessible_range` 與實測更新延遲（小時），不強制最新觀測為當日／當小時；缺值維持 `null` 不補 0；超出可存取區間回 `503 historical_range_not_supported`；驗收腳本逐項驗證 `sources` 含 `AQX_P_13`、`station_id` 一致、每筆具明確時區之 `observed_at_utc`、非負有限 `value_ug_m3`、`quality_flag` 與 `quality` 統計一致，且 `accessible_range` 包覆回傳觀測時間 |

### 2.1 Synthetic Demo 保護與 ML 邊界
- **預設模式鎖定 `synthetic_demo`**：後端維持 `AIRGUARD_DATA_MODE=synthetic_demo`；即使加入 `MOENV_API_KEY`，未帶 `mode` 參數的請求與首頁初次載入仍預設停留在 Synthetic Demo，避免無條件對環境部 API 造成 fanout 流量。
- **嚴格模式隔離**：Live 模式絕不靜默回退至 Synthetic Demo；前端切換模式立即清空舊狀態並核對 `data_mode` 與 `is_synthetic`。
- **嚴禁以現況或歷史偽造未來預測**：W6b 不部署 W3 模型封包，因此 Live 模式下：
  - `POST /api/v1/forecast` 必回 `HTTP 503`、`status="unavailable"`、`forecasts=[]`、`is_synthetic=false`。
  - `POST /api/v1/activity/estimate` 必回 `HTTP 503`、`status="unavailable"`、`coverage_ratio=0.0`、`verified_future_coverage_ratio=0.0`、`exposure_index_ug_h_m3=null`（絕不以 `AQX_P_432` 當下濃度或 `AQX_P_13` 日更歷史冒充未來預測）。

### 2.2 上游 MOENV 配額、速率限制與部署成本防護
- **行程內限流**：`src/airguard/api/app.py` 已將滑動視窗限流延伸至 `mode=live` 的上游查詢端點（`GET /api/v1/stations`、`/api/v1/aqi`、`/api/v1/history`，以及昂貴 POST 端點），超過每分鐘上限回傳 `HTTP 429 rate_limit_exceeded`（Synthetic Demo GET 與 `/health` 不受誤殺）。
- **Serverless 邊緣限流建議**：Vercel Serverless 多實例間不共享行程內記憶體計數器，且後端不盲信可偽造之 `X-Forwarded-For`；正式開放前建議於 Vercel Firewall / WAF 對 `/api/v1/*` 設定邊緣層 IP 限流，並禁止在瀏覽器端輪詢 Live 端點。

---

## 3. W6a 與 W6b 獨立驗收工具與分流設計

| 工具／工作流 | 適用時機 | 說明與退出碼 |
|---|---|---|
| `scripts/w6a_cloud_smoke.py --profile w6a_no_key` | W6a 無 `MOENV_API_KEY` 環境 | 保留原始 12 案例（10 Synthetic + 2 Live 無金鑰降級）；退出碼 `0=passed`, `1=failed`, `2=blocked` |
| `scripts/w6a_cloud_smoke.py --profile synthetic_only` | **W6b 啟用 `MOENV_API_KEY` 後** | 僅驗收 10 項 Synthetic Demo 案例，確保 Live 上線後 Synthetic Demo 不退化且不因 Live 正常運作而誤報 |
| `scripts/w6b_live_moenv_smoke.py` + [`.github/workflows/w6b-live-moenv-smoke.yml`](../.github/workflows/w6b-live-moenv-smoke.yml) | **W6b2 啟用 Production `MOENV_API_KEY` 後手動執行** | 零金鑰輸入、唯讀 6 項請求（`LIVE_HEALTH`、`AQX_P_07`、`AQX_P_432`、`AQX_P_13`、`LIVE_FORECAST_GUARD`、`LIVE_ACTIVITY_NO_FAKE_FUTURE_GUARD`）；分別追蹤 `official_sources_verified`（`AQX_P_07`／`AQX_P_432`／`AQX_P_13`），**僅在三項官方來源皆具實質驗證證據且零 `failed`/`blocked` 時**才將 `live_upstream_data_verified` 設為 `true`；結果優先序採 **`failed`（exit 1）＞ `blocked`（exit 2）＞ `degraded`（exit 3）＞ `passed`（exit 0）**，確保契約或安全錯誤絕不被 `blocked` 遮蔽 |

> **Per-Source 驗證與 `degraded` 語意說明**：
> - `AQX_P_07` 與 `AQX_P_432` 須 `HTTP 200` 且契約與新鮮度通過（`passed`）始視為已驗證；`HTTP 503` 或過期／缺值 `partial` 一律標記 `verified=false`。
> - `AQX_P_13`（日更逐時歷史）若 `HTTP 200` 並通過全部來源／測站／時間戳／數值／`quality` 統計／`accessible_range` 契約檢核且含有效觀測值，則 `ok`（`outcome=passed`）與含官方缺值 `null` 之 `partial`（`outcome=degraded`）均具備實質官方來源證據（`verified=true`），惟當 `overall_outcome=degraded`（exit 3）時，報告明確標示 **Degraded Notice**，絕不可描述為所有 Live 項目全數通過；若為 `HTTP 503` 或任何契約違規，則 `verified=false`。
> - 兩份雲端工作流皆嚴格僅限手動 **`workflow_dispatch`**，絕不掛載 `push`、`pull_request` 或 `schedule`，亦不使用任何 GitHub Secrets。

---

## 4. Production `MOENV_API_KEY` 設定與 Redeploy 流程（已於 W6b2 執行，以下保留為操作／回滾指南）

> **已執行（2026-12-09）**：正式 Production-only Secret、Redeploy 與 Live 6/6、Synthetic-only 10/10 驗收均已完成。以下步驟為後續維運參考，不代表目前仍未執行。

> **安全紅線**：`MOENV_API_KEY` **只能**設於既有後端專案 `air-guard-ai-pm7m` 的 Vercel Production Secret；**絕不可**加入前端 `air-guard-ai`、`NEXT_PUBLIC_*`、GitHub Actions Secrets、PR 內容或任何聊天對話。

1. **確認本 PR（W6b1）審查並合併至 `main`**，等待 `air-guard-ai-pm7m` 與 `air-guard-ai` 自動部署完成且 `READY`。
2. **僅開啟既有後端專案 `air-guard-ai-pm7m`**（Project ID：`prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`，切勿重建或刪除）：
   - 進入 **Settings → Environment Variables**。
   - 確認既有 `AIRGUARD_DATA_MODE` 維持 **`synthetic_demo`**（不要改成 `live`，以保護預設首頁與避免不必要上游流量）。
   - 新增環境變數：
     - Key：`MOENV_API_KEY`
     - Value：`<負責人本機保管之環境部會員 API Key>`
     - Type：勾選 **Sensitive / Secret**
     - Environment：僅勾選 **Production**（Preview 維持無金鑰以控管測試流量）。
3. **手動 Redeploy 後端 `air-guard-ai-pm7m`**：
   - Vercel 新增／修改環境變數不會自動套用至舊 Deployment；請於 `air-guard-ai-pm7m` **Deployments** 頁針對最新 `main` Deployment 執行 **Redeploy**，待狀態變為 `READY`。
   - 前端 `air-guard-ai` 無須修改任何環境變數或重新設定 `AIRGUARD_API_BASE_URL`。
4. **執行 W6b2 雲端正式驗收（手動觸發 GitHub Actions）**：
   - 觸發 **`W6b Live MOENV Smoke (Manual Production Verification)`**（預設 `base_url=https://air-guard-ai-mu.vercel.app`、`station_id=32`），下載並檢視 Artifact（`w6b-live-moenv-smoke.json` 與 `.md`）：
     - 核對 `moenv_key_configured=true`、`official_sources_verified` 中 `AQX_P_07`／`AQX_P_432`／`AQX_P_13` 三項皆為 `verified=true`、`live_upstream_data_verified=true`，且 `failed=0`、`blocked=0`（若 `overall_outcome=degraded`，須誠實註記降級原因而不得宣稱全數通過）。
     - 核對 `LIVE_STATIONS_TAICHUNG`（`AQX_P_07`）、`LIVE_AQI_STATION`（`AQX_P_432`）、`LIVE_HISTORY_STATION`（`AQX_P_13` 含每日延遲小時數）、`LIVE_FORECAST_GUARD`（503）、`LIVE_ACTIVITY_NO_FAKE_FUTURE_GUARD`（503 / 0% 覆蓋），且報告無任何金鑰或授權 URL 洩漏。
   - 另觸發 **`W6a Cloud Smoke (Manual Production Synthetic Demo)`** 並選擇 `profile=synthetic_only`，確認 10/10 Synthetic Demo 零退化。
5. **回填實測結果（已完成）**：2026-12-09 兩項正式 Smoke 已執行並在本文件與 README 記錄 `live_moenv_verified=passed`、Synthetic-only 10/10，以及可核對的 Run／Artifact URL；後續新驗收應更新為新的時間與證據，不覆蓋歷史測試事實。

---

## 5. 上游 API 失效處置與緊急回滾方案

- **上游 MOENV 短暫故障／逾時／限流（401／403／429／5xx）**：
  - `MOENVClient` 統一轉為去敏 `FetchError`（`from None`，絕不暴露含 `api_key=` 的 URL），後端回傳 `HTTP 503 unavailable`、`data_mode="live"`、`is_synthetic=false` 與 `trace_id`。
  - 使用者可立即切回預設 `Synthetic Demo` 正常展示，兩個模式完全隔離。
- **緊急回滾（停用雲端 Live MOENV）**：
  1. 於後端專案 `air-guard-ai-pm7m` → **Settings → Environment Variables** 刪除 `MOENV_API_KEY`。
  2. 立即執行 **Redeploy**（或於 **Deployments** 使用 **Instant Rollback** 切回前一個無金鑰 Deployment）。
  3. 驗證 `GET https://air-guard-ai-mu.vercel.app/api/v1/health?mode=live` 回復 `status="degraded"`、`moenv_ready=false`，且 W6a `profile=w6a_no_key` 12/12 恢復通過。
