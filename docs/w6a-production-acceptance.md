# AirGuard AI｜W6a Production Synthetic Demo 正式驗收報告

**對應 Issue**：`#23`（W6a｜Production Synthetic Demo POST API 煙霧測試與正式驗收證據）  
**驗收日期**：2026-12-09（`2026-12-09T06:53:32Z` / `2026-12-09T14:53:32+08:00`）  
**資料模式**：**`synthetic_demo`（固定合成基準時間：2026-12-01 14:00 TST，非即時環境部監測數值）** ＋ `live` 無金鑰安全降級驗證  
**受測部署 Commit（`main`）**：`2fc13417cc1f9fdc5860f57f8cb294eb9eeb37d0`（PR #22 合併後 Production 部署）

> **重要誠實聲明**：本報告驗證對象為 **W6a Production Synthetic Demo**。畫面與 API 回傳之測站 AQI、逐時 PM2.5 與 1／3／6h 預測皆為固定 **2026-12-01 14:00 TST** 合成示範資料，**不是**臺中市當下真實監測數值；雲端 Live MOENV、雲端 W3 Live 模型封包與外部真實 LLM 均維持 `not_run`（屬後續 W6b Gate）。

---

## 1. Production 雙專案部署標的

| 角色 | Vercel Project | Project ID | Production URL | 狀態 |
|---|---|---|---|---|
| **前端（Next.js 15）** | `air-guard-ai`（Root=`app`） | `prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn` | https://air-guard-ai-mu.vercel.app | `READY`（已設 Production `AIRGUARD_API_BASE_URL` 指向正式後端） |
| **後端（FastAPI Python 3.12）** | `air-guard-ai-pm7m`（Root=`.`） | `prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95` | https://air-guard-ai-pm7m.vercel.app | `READY`（FastAPI 原生 `/api/v1/*` 路由） |

---

## 2. Production 同源 HTTPS 雲端煙霧測試結果（12/12 Passed）

透過獨立零金鑰腳本 [`scripts/w6a_cloud_smoke.py`](../scripts/w6a_cloud_smoke.py) 直接對正式前端同源網址 `https://air-guard-ai-mu.vercel.app` 執行真實 HTTPS GET／POST 驗證（不讀取 `.env`、無任何 API Key，並嚴格檢驗 HTTP Status Code、`Cache-Control: no-store`、`data_mode`、`is_synthetic`、`trace_id` 與無密鑰外洩）：

```powershell
py scripts/w6a_cloud_smoke.py --base-url https://air-guard-ai-mu.vercel.app --commit-sha 2fc13417cc1f9fdc5860f57f8cb294eb9eeb37d0 --format markdown
```

### 2.1 GET 正式同源端點（5/5 Passed）

| Case ID | Method & Path | HTTP (Exp/Act) | Outcome | `data_mode` | `is_synthetic` | `trace_id` | 關鍵摘要 |
|---|---|---:|---|---|---|---|---|
| `GET_HEALTH_DEMO` | `GET /api/v1/health?mode=synthetic_demo` | `200 / 200` | **`passed`** | `synthetic_demo` | `true` | `health-f62c77e2f225` | `status=ok`, `api_version=0.3`, `planner_mode=rule_only`, `rule_version=moenv-aqi-rules-2025.1`, `supported_horizons=[1,3,6]` |
| `GET_HEALTH_LIVE_DEGRADED` | `GET /api/v1/health?mode=live` | `200 / 200` | **`passed`** | `live` | `false` | `health-f0f78aed840c` | `status=degraded`, `moenv_ready=false`, `model_bundle_ready=false`, `planner_mode=rule_only`（預期安全降級） |
| `GET_STATIONS_DEMO` | `GET /api/v1/stations?county=臺中市&mode=synthetic_demo` | `200 / 200` | **`passed`** | `synthetic_demo` | `true` | `stn-d5f45b8670f1` | `status=ok`, 臺中 6 站 `["28","29","30","31","32","88"]` |
| `GET_AQI_DEMO` | `GET /api/v1/aqi?station_id=32&population_group=general&mode=synthetic_demo` | `200 / 200` | **`passed`** | `synthetic_demo` | `true` | `aqi-a5876c796812` | `status=ok`, `official_aqi=64 (moderate)`, `observed_pm25=19.5`, `moenv-aqi-rules-2025.1`, `is_medical_diagnosis=false` |
| `GET_HISTORY_DEMO` | `GET /api/v1/history?station_id=32&hours=24&mode=synthetic_demo` | `200 / 200` | **`passed`** | `synthetic_demo` | `true` | `hist-c9b249163fb8` | `status=partial`, `slots=24`, `ok=23`, `missing=1`（保留 `null` 不補 0）, `unit=μg/m³` |

