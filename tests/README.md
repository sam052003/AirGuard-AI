# 測試

本專案包含 **Python 後端 62 項離線單元／整合測試** 與 **Next.js 前端 Vitest 元件測試（8 項）＋ Playwright E2E 測試（3 組涵蓋桌面／手機與正常／失效路徑）**，全部 CI 測試均使用合成資料與假金鑰，絕不讀取本機真實 `.env` 或 `data/raw/`。

## 1. Python 測試（`tests/`，共 62 項）

- **W1**（`tests/test_moenv.py`，17 項）：`.env` 載入與系統環境變數優先序、`station_id`／`item_eng_name`／`filters` 白名單驗證、`AQX_P_07`／`AQX_P_432`／`AQX_P_488`／`AQX_P_13` 解析、缺值／異常值／有限正數 QC 啟發式門檻、分離完整性與官方來源證據、重複紀錄策略、`--raw-dir` 原始快照保存與完整品質報告重算、完整首尾日曆月語意。
- **W2**（`tests/test_baselines.py`，11 項）：`1/3/6h` Persistence 與 Seasonal Naive、完整性與官方來源證據分離、真實 UTC timestamp 查表、未來洩漏防護、70/15/15 切分、Frozen Split Manifest 強制驗證與多來源 SHA256／站點集合鎖定、matched pairs 與零分母保護。
- **W3**（`tests/test_ml.py`，8 項）：42 維嚴格因果特徵、Train-only Imputer／Scaler、5 折擴張重擬合零洩漏、Ridge／Random Forest／XGBoost 1/3/6h 重現性、原始快照無條件強制 Frozen Split Manifest（禁任何 synthetic／目錄豁免）、Test 預設密封、`w3.inference_input.v1` 輸入契約與過期／稀疏／缺 `lag_0h` 降級、JSONL 單位一致性與模型封包 SHA256 驗證。
- **W4**（`tests/test_agent.py`，14 項）：環境部官方 AQI 6 級上下界與一般／敏感族群指引（`moenv-aqi-rules-2025.1`）、禁止模型 PM2.5 換算官方未來 AQI、8 項白名單工具意圖參數校驗與伺服器端證據綁定、後端鎖定 `as_of_utc`／`origin_at_utc`／`max_aqi_age_hours`／`population_group`、`verify_output` 獨立核對、零洩漏去敏 `trace_id`、跨請求 `BoundedTimeoutExecutor` 與完整 request deadline、`compare_windows` 與 `estimate_exposure_index` 確定性契約、對抗性 Mock LLM 防護、以及 **Track B 全部 30 題（A01–F05）於 Rule-only 與 Mock LLM 雙模式實際執行**。
- **W5 API**（`tests/test_api.py`，8 項）：`/api/v1/health`、`/stations`（含缺座標不捏造圖釘）、`/aqi`（一般／敏感／未指定與 stale／cached／503 降級）、`/history`（缺值不補 0 與時間驗證）、`/forecast`（僅 1/3/6h 離散時點、拒絕客戶端偽造觀測、缺模型降級）、`/activity/estimate`（2h 離散覆蓋率 50% 不補 0、誤差內不強制選最佳時段）、`/agent/query`（完全符合 `report.schema.json`、`>6h` `out_of_horizon`、Live 模式 Server Time Policy）、CORS 白名單、64 KiB 請求大小限制（413）、速率限制（429）、無密鑰／無本機路徑洩漏與 OpenAPI 一致性。
- **契約**（`tests/test_contracts.py`，4 項）：`query.schema.json`、`report.schema.json`、`w5-api.schema.json` JSON Schema Draft 2020-12 結構與 30 題規格完整性檢查。

執行：`py -m unittest discover -s tests -v`（Linux / CI：`python -m unittest discover -s tests -v`）。

## 2. Web 前端測試（`app/`）

- **Vitest + React Testing Library**（`app/src/components/__tests__/Dashboard.test.tsx`，8 項）：驗證合成示範橫幅、離線警示、官方 AQI 與觀測 PM2.5 分離、過期 AQI 降級、503 不可用狀態、1/3/6h 離散卡片與反插值聲明、缺值不補 0、2h 部分覆蓋估算及 Rule-only Agent Tool Trace 展開。
- **Playwright E2E**（`app/e2e/dashboard.spec.ts`，3 組情境）：串接真實 FastAPI（`--mode synthetic_demo`）與 Next.js 正式建置伺服器，驗證桌面（`1440×900`）正常主流程、四大失敗路徑（MOENV 503 失效、缺少 W3 模型、官方 AQI 過期、`>6h` `out_of_horizon`）與手機（`390×844`）無水平爆版及降級顯示。

執行：`npm.cmd --prefix app test` 與 `npm.cmd --prefix app run test:e2e`。
