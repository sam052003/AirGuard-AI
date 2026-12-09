# 測試

本專案包含 **Python 後端 80 項離線單元／整合測試** 與 **Next.js 前端 Vitest 元件／組態／競態測試（22 項）＋ Playwright E2E 測試（4 組涵蓋桌面／手機、正常／失效與延遲競態防護）**，全部 CI 測試均使用合成資料與假金鑰，絕不讀取本機真實 `.env` 或 `data/raw/`。

## 1. Python 測試（`tests/`，共 80 項）

- **W1**（`tests/test_moenv.py`，17 項）：`.env` 載入與系統環境變數優先序、`station_id`／`item_eng_name`／`filters` 白名單驗證、`AQX_P_07`／`AQX_P_432`／`AQX_P_488`／`AQX_P_13` 解析、缺值／異常值／有限正數 QC 啟發式門檻、分離完整性與官方來源證據、重複紀錄策略、`--raw-dir` 原始快照保存與完整品質報告重算、完整首尾日曆月語意。
- **W2**（`tests/test_baselines.py`，11 項）：`1/3/6h` Persistence 與 Seasonal Naive、完整性與官方來源證據分離、真實 UTC timestamp 查表、未來洩漏防護、70/15/15 切分、Frozen Split Manifest 強制驗證與多來源 SHA256／站點集合鎖定、matched pairs 與零分母保護。
- **W3**（`tests/test_ml.py`，8 項）：42 維嚴格因果特徵、Train-only Imputer／Scaler、5 折擴張重擬合零洩漏、Ridge／Random Forest／XGBoost 1/3/6h 重現性、原始快照無條件強制 Frozen Split Manifest（禁任何 synthetic／目錄豁免）、Test 預設密封、`w3.inference_input.v1` 輸入契約與過期／稀疏／缺 `lag_0h` 降級、JSONL 單位一致性與模型封包 SHA256 驗證。
- **W4**（`tests/test_agent.py`，14 項）：環境部官方 AQI 6 級上下界與一般／敏感族群指引（`moenv-aqi-rules-2025.1`）、禁止模型 PM2.5 換算官方未來 AQI、8 項白名單工具意圖參數校驗與伺服器端證據綁定、後端鎖定 `as_of_utc`／`origin_at_utc`／`max_aqi_age_hours`／`population_group`、`verify_output` 獨立核對、零洩漏去敏 `trace_id`、跨請求 `BoundedTimeoutExecutor` 與完整 request deadline、`compare_windows` 與 `estimate_exposure_index` 確定性契約、對抗性 Mock LLM 防護、以及 **Track B 全部 30 題（A01–F05）於 Rule-only 與 Mock LLM 雙模式實際執行**。
- **W5 API**（`tests/test_api.py`，12 項）：`/api/v1/health`、`/stations`（含缺座標不捏造圖釘）、`/aqi`（一般／敏感／未指定與 stale／cached／503 降級）、`/history`（缺值不補 0、真時間區間分頁、單雙側 168h 上限、未來時間拒絕、`historical_range_not_supported`、`partial_temporal_coverage`、以及快速確定性逾時／worker 配額滿載／上游失效 503 降級＋恢復服務與真實缺陷 500 去敏分流）、`/forecast`（僅 1/3/6h 離散時點、拒絕客戶端偽造觀測、缺模型降級、Live UTC 整點對齊與防掩蓋過期檢核）、`/activity/estimate`（未來活動嚴禁以當下／歷史觀測替代未來預測、`missing_model` 0% 覆蓋、2h 離散覆蓋率 50% 不補 0、誤差內不強制選最佳時段）、`/agent/query`（完全符合 `report.schema.json`、`>6h` `out_of_horizon`、Live 模式 Server Time Policy）、CORS 白名單、串流 64 KiB 請求大小限制（413）、速率限制（429）、無密鑰／無本機路徑洩漏與 OpenAPI 一致性。
- **W6 Vercel 部署適配**（`tests/test_vercel_deployment.py`，7 項）：`pyproject.toml` `[tool.vercel].entrypoint` 官方 `module:variable` 格式（`api.index:app`）獨立契約與可匯入驗證、全部 7 項 `/api/v1/*` 合成端點無密鑰洩漏、根目錄 `vercel.json` Fluid Compute 相容檢查（明確斷言不含 `memory`、資產裁剪 `excludeFiles` 與 `maxDuration`）、**原生 FastAPI 路由防回歸（Issue #21：斷言 `vercel.json` 不含將 `/api/v1/*` 改寫至 `/api/index.py` 之內部 `rewrites`，驗證 `/openapi.json`／`/docs`／`/api/v1/health` 回 200 且 `/api/index.py` 回 404）**、子行程驗證冷啟動不預載重型 ML 套件（`numpy`/`scipy`/`sklearn`/`xgboost`）、缺少 ML 套件時 Live 預測安全降級（`ml_runtime_not_installed`）而 Synthetic Demo 照常運作、以及 Vercel HTTPS CORS 白名單與 `*` 過濾。
- **W6a 雲端煙霧腳本離線驗證**（`tests/test_w6a_cloud_smoke.py`，7 項）：驗證 `scripts/w6a_cloud_smoke.py` 之公開 HTTPS Base URL 白名單（拒絕 HTTP／localhost／私網 IP／帳密／query）、12 項 GET／POST／負向契約對本機離線 FastAPI 之完整執行與 Markdown 報告渲染、Vercel Deployment Protection（401／403／302 SSO／HTML 驗證頁）誠實分類為 `blocked`（退出碼 2）、**302 SSO Redirect `Location` 嚴格脫敏（剝除帳密／query／token／fragment，確認 stdout、JSON 與 Markdown artifact 零洩漏）**、契約違規與疑似密鑰洩漏失敗回退出碼 1、`README.md` W6a 部署狀態正反向一致性，以及 `.github/workflows/w6a-cloud-smoke.yml` 嚴格僅限手動 `workflow_dispatch` 且零 Secrets。
- **契約**（`tests/test_contracts.py`，4 項）：`query.schema.json`、`report.schema.json`、`w5-api.schema.json` JSON Schema Draft 2020-12 結構與 30 題規格完整性檢查。