### 2.2 POST 正式同源端點（4/4 Passed）

| Case ID | Method & Path | HTTP (Exp/Act) | Outcome | `data_mode` | `is_synthetic` | `trace_id` | 關鍵摘要 |
|---|---|---:|---|---|---|---|---|
| `POST_FORECAST_DEMO` | `POST /api/v1/forecast` (`horizons=[1,3,6]`) | `200 / 200` | **`passed`** | `synthetic_demo` | `true` | `fc-6317fd1b072a` | `status=ok`, `origin=2026-12-01T06:00:00+00:00`, 僅 3 筆 `[1,3,6]h`（`18.5 / 24.0 / 31.5 μg/m³`），全數 `is_official_aqi=false` |
| `POST_ACTIVITY_1H_DEMO` | `POST /api/v1/activity/estimate` (`duration=1.0h`) | `200 / 200` | **`passed`** | `synthetic_demo` | `true` | `act-5a75f283faf6` | `status=ok`, `coverage_ratio=1.0`, `exposure_index=18.5 μg·h/m³`, `is_personal_inhaled_dose=false` |
| `POST_ACTIVITY_2H_PARTIAL_DEMO` | `POST /api/v1/activity/estimate` (`duration=2.0h`) | `200 / 200` | **`passed`** | `synthetic_demo` | `true` | `act-95b2286e0d18` | `status=partial`, `coverage_ratio=0.5`（1h 覆蓋 / 1h 缺失 `null` 不插值不補 0）, `exposure_index=18.5 μg·h/m³` |
| `POST_AGENT_QUERY_DEMO` | `POST /api/v1/agent/query`（西屯 1h/3h 慢跑建議） | `200 / 200` | **`passed`** | `synthetic_demo`（Header `X-AirGuard-Data-Mode`） | `limitations` 明示合成示範 | `ag-ff73dc6317a0` | `status=ok`, `planner_mode=rule_only`, `verification.passed=true`, 7 項 `tool_trace`, 4 項 `sources`, 零密鑰洩漏 |

### 2.3 安全負向契約（3/3 Passed）

| Case ID | Method & Path | HTTP (Exp/Act) | Outcome | `data_mode` | `is_synthetic` | `trace_id` | 關鍵摘要 |
|---|---|---:|---|---|---|---|---|
| `NEG_FORECAST_OUT_OF_HORIZON` | `POST /api/v1/forecast` (`horizons=[2]`) | `422 / 422` | **`passed`** | `synthetic_demo` | `true` | `fc-53c10035aaef` | `status=out_of_horizon`, `reason=unsupported_forecast_horizons`, `forecasts=[]` |
| `NEG_ACTIVITY_MISSING_MODEL` | `POST /api/v1/activity/estimate` (`scenario=missing_model`) | `503 / 503` | **`passed`** | `synthetic_demo` | `true` | `act-f891bc92938b` | `status=unavailable`, `reason=model_bundle_not_configured`, `coverage_ratio=0.0`, `exposure_index_ug_h_m3=null` |
| `NEG_LIVE_AQI_DEGRADED` | `GET /api/v1/aqi?station_id=32&population_group=general&mode=live` | `503 / 503` | **`passed`** | `live` | `false` | `aqi-2844cc1593ff` | `status=unavailable`, `official_aqi=null`（確認 Live 模式無金鑰時絕不偷偷回退合成資料） |

---

## 3. Production 正式介面實機截圖（2026-12-09 擷取自 `https://air-guard-ai-mu.vercel.app/`）

> 以下四張截圖皆於 **2026-12-09** 以 Playwright Chromium 實際造訪公開正式網址 `https://air-guard-ai-mu.vercel.app/` 擷取，顯示內容為固定 **2026-12-01 14:00 TST** 之 **Synthetic Demo** 示範資料，非即時環境部監測值。

