# AirGuard AI｜W5 FastAPI + Next.js Web Dashboard 實作與驗收報告（2026-12-01）

> **對應 Issue**：[#16](https://github.com/sam052003/AirGuard-AI/issues/16)｜**分支**：`feat/16-web-dashboard`｜**API 契約**：[`docs/api-contract.md`](api-contract.md)（v0.3）與 [`docs/schemas/w5-api.schema.json`](schemas/w5-api.schema.json)
>
> **誠實狀態揭露**：
> - **離線合成 CI（`synthetic_ci`）**：Python **66 項**測試（含 12 項 W5 FastAPI 測試）、前端 **11 項** Vitest 元件與非同步競態測試、**4 組** Playwright 桌面／手機／競態 E2E 測試均已通過。
> - **本機真實環境部 API 煙霧檢查（`local_verified`）**：於專案負責人本機使用 `.env`（`MOENV_API_KEY`）與受信任模型封包（`models/w3_taichung6/`）實測單站（西屯 `32`），詳見第 5 節。
> - **外部公開部署（`deployment=not_run`）**：本次 W5 未申請或宣稱外部公開 Live Demo URL；所有展示截圖與指令皆為本機可重現之 FastAPI + Next.js 實測結果。

---

## 1. W5 交付範圍與架構摘要

W5 以 **FastAPI（`src/airguard/api/`）** 與 **Next.js App Router + TypeScript + Tailwind CSS（`app/`）** 建立可操作之響應式 Web Dashboard，完整重用 W1–W4 已驗證模組，不另行重寫模型推論或官方規則：

```text
Browser (Next.js App Router, 127.0.0.1:3000)
   │  同源 fetch("/api/v1/*")（無 NEXT_PUBLIC_* API 金鑰）
   ▼
Next.js Server-side Rewrite (app/next.config.ts -> AIRGUARD_API_BASE_URL)
   │
   ▼
FastAPI Backend (src/airguard/api/, 127.0.0.1:8000)
   ├── GET  /api/v1/health            健康檢查與模組就緒狀態（不含金鑰／路徑）
   ├── GET  /api/v1/stations          臺中 6 站清單與 TWD97 座標驗證（缺座標不捏造圖釘）
   ├── GET  /api/v1/aqi               官方 AQX_P_432 AQI ＋ moenv-aqi-rules-2025.1 官方指引
   ├── GET  /api/v1/history           逐時 PM2.5（AQX_P_13，缺值保留 null 不補 0）
   ├── POST /api/v1/forecast          W3 離散 1／3／6h PM2.5 預測（拒絕 2／4／5h 與 >6h）
   ├── POST /api/v1/activity/estimate FR-06 保守時段比較 ＋ FR-08 測站濃度×時間指數（μg·h/m³）
   └── POST /api/v1/agent/query       W4 受控 Domain Agent（完全符合 report.schema.json）
```

### 安全與工程邊界落實

| 控制項 | 實作位置 | 驗證結果 |
|---|---|---|
| **金鑰與敏感路徑零洩漏** | `src/airguard/api/app.py`、`service.py`、`app/next.config.ts` | 前端無任何 `NEXT_PUBLIC_*` 金鑰；`/health`、錯誤回應與去敏 `tool_trace` 不含 `MOENV_API_KEY`、`AIRGUARD_LLM_API_KEY` 或本機檔案路徑 |
| **嚴格 `live` vs `synthetic_demo` 隔離** | `service.py`、`synthetic_demo.py`、`ModeBanner.tsx` | 合成模式頂部強制顯示「合成示範資料，非即時監測」與固定基準時間；`live` 模式強制使用後端伺服器當前 UTC 時間（Server Time Policy）並拒絕過舊 `as_of` |
| **語意嚴格分離** | `OfficialAqiCard.tsx`、`ForecastCards.tsx`、`ActivityEstimatorPanel.tsx` | 官方 AQI（`AQX_P_432`）≠ 模型 1／3／6h 逐時 PM2.5（`μg/m³`）≠ 測站尺度濃度×時間估算指數（`μg·h/m³`，明示「非個人吸入劑量」） |
| **反內插與缺值保護** | `Pm25TrendChart.tsx`、`service.py` | 圖表僅繪製 1／3／6h 離散菱形點並標明「虛線僅作視覺連接，不代表 2／4／5h 預測」；缺值處折線斷開不補 0；活動時長 `2h` 僅覆蓋離散 `1h` 時回報 `partial`（`50%`） |
| **HTTP 防護與狀態碼契約** | `src/airguard/api/app.py` | CORS 白名單、**串流計數** 64 KiB 請求上限（`413`，無 Content-Length 時不無界緩衝）、滑動視窗速率限制（`429`，單行程本機原型，部署前需改接 reverse proxy / Redis 識別真實 IP）、`Cache-Control: no-store`、Pydantic `extra="forbid"`、`200 ok/partial`、`422 needs_input/out_of_horizon`、`503 unavailable` |
| **未來活動嚴禁歷史代未來** | `src/airguard/api/service.py` | 未來 `+1/+3/+6h` 活動缺少 W3 預測時回傳 `503 unavailable`、`exposure_index_ug_h_m3=null`、`coverage_ratio=0`、`verified_future_coverage_ratio=0`；拒絕以 `official_observed_pm25`/`history` 替代未來濃度 |
| **非同步競態與模式隔離** | `DashboardClient.tsx`、`ActivityEstimatorPanel.tsx`、`AgentQueryPanel.tsx`、`api.ts` | 全請求綁定 `AbortController` ＋單調遞增序號；切換模式／測站／情境／族群立即清空舊資料並核對 `data_mode`/`is_synthetic`/`station_id`，杜絕舊 Synthetic 回覆覆蓋 Live 模式 |
| **UTC 整點時槽對齊與防掩蓋過期** | `service.py`、`agent/tools.py`、`orchestrator.py` | 分離 `server_time_utc`、`origin_at_utc`（UTC 整點時槽）與 `latest_valid_observed_at_utc`；對齊後仍以真實 `server_time_utc` 檢核觀測新鮮度，並保留 W4 禁止 LLM 改寫起點防護 |
| **歷史真區間與不支援／逾時降級** | `service.py`、`agent/adapters.py`、`agent/tools.py` | 支援 `start_at`/`end_at`（單雙側 `<=168h`、拒未來時間）受控分頁查詢；超出範圍回 `503 unavailable`（`historical_range_not_supported`）；上游逾時／worker 配額滿載／預期擷取失敗明確降級 `503 unavailable`（`history_range_timeout`、`history_worker_pool_exhausted`、`history_upstream_unavailable`），保留 `requested_range` 且不洩漏金鑰或堆疊；尾部不足標 `200 partial`（`partial_temporal_coverage`）；未預期程式缺陷保留 `500` |
| **Rule-only 誠實揭露** | `ModeBanner.tsx`、`AgentQueryPanel.tsx` | 未設定外部 LLM Key 時明確標示 `Planner：Rule-only（確定性規則編排）`，絕不將 Mock LLM 冒充真實 LLM |

---

## 2. 桌面與手機真實畫面截圖（Synthetic Demo）

以下 4 張截圖均由 Playwright 啟動真實 FastAPI（`--mode synthetic_demo`）與 Next.js 正式建置伺服器（`next start`）於無頭 Chromium 實際擷取：

### 2.1 桌面版（`1440×900`）正常完整主流程

呈現合成示範誠實橫幅、臺中六站 Leaflet 地圖與清單、官方 AQI vs W3 1／3／6h 預測分卡、24h 歷史缺值斷點＋離散預測走勢圖、FR-06 保守時段比較與 FR-08 暴露指數（`100%` 覆蓋），以及 W4 Agent `Rule-only` 查詢與展開之去敏 Tool Trace。

![W5 Desktop Normal Dashboard](screenshots/w5/desktop-normal.png)

### 2.2 桌面版（`1440×900`）官方 AQI 過期（`>3h`）降級狀態

切換展示情境至 `stale_aqi` 時，官方 AQI 顯示紅色「資料過期（>3h，不可作即時指引）」徽章與警示框，自動停止輸出即時活動指引，絕不以過期資料冒充即時建議。

![W5 Desktop Stale AQI Failure](screenshots/w5/desktop-stale-failure.png)

### 2.3 手機版（`390×844`）正常響應式排版與 MOENV 503 失效降級

Playwright 實測 `scrollWidth <= clientWidth + 2`（無水平爆版）；於 `api_unavailable` 情境下，官方 AQI、W3 預測、走勢圖與暴露估算均誠實降級，不補 0 亦不捏造數值。

| 手機正常版（`390×844`） | 手機 MOENV 503 失效降級（`390×844`） |
|---|---|
| ![W5 Mobile Normal](screenshots/w5/mobile-normal.png) | ![W5 Mobile API Unavailable](screenshots/w5/mobile-api-unavailable.png) |

---

## 3. 自動化測試與驗證證據（`synthetic_ci`）

本機實測環境：Windows PowerShell、Python `3.14.3`（`py`）、Node.js `24.22.1`、npm `11.19.1`。

| 測試層級 | 指令 | 結果 | 涵蓋重點 |
|---|---|---|---|
| **Python 編譯檢查** | `py -m compileall -q src tests` | Pass（exit 0） | W1–W5 全模組語法檢查 |
| **Python 單元與整合測試** | `py -m unittest discover -s tests -v` | **66 / 66 OK**（~13.3s） | 保留 W1–W4 54 項＋W5 API 12 項（含 BLOCKER 1 嚴禁歷史代未來、MAJOR 3 Live UTC 整點對齊＋防掩蓋過期、MAJOR 4 歷史真區間＋`historical_range_not_supported`＋`partial_temporal_coverage`、R2 MAJOR 歷史區間逾時／worker 滿載／上游失效 503 與真實程式缺陷 500 分流、串流 64 KiB 上限） |
| **前端 ESLint** | `npm.cmd --prefix app run lint` | Pass（0 warnings / 0 errors） | Next.js `15.5.29` / React `19.3.1` / Accessibility 規範 |
| **前端 TypeScript** | `npm.cmd --prefix app run typecheck` | Pass（exit 0） | 嚴格型別對齊 `api-contract.md` v0.3 |
| **前端 Vitest 元件與競態測試** | `npm.cmd --prefix app test` | **11 / 11 Passed**（~3.3s） | 8 項 UI 元件測試 ＋ 3 項 Deferred-Promise 亂序競態對抗測試（Synthetic vs Live、Station 32 vs 30、Activity/Agent 切換情境） |
| **前端正式建置** | `npm.cmd --prefix app run build` | Pass（`First Load JS 122 kB`） | Next.js `15.5.29` 生產編譯與靜態優化無錯誤 |
| **Playwright 真實瀏覽器 E2E** | `npm.cmd --prefix app run test:e2e` | **4 / 4 Passed**（~17.3s） | 桌面正常主流程、四大失敗路徑（含 `missing_model` `0%` 覆蓋）、手機 `390×844` 無爆版＋降級、及 700ms 延遲路由亂序競態防護 |

---

## 4. 新增依賴與鎖檔說明

- **Python**（統一鎖定於單一 [`requirements.lock.txt`](../requirements.lock.txt)，`pyproject.toml` 升至 `0.3.0`）：新增直接依賴 `fastapi>=0.115.0,<1.0.0`（`0.142.2`，MIT）、`uvicorn>=0.32.0,<1.0.0`（`0.54.0`，BSD-3-Clause）、`httpx>=0.27.0,<1.0.0`（`0.28.1`，BSD-3-Clause），均為 OSI 授權並支援 Python 3.10–3.14。
- **Frontend**（唯一鎖檔 [`app/package-lock.json`](../app/package-lock.json)）：升級至安全修補版 `next@15.5.29`、`eslint-config-next@15.5.29`、`react@19.3.1`、`react-dom@19.3.1`、`vitest@^5.1.2`、`@vitejs/plugin-react@^5.0.0`，搭配 `leaflet@^1.9.4`、`lucide-react@^0.469.0`、`tailwindcss@^3.4.17`、`@playwright/test@^1.51.1`。
- **`npm audit` 結果（2026-12-01）**：升級後已清零原本 3 項 Critical（Next.js 執行期、`tinypool`）與 `sharp` High；剩餘 2 項（1 high / 1 moderate）為 `next@15.5.29` 內建編譯期 `postcss <= 8.5.22`（`npm` 建議升至重大版本 `next@16.4.6`），僅於靜態 CSS 建置期使用，列為公開部署前追蹤項。
- 完整清單見 [`docs/dependency-policy.md`](dependency-policy.md)。

---

## 5. 本機真實 API 與 W3 封包整合煙霧檢查（`local_verified`）

於 `2026-12-01T14:35Z`（`2026-12-01 22:35 TST`）在本機以唯讀腳本呼叫 `AirGuardAPIService(default_mode="live")`（使用本機 `.env` 之 `MOENV_API_KEY` 與已驗證封包 `models/w3_taichung6/`，未輸出金鑰或本機路徑），實測臺中市西屯站（`32`）結果如下：

| 端點 | HTTP | 狀態 | 實測摘要（未含密鑰） |
|---|---|---|---|
| `GET /api/v1/health?mode=live` | `200` | `ok` | `moenv_ready=true`, `model_bundle_ready=true`, `llm_ready=false`, `planner_mode="rule_only"` |
| `GET /api/v1/stations?county=臺中市&mode=live` | `200` | `ok` | 取得環境部 `AQX_P_07` 臺中市 **6 站**完整座標 |
| `GET /api/v1/aqi?station_id=32&mode=live` | `200` | `ok` | 西屯站官方 AQI=`76`（`普通`）、當小時 PM2.5=`23.0 μg/m³`、發布時間 `2026-12-01T14:00:00+00:00`（`freshness_status="current"`） |
| `GET /api/v1/history?station_id=32&hours=24&mode=live` | `200` | `ok` | 取得 `AQX_P_13` 有效逐時觀測 `24/24` 筆；最新一筆觀測時間為 `2026-11-30T15:00:00+00:00`（`2026-11-30 23:00 TST`） |
| `POST /api/v1/forecast`（`station_id="32", mode="live"`） | `503` | `unavailable` | `reason="no_recent_valid_observations"` — **安全門檻正確攔截** |

### 實測發現之環境部資料延遲限制（重要工程觀察）

實測確認環境部 `AQX_P_13`（逐時寬表歷史資料）係以**按日批次更新**至前一日 `23:00 TST`（於 `2026-12-01 22:35 TST` 查詢時最新資料落後約 23.5 小時），而即時資料則由 `AQX_P_432` 每小時更新（最新至當小時 `22:00 TST`）。

因此，在 `live` 模式下，W3 `PM25ForecastService` 依保守安全門檻（`max_observation_age_hours=2`）**拒絕使用落後近一日的 `AQX_P_13` 產出「看似即時」的預測**，正確回傳 `HTTP 503` 與明確限制說明。此現象屬於環境部上游資料發布特性而非系統隱藏錯誤；若未來要提供即時線上 W3 推論，需另行建置定時擷取 `AQX_P_432`／`AQX_P_488` 當小時 `PM2.5`（確認 `1h` 平均窗與 `AQX_P_13` 口徑一致）之受控滾動序列儲存層，並於 W6 報告中誠實記錄此架構限制。

---

## 6. 本機重現與外部部署指引

### 6.1 Windows PowerShell 本機啟動（不需 API Key，Synthetic Demo）

```powershell
# 1. 安裝鎖定後端與前端依賴
py -m pip install -c requirements.lock.txt -e .
npm.cmd --prefix app ci

# 2. 視窗一：啟動 FastAPI 後端（http://127.0.0.1:8000）
py -m airguard.api --mode synthetic_demo --host 127.0.0.1 --port 8000

# 3. 視窗二：啟動 Next.js 前端（瀏覽器開啟 http://127.0.0.1:3000）
npm.cmd --prefix app run dev
```

若本機已備妥 `.env`（含 `MOENV_API_KEY`）與受信任模型封包（`models/w3_taichung6/`），可將視窗一改為 `--mode live`，並在網頁右上角切換至「正式模式（Live）」。

### 6.2 外部部署架構前提（目前 `deployment=not_run`）

若後續由專案負責人決定部署公開 Demo，建議採用前後端分離：
1. **後端（Render / Google Cloud Run）**：執行 `uvicorn airguard.api.app:app --host 0.0.0.0 --port $PORT`，於雲端 Secret Manager 設定 `MOENV_API_KEY`、`AIRGUARD_CORS_ORIGINS=<前端網域>`、`AIRGUARD_DATA_MODE=synthetic_demo`（或 `live`）；**切勿將 `.env` 或模型封包寫入公開前端**。
2. **前端（Vercel）**：根目錄指向 `app/`，僅設定 Server-side 環境變數 `AIRGUARD_API_BASE_URL=<後端 HTTPS URL>`（不可加 `NEXT_PUBLIC_` 金鑰）。

---

## 7. 尚未完成與後續 W6 項目

- **外部公開部署（`deployment=not_run`）**：尚未部署至公開網址，文件與 README 均不宣稱假 Demo URL；公開部署前須於反向代理／雲端平台層設定真實用戶端 IP 速率限制（避免透過 Next.js Server-side Rewrite 時所有用戶共用單一來源 IP）及檢視 `next@16` 重大升版以清零編譯期 `postcss` 警示。
- **即時 `live` W3 推論滾動時序緩衝**：目前 `AQX_P_13` 存在約 1 日批次延遲，`live` 預測依安全策略誠實降級為 `503 unavailable`。
- **P1 可選功能與 W6 期末整合**：SHAP 可解釋性、手動活動紀錄、真實外部 LLM 驗收、以及經負責人授權後解封之 W3 最終 Test 評分與期末報告，均留待後續階段處理，不在 W5 PR 範圍內。