執行：`py -m unittest discover -s tests -v`（Linux / CI：`python -m unittest discover -s tests -v`）。

## 2. Web 前端測試（`app/`）

- **Vitest + React Testing Library**（`backendConfig.test.ts` 10 項 ＋ `Dashboard.test.tsx` 9 項 ＋ `RaceCondition.test.tsx` 3 項，共 22 項）：驗證 Vercel fail-closed 上游 URL 解析（禁止回退 `127.0.0.1`、拒絕非 HTTPS／私網／帳密 URL）、`/api/v1/[...path]` fallback Route Handler 回傳 `503 backend_not_configured` 與零密鑰洩漏、POST 64 KiB `Content-Length` 快速拒絕與無 `Content-Length` 有界串流提前中止回 `413`、合成示範橫幅、離線與 `Backend Not Configured` 警示、官方 AQI 與觀測 PM2.5 分離、過期 AQI 降級、503 不可用狀態、1/3/6h 離散卡片與反插值聲明、缺值不補 0、2h 部分覆蓋估算、Rule-only Agent Tool Trace 展開，以及 **Deferred-Promise 亂序競態防護**（舊 Synthetic 回覆絕不覆寫 Live 模式、舊測站回覆絕不覆寫新測站、Activity/Agent 切換情境立即丟棄過期回覆）。
- **Playwright E2E**（`app/e2e/dashboard.spec.ts`，4 組情境）：串接真實 FastAPI（`--mode synthetic_demo`）與 Next.js 正式建置伺服器，驗證桌面（`1440×900`）正常主流程、四大失敗路徑（MOENV 503 失效、缺少 W3 模型含 `0%` 未來覆蓋、官方 AQI 過期、`>6h` `out_of_horizon`）、手機（`390×844`）無水平爆版及降級顯示，以及瀏覽器實測延遲 700ms 亂序競態防護。

執行：`npm.cmd --prefix app test` 與 `npm.cmd --prefix app run test:e2e`。