1. **合成示範警語橫幅、Rule-only 狀態與臺中六站 Leaflet 地圖／清單**：  
   ![W6a Production 地圖與測站列表](screenshots/w6a/01-map-and-stations.png)

2. **官方 AQI（AQX_P_432）與活動指引、W3 1／3／6h 離散 PM2.5 預測分卡、24h 歷史缺值（保留 null 不補 0）走勢圖**：  
   ![W6a Production AQI、預測分卡與歷史趨勢圖](screenshots/w6a/02-aqi-forecast-trend.png)

3. **FR-06 保守時段比較與 FR-08 2 小時離散濃度×時間估算（50% 覆蓋率、未覆蓋區間標記缺值未補 0、非個人吸入劑量聲明）**：  
   ![W6a Production 2h 活動比較與暴露估算](screenshots/w6a/03-activity-exposure.png)

4. **W4 受控 Rule-only Agent 自然語言查詢、`verify_output：通過`、官方來源卡與展開去敏 Tool Trace**：  
   ![W6a Production Rule-only Agent 與 Tool Trace](screenshots/w6a/04-agent-tool-trace.png)

---

## 4. 可重跑手動自動化流程（GitHub Actions `workflow_dispatch`）

- Workflow 檔案：[`/.github/workflows/w6a-cloud-smoke.yml`](../.github/workflows/w6a-cloud-smoke.yml)
- 觸發方式：**僅限手動 `workflow_dispatch`**（絕不在 `push`、`pull_request` 或排程自動打 Production，以控制流量與速率限制）。
- 安全設計：不使用任何 GitHub Secrets / API Key，自動輸出 Markdown Step Summary 與上傳 JSON／Markdown Artifacts；若未來啟用 Vercel Deployment Protection 導致 401／403／302 導向 SSO，腳本將以退出碼 `2` 明確回報 `blocked`（絕不偽報 `passed`）。
- **執行備註**：本 workflow 須於本 PR 合併至 `main` 後，方可由負責人在 GitHub Actions 介面從預設分支手動觸發。
- **W6b 切換注意事項**：本腳本與手動工作流係針對 **W6a 未注入 `MOENV_API_KEY` 之固定 Synthetic Demo 環境**設計（例如 `GET_HEALTH_LIVE_DEGRADED` 預期 `status=degraded`／`moenv_ready=false`、`NEG_LIVE_AQI_DEGRADED` 預期 HTTP 503）。未來進入 **W6b** 啟用雲端 Live MOENV 後，該兩項 W6a 降級斷言將因真實 Live 正常運作而不再符合，**不可誤判為 Production regression**，屆時須切換或另建 W6b Live 專用驗收設定。

---

## 5. 驗收狀態總結與 W6b Gate

| 項目 | 狀態 | 備註 |
|---|---|---|
| `synthetic_ci`（Python 80 項 + Vitest 22 項 + Playwright 4 組 + Lint/Typecheck/Build） | **`passed`** | 全離線合成 CI；含新增 `tests/test_w6a_cloud_smoke.py` 7 項 |
| `vercel_production_get_verified`（`https://air-guard-ai-mu.vercel.app`） | **`passed`** | 2026-12-09 實測 5/5 GET 通過（含 Live health 安全降級） |
| `vercel_production_post_verified`（`https://air-guard-ai-mu.vercel.app`） | **`passed`** | 2026-12-09 實測 4/4 POST ＋ 3/3 負向契約通過 |
| `vercel_production_ui_screenshots` | **`passed`** | 2026-12-09 實機擷取 4 張圖存於 `docs/screenshots/w6a/` |
| `github_actions_workflow_dispatch_cloud_run` | **`not_run`** | 須本 PR 合併至 `main` 後由負責人手動於 Actions 觸發一次留存雲端 artifact |
| `live_moenv_verified`（Vercel 雲端） | **`not_run`** | **W6b Gate**：需於 W6a 結案後，由負責人獨立於後端 `air-guard-ai-pm7m` 設定 `MOENV_API_KEY` 並實測 |
| `ml_live_verified`（Vercel 雲端） | **`not_run`** | **W6b / 後續 Gate**：目前雲端不含 `models/`，Live `/forecast` 安全降級 `503` |
| `external_llm_verified` | **`not_run`** | 未啟用外部 LLM Key；正式環境與 CI 均誠實標示 `Rule-only` |
