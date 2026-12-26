# AirGuard AI｜智慧空氣品質預測與生活決策代理人

**物聯網數據分析與應用（AIoT-DA）｜三人團體期末專題**  
**第二組｜組長：林宏陽（7115056179）｜組員：蔡明憲（7115056013）、許鈵昆（8114056002）**  
**研究與設計版本：v3（測站尺度可實作範圍）｜最後更新：2026-12-26（截至 PR #64 合併 `88f82a1` 與 G3/G4 隔離 Canary 7/7 實測）**

---

## Live Demo 與期末交付入口

> ### **[開啟正式線上系統：https://air-guard-ai-mu.vercel.app/](https://air-guard-ai-mu.vercel.app/)**
> - **預設模式（Live-first）**：首次載入與重新整理直接進入 **正式模式（Live Mode）**，顯示環境部官方即時測站（`AQX_P_07`）、官方 AQI／當小時 PM2.5／活動指引（`AQX_P_432`、`moenv-aqi-rules-2025.1`）與每日批次更新歷史 PM2.5（`AQX_P_13`）。
> - **誠實狀態揭露**：因真實 W3 18 檔模型與雲端 PostgreSQL 逐時收集尚未核准部署（Issue #40 維持 **HOLD**），正式模式下未來預測、活動比較與暴露估算皆**安全降級（HTTP 503／0% 覆蓋）**，絕不以合成資料或現況濃度冒充未來預測。
> - **手動切換離線合成示範**：點擊頁首「**離線合成示範**」可檢視完整 1／3／6h 離散預測、2h 50% 覆蓋暴露估算、8 種失效降級與 Rule-only Agent Tool Trace（固定合成基準 `2026-12-01 14:00 TST`，明確標示非即時監測）。
> - **期末核心文件**：[**AirGuard AI 期末專題最終報告**](docs/final/AirGuard_AI_Final_Report.md) ｜ [**5–8 分鐘展示腳本**](docs/final/demo-script.md) ｜ [**交付檢核清單**](docs/final/submission-checklist.md) ｜ [**系統設計（DESIGN.md）**](DESIGN.md)

### 正式 Live Production 實機截圖（2026-12-22 12:02–12:04 TST 實拍）

> 以下截圖直接擷取自正式公開網址 `https://air-guard-ai-mu.vercel.app/`（無 Mock、無修圖）；唯讀 API 同期實測證據：`mode=live`、`is_synthetic=false`、西屯站（`32`）官方 AQI `74`（普通）、當小時 PM2.5 `17.0 μg/m³`、移動平均 `20.9 μg/m³`、發布時間 `2026-12-22 11:00 TST`、`AQX_P_13` 有效 `24/24` 小時（最新 `2026-12-21 23:00 TST`）。以上數值僅為 **2026-12-22 12:02–12:04 TST 當時快照**，非持續固定值。

| 桌面正式 Live Mode：狀態橫幅與臺中六站地圖（`1440×900`，`is_synthetic=false`） | 手機正式 Live Mode 響應式介面（`390×844`，零水平爆版） |
|---|---|
| ![Production Live Desktop Hero and Map](docs/screenshots/w6-final-live/01-desktop-live-hero-map.png) | <img src="docs/screenshots/w6-final-live/04-mobile-live-responsive.png" alt="Production Live Mobile Responsive" width="280" /> |

| 官方 AQI、24h 官方歷史（AQX_P_13）與 ML 未部署安全降級（`is_synthetic=false`） | 活動估算 0% 安全降級 ＋ Rule-only Agent 去敏 Tool Trace（`is_synthetic=false`） |
|---|---|
| ![Production Live AQI and 24h Trend](docs/screenshots/w6-final-live/02-desktop-live-aqi-trend.png) | ![Production Live Activity and Agent Trace](docs/screenshots/w6-final-live/03-desktop-live-activity-agent.png) |

<details>
<summary>手動切換「離線合成示範（Synthetic Demo，非即時監測）」實拍對照（2026-12-22 擷取自正式網址）</summary>

> 此畫面為於正式網址手動點擊「離線合成示範」之展示（`mode=synthetic_demo`、`is_synthetic=true`、固定基準 `2026-12-01 14:00 TST`），**不是**臺中市當下即時監測數值或真實線上 ML 預測。歷史 W6a 驗收截圖（2026-12-09）另存於 [`docs/screenshots/w6a/`](docs/w6a-production-acceptance.md)。

![Production Manual Synthetic Demo Toggle](docs/screenshots/w6-final-live/05-desktop-synthetic-demo-manual.png)

</details>

---

## 目前功能狀態對照（截至 2026-12-26，PR #64 合併 `88f82a1` ＋ 隔離 Canary 7/7 雲端實測）

- **自動化測試與 CI 總數（最新）**：Python **211+ 項離線測試** ＋ CI 暫時性 PostgreSQL 16 `[ml-cpu,postgres]` 整合測試 **6 項**、前端 **Vitest 36 項**、**Playwright E2E 7 組**、Track B Agent **30/30**、Linux x86_64 Python 3.12 CPU-only（`0.00 MiB` NVIDIA CUDA）全數通過。
- **G1–G4 真實雲端 ML 上線關卡實測進度（誠實狀態）**：
  - **G1 真實 18 檔模型 Linux Py3.12 Parity**：**`PASSED`**（Private Run `51063903844`，`18/18`、`max_abs_diff_ug_m3=0.0`、`nvidia_cuda_mib=0.0`）。
  - **G2 / G4 隔離 Vercel Canary（`airguard-w3-ml-canary`）**：**`PASSED`（18/18 Private Blob ＋ 雲端 7/7 Live ML Smoke ＋ 部署綁定 HMAC Attestation）** — 隔離部署 `dpl_CqszM1kTvEqdzM68B9wMjzRFJCRg`（`88f82a1`）經 Vercel Hobby `$0` Private Blob（`store_6rjozj7KUJf091XU`、`access=private`、`iad1`、`13,175,415 bytes`、`cold_download_ms=128.08 ms`、`peak_rss=228.16–229.36 MiB`、`nvidia_cuda_mib=0.0`）搭配 Neon Pooled TLS 唯讀資料庫與 MOENV 真實 API，實測 **`ml_runtime_ready=true`**、臺中六站（`28/29/30/31/32/88`）`+1h/+3h/+6h` 真實模型推論／活動估算／W4 Agent 全過、真實雲端 `w6c_live_ml_smoke.py` **7/7 PASS（`overall_outcome=passed`, `ml_live_verified=true`）**，且部署綁定 HMAC 驗收憑證（`w6c.live_ml_smoke_attestation.v1`、`smoke_report_sha256=afc10e8c7d9d17f0...`）正負向驗簽全過（正向 `verified_7case_smoke`；錯 Deployment ID／篡改簽章／錯 Manifest SHA 全數拒收）。
  - **G3 Neon Free PostgreSQL 逐時資料 Gate**：**資料 Gate `PASSED`（`6/6` 站 `ready_full_lags`）；GitHub Actions 自動排程 `event=schedule` 尚待合併後實測** — 官方 `AQX_P_488`（786 筆）＋ `AQX_P_432`（Run `51834537598`，`19:00Z`）融合達每站 `136` 槽、`valid_history_24h=6/6`、`freshness_lag_hours=0.207h`、`lags_present=[0,1,3,48,168]`、`long_lags_missing=[]`、`ml_history_ready=true`。原 Workflow ID `464857999` 歷經 7 小時與 `disable -> enable` 仍為 `event=schedule=0`，已更名為 `.github/workflows/w6-realml-g3-hourly-collector-cron.yml`（單一離峰 `27 * * * *`）待合併後獨立驗證真實自動觸發。
  - **正式 Production Cutover（Issue #40）**：維持 **`HOLD`**（正式 Production Lite `https://air-guard-ai-mu.vercel.app/` 目前零異動，正式站 `ml_live_verified=not_run` / API 實測 `ml_live_verified=false`；待自動排程驗證與 Owner 核准切流；W3 Test 持續密封 `sealed_not_evaluated`）。

| 功能模組 | 已上線（Production Live） | 隔離 Canary／離線驗證／合成展示 | 尚未啟用／待授權（Issue #40 HOLD） |
|---|---|---|---|
| **臺中六站地圖與測站清單（`AQX_P_07`）** | ✅ 預設 Live 即時載入臺中 6 站（`28/29/30/31/32/88`）TWD97 座標 | ✅ 合成示範與缺座標保護 | — |
| **官方即時 AQI 與活動指引（`AQX_P_432`）** | ✅ 預設 Live 即時 AQI、當小時 PM2.5、移動平均 PM2.5 與官方指引（`moenv-aqi-rules-2025.1`） | ✅ 8 種合成情境（含過期／快取／503 降級） | — |
| **逐時 PM2.5 歷史趨勢（`AQX_P_13`／`AQX_P_488`／`AQX_P_432`）** | ✅ Live 查詢官方日更逐時歷史（缺值保留 `null` 不補 0） | ✅ Neon Free G3 已達 `6/6` 站 `ready_full_lags`（136 槽、`long_lags_missing=[]`、`freshness=0.207h`）；Canary Pooled TLS 唯讀實測通過 | ⏸️ GitHub Actions 真實 `event=schedule` 觸發驗收（更名新 Workflow ID 待合併後實測） |
| **W3 1／3／6h PM2.5 ML 預測** | ⚠️ 安全降級 `HTTP 503`（明示 `官方監測正常、真實 ML 預測仍未部署`） | ✅ G1 Linux Py3.12 Parity `18/18` PASS；G4 隔離 Canary `dpl_CqszM1kTvEqdzM68B9wMjzRFJCRg` 實測 `ml_runtime_ready=true`、六站 `+1h/+3h/+6h` 與 7/7 Cloud Smoke + HMAC Attestation PASS（`0 MiB CUDA`） | ⏸️ 正式 Production 切流尚未核准（正式站 `ml_live_verified=not_run`，API 實測 `ml_live_verified=false`）、Production Cutover（HOLD）、W3 Test 持續密封（`sealed_not_evaluated`） |
| **6h 活動時段比較與暴露估算（FR-06／08）** | ⚠️ 無已驗證未來預測時誠實回傳 `503 unavailable`、`0%` 覆蓋（不以現況／歷史冒充未來） | ✅ PR #56 統一 W3/W4/W5 離散覆蓋契約；手動 Synthetic Demo 展示誤差內保守不硬排與 2h `50%` 覆蓋（單位 `μg·h/m³`，非個人吸入劑量） | ⏸️ 待隔離 Canary 7-Case Smoke 通過且 Owner 核准切流後啟用 |
| **W4 受控 Domain Agent（FR-05）** | ✅ Agent-first 三分頁（AI 決策／空品地圖／分析依據）＋ Live **Rule-only** 確定性編排（`verify_output`＋去敏 Tool Trace） | ✅ Track B 30 題（A01–F05）於 Rule-only 與 Mock LLM 均達 `30/30` | ⏸️ 真實外部 LLM API（`external_llm_verified=not_run`）、P1 SHAP 可解釋性與跨日活動紀錄 |

---

## 現場展示操作流程（5 分鐘快速路線）

完整 5–8 分鐘簡報講稿詳見 [`docs/final/demo-script.md`](docs/final/demo-script.md)：

1. **開啟首頁（預設 Live Mode）**：進入 https://air-guard-ai-mu.vercel.app/ ，說明頁首「MOENV 金鑰／來源設定：已設定（個別資料依實際查詢結果判斷）」與「官方監測正常、真實 ML 預測仍未部署」之誠實狀態。
2. **切換臺中六座官方測站**：在地圖或列表切換西屯（`32`）、大里（`30`）、豐原（`28`）、忠明（`31`）、沙鹿（`29`）、臺灣大道（`88`），展示測站尺度定位與無道路級捏造原則。
3. **檢視官方 AQI 與活動指引**：確認官方發布 AQI、當小時 PM2.5、移動平均 PM2.5 三欄分離、發布／擷取時間、新鮮度徽章及 `moenv-aqi-rules-2025.1`（一般／敏感／未指定族群）。
4. **檢視 24h 逐時歷史趨勢**：說明 `AQX_P_13` 為環境部**每日批次更新**（非每小時即時流），缺值以空心圓點斷開絕不補 0。
5. **展示 Live 無模型安全降級**：指明未來 1／3／6h 預測與活動暴露估算誠實回傳 `503`／`0%` 覆蓋，以及 Live Rule-only Agent 回傳 `partial` 並可展開 6 步去敏 Tool Trace。
6. **手動切換「離線合成示範」**：切換至 Synthetic Demo（指出琥珀色「合成示範資料，非即時監測」橫幅），展示 1／3／6h 離散預測與 ±Validation MAE、活動時長 `2h` 之 `50%` 覆蓋率、失效情境（如 `stale_aqi`／`missing_model`）與 Agent `>6h` `out_of_horizon`。
7. **切回「正式模式（Live）」**：確認畫面立即清空合成預測並回復正式官方監測，展現跨模式非同步競態隔離。

---

## 歷史雲端驗收快照（2026-12-09 W6a／W6b2，非目前即時數值）

- **W6b2 Live MOENV 雲端正式驗收（`live_moenv_verified=passed`）**：2026-12-09 GitHub Actions [Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830) **6/6 Passed**（驗證 `AQX_P_07`、`AQX_P_432`、`AQX_P_13` 及兩項無模型 HTTP 503 保護；[Artifact #16263465151](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830/artifacts/16263465151)）。當日快照（西屯 AQI `52`、PM2.5 `9.0 μg/m³`、`AQX_P_13` 滯後 `17.42h`）僅屬 2026-12-09 驗收紀錄，**不是**目前即時值。
- **W6a Synthetic-only 回歸與初版驗收**：2026-12-09 [Run #48252207893](https://github.com/sam052003/AirGuard-AI/actions/runs/48252207893)（12/12 Passed）與加設金鑰後之 [Run #48261195869](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869)（`profile=synthetic_only` 10/10 Passed）。詳見 [W6a 驗收報告](docs/w6a-production-acceptance.md) 與 [W6b 驗收報告](docs/w6b-live-moenv-acceptance.md)。

---

## 1. 專題定位與研究背景

AirGuard AI 將環境部的**官方 AQI 與歷史每小時 PM2.5**、短期 ML 預測、官方活動建議及可追溯的 AI Agent 整合成情境式決策服務。主要使用情境是：「我接下來幾小時想慢跑 40 分鐘，哪個時段較值得考慮？依據是什麼？」

系統**只在有充分證據的測站尺度**提供比較；不將道路、巷弄或個人吸入量假裝已被官方測得。

### 研究背景（外部統計，非本系統成果）

- WHO 估計全球 **2019 年**室外空污造成約 **420 萬人過早死亡**。[來源](https://www.who.int/news-room/fact-sheets/detail/ambient-(outdoor)-air-quality-and-health)
- 環境部公布臺灣 PM2.5 年平均濃度由 **2019 年 16.2** 降至 **2025 年 12.8 μg/m³**，約改善 21%；須注意手動／自動監測口徑不同。[來源](https://enews.moenv.gov.tw/moenv-news/zh-tw/News/1844)
- 官方 AQI 由多種污染物及不同平均窗組成，**不等於模型預測的單一 PM2.5 濃度**。[官方指引](https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx)

---

## 2. 核心功能與範圍（v3 SRS）

| 分級 | 功能 | 交付界線 |
|---|---|---|
| **P0 必做** | 官方 AQI／測站地圖／歷史資料、資料品質、PM2.5 1／3／6h ML、活動指引 | 環境部資料＋正確時間戳與來源 |
| **P0 必做** | Agent Tool Calling、活動時段比較、Web Dashboard、來源卡、錯誤降級 | 至少 30 個 Agent 情境驗收 |
| **P0 必做** | **測站尺度**活動濃度×時間估算、ML 與 Agent 雙軌評估 | 單位 μg·h/m³，非個人實測吸入量 |
| **P1 可選** | SHAP 可解釋性、手動活動記錄與估算累積值 | 完成 P0 後加入；缺資料不得以 0 補 |
| **明確排除** | 道路級污染熱點、可靠低污染導航／改道排序、真實個人吸入劑量、醫療診斷 | 現有官方測站資料不能支撐道路級可信結論 |

詳見 [新版 SRS](docs/requirements.md) 與 [可行性審查](docs/feasibility-audit.md)。

---

## 3. 官方資料來源與取得限制

| 資料 | 來源 | 用途 |
|---|---|---|
| 即時 AQI | [AQX_P_432](https://data.moenv.gov.tw/dataset/detail/AQX_P_432) | 每小時 AQI、當小時 PM2.5、移動平均 PM2.5 與發布時間 |
| 歷史 AQI | [AQX_P_488](https://data.moenv.gov.tw/dataset/detail/AQX_P_488) | 按月歷史下載、趨勢與對照 |
| 逐時污染物 | [AQX_P_13](https://data.moenv.gov.tw/dataset/detail/AQX_P_13) | PM2.5 建模主資料（每日批次更新），00–23 小時寬表轉長表 |
| 測站地理 | [AQX_P_07](https://data.moenv.gov.tw/dataset/detail/AQX_P_07) | TWD97 座標、測站地址與基本資料（臺中市 6 站） |
| AQI 健康活動建議 | [官方指引](https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx) | Domain Rules（`moenv-aqi-rules-2025.1`，生效 2025-01-01）唯一正式依據 |

**API 接入注意**：環境部 API 需要會員 API Key（[API 說明](https://data.moenv.gov.tw/paradigm)），`MOENV_API_KEY` 僅置於本機 `.env` 或後端 Vercel Production Secret，**絕不提交至 GitHub**。

---

## 4. 系統架構（Production 現況 vs 離線／待授權邊界）

```mermaid
flowchart LR
    U["使用者瀏覽器"] -->|"HTTPS /api/v1/*"| FE["Vercel 前端：air-guard-ai\nNext.js 15 App Router\n預設 Live-first ＋ 手動 Synthetic Demo"]
    FE -->|"Server-side Rewrite"| BE["Vercel 後端：air-guard-ai-pm7m\nFastAPI Python 3.12 Lite\nW1 Parser ＋ W4 Rule-only Agent ＋ AQI Rules"]
    BE -->|"Live Mode（已上線）"| MOENV["環境部 API v2\nAQX_P_07 / 432 / 13"]
    BE -->|"Synthetic Demo（手動）"| DEMO["離線合成 6 站與 8 情境\n2026-12-01 14:00 TST"]
    BE -.->|"Issue #40 HOLD（尚未部署）"| ML["離線已驗證 W3 18 檔模型\n(models/w3_taichung6/ 本機 Git-ignored)"]
    BE -.->|"Issue #40 HOLD（尚未啟用）"| PG["雲端 PostgreSQL ＋ 每小時 AQX_P_432 Collector\n(CI PG16 契約已驗證，未建立實體)"]
```

LLM 解析情境與呼叫白名單工具，**數值運算、模型推論與官方活動規則判定一律由確定性程式執行**；系統不產生「官方未來 AQI」。詳細模組圖見 [`docs/architecture.mmd`](docs/architecture.mmd)、[`docs/agent-flowchart.mmd`](docs/agent-flowchart.mmd) 與 [期末最終報告 §4](docs/final/AirGuard_AI_Final_Report.md)。

---

## 5. 實驗摘要（皆來自已驗證報告，W3 Test 維持密封）

- **Track A（W2 Baseline ＋ W3 ML Validation，5 折擴張前向重擬合，Test 密封）**：臺中 6 站 × 1／3／6h（18/18 組）共同有效樣本下，最佳 ML 模型（XGBoost 10 組、Ridge 5 組、Random Forest 3 組）全面優於 Persistence（`Skill_MAE` **`+3.35%`～`+14.79%`**）與 24h Seasonal Naive；惟 6h 偏高濃度時段（`≥35.5 μg/m³`）呈負 Skill（`-9.59%`～`-14.22%`），詳見 [W2 報告](docs/w2-baseline-results.md) 與 [W3 報告](docs/w3-ml-results.md)。
- **Track B（W4 Domain Agent 30 題 A01–F05 合成驗收）**：Rule-only 與 Mock LLM 均達 **30/30（100%）**（Tool Selection 30/30、Source Completeness 18/18、Rule Consistency 3/3、Safe Fallback 23/23；Rule-only P50 `1.558 ms`／P95 `3.449 ms`）；真實外部 LLM 誠實標記 **`not_run`**，詳見 [W4 報告](docs/w4-agent-results.md)。

---

## 6. Proposal 交付與歷史版本（第二組）

| 交付項目 | 既有繳交版 | v3 修訂版與 Deep Research 補強 |
|---|---|---|
| ① Proposal Document | [原始 Word](docs/proposal/AirGuard_AI_Final_Proposal.docx) | [v3 Word](docs/proposal/AirGuard_AI_Proposal_Feasible_v3.docx) ｜ [Deep Research 補強 Word](docs/proposal/AirGuard_AI_Proposal_v3_第二組_DeepResearch_補強.docx) |
| ② Proposal Presentation | [原始簡報](docs/proposal/AirGuard_AI_Final_Proposal_Presentation.pptx) | [v3 簡報](docs/proposal/AirGuard_AI_Proposal_Presentation_Feasible_v3.pptx) ｜ [Deep Research 補強簡報](docs/proposal/AirGuard_AI_Presentation_v3_第二組_DeepResearch_補強.pptx) |
| ③ GitHub Repository | [本倉庫](https://github.com/sam052003/AirGuard-AI) | [期末專題最終報告（Markdown）](docs/final/AirGuard_AI_Final_Report.md) ｜ [展示腳本](docs/final/demo-script.md) ｜ [交付檢核清單](docs/final/submission-checklist.md) |
| ④ DESIGN.md | Git 歷史版本 | [最新 DESIGN.md](DESIGN.md) |

本組為**第二組**，組長林宏陽（7115056179），組員蔡明憲（7115056013）、許鈵昆（8114056002）。原始提案檔皆完整保留不覆蓋；**不虛構成員分工**。

---

## 7. 文件導覽

- **期末交付文件**：[AirGuard AI 期末專題最終報告](docs/final/AirGuard_AI_Final_Report.md)、[5–8 分鐘現場展示腳本](docs/final/demo-script.md)、[期末交付檢核清單](docs/final/submission-checklist.md)
- **規格與架構**：[DESIGN.md](DESIGN.md)、[需求與驗收規格（SRS v3）](docs/requirements.md)、[可實作性審查](docs/feasibility-audit.md)、[官方資料來源](docs/data-sources.md)、[API Contract（v0.3）](docs/api-contract.md)、[實驗計畫](docs/evaluation-plan.md)、[版本變更記錄](docs/decisions/2026-11-24-scope-decision.md)
- **W1–W6 實測與驗收報告**：[W1 資料接入與品質報告](docs/w1-data-integration.md)、[W2 Baseline 實測報告](docs/w2-baseline-results.md)、[W3 ML 實測報告](docs/w3-ml-results.md)、[W4 Agent 驗收報告](docs/w4-agent-results.md)、[W5 Web Dashboard 驗收報告](docs/w5-web-results.md)、[W6 Vercel 部署指南](docs/w6-vercel-deployment.md)、[W6a Production 驗收報告](docs/w6a-production-acceptance.md)、[W6b Live MOENV 驗收報告](docs/w6b-live-moenv-acceptance.md)
- **W6c 真實 ML 部署準備與 Release Gates（Issue #40 HOLD）**：[W6c1 模型預檢指南](docs/w6c-live-ml-readiness.md)、[W6c2a 執行期與持久化設計](docs/w6c2-model-runtime-and-storage.md)、[W6c2b 上線前決策與簽核](docs/w6c2b-model-rollout-decision.md)、[W6c2b2a Release Gates](docs/w6c2b2a-release-gates.md)、[W6c2b2b-Prep 免安裝路線圖](docs/w6c2b2b-no-install-roadmap.md)、[W6c2b2b-P1 Live-first 上線前置準備](docs/w6c2b2b-live-first-release-prep.md)
- **研究補充**：[Deep Research 證據集](research/deep-research-v3-evidence-2026-11-24.md)、[myplan 文件索引](myplan/README.md)、[測試清單](tests/README.md)

---

## 8. 本機設定與可重現執行步驟（Windows PowerShell，優先使用 `py`）

1. 在專案根目錄將 `.env.example` 複製為 `.env`，並填入向環境部申請的 `MOENV_API_KEY`（`.env` 已被 `.gitignore` 排除，切勿提交至 GitHub；系統環境變數 `$env:MOENV_API_KEY` 優先於 `.env`）：

```powershell
Copy-Item .env.example .env
# 編輯 .env 填入 MOENV_API_KEY=您的環境部金鑰
```

2. 安裝套件（套用 `requirements.lock.txt` 版本約束）並執行全部離線測試與合成資料驗證：

```powershell
py -m pip install -c requirements.lock.txt -e ".[ml]"
py -m unittest discover -s tests -v
py -m airguard --dataset AQX_P_13 --input data/fixtures/aqx_p_13_synthetic.json
```

3. 使用本機 `.env` 執行環境部官方 API 核對、W2／W3 重播、W4 30 題驗收與 W5／W6 本機 Web 啟動：

```powershell
# W1 真實官方快照保存（data/raw/ 已 Git ignore）與離線 SHA256 重算
py -m airguard --dataset AQX_P_07 --live --county 臺中市 --raw-dir data/raw/aqx_p_07_taichung
py -m airguard --dataset AQX_P_432 --live --county 臺中市 --raw-dir data/raw/aqx_p_432_taichung
py -m airguard --dataset AQX_P_13 --live --station-id 32 --limit 500 --max-pages 2 --on-duplicate dedup_identical --raw-dir data/raw/aqx_p_13_site32 --report-output data/normalized/aqx_p_13_site32_report.json
py -m airguard --dataset AQX_P_13 --input data/raw/aqx_p_13_site32 --station-id 32 --on-duplicate dedup_identical

# W2 Baseline（開發模式預設密封 Test；明示 --evaluate-test 核對 Frozen Split Manifest）
py -m airguard.baselines --input data/raw/aqx_p_13_site32 --station-id 32 --on-duplicate dedup_identical --split-manifest experiments/w2_frozen_split_manifest_site32.json --output-dir experiments/outputs/w2_site32_dev

# W3 ML 5 折擴張重擬合 Validation（強制核對 Frozen Split Manifest，Test 維持密封）
py -m airguard.ml --input data/raw/aqx_p_13_site32 --split-manifest experiments/w2_frozen_split_manifest_site32.json --on-duplicate dedup_identical --rolling-folds 5 --seed 42 --n-jobs 4 --output-dir experiments/outputs/w3_site32 --save-models-dir models/w3_site32

# W4 Domain Agent Track B 30 題離線合成驗收（Rule-only ＋ Mock LLM）
py -m airguard.agent --eval-track-b --output experiments/outputs/w4_track_b_report.json

# 本機啟動 FastAPI ＋ Next.js Web Dashboard（分開兩個視窗）
npm.cmd --prefix app ci
# 視窗 1：py -m airguard.api --mode synthetic_demo --host 127.0.0.1 --port 8000
# 視窗 2：npm.cmd --prefix app run dev

# 前端靜態檢查、Vitest（30 項）、正式建置與 Playwright E2E（6 組）
npm.cmd --prefix app run lint
npm.cmd --prefix app run typecheck
npm.cmd --prefix app test
npm.cmd --prefix app run build
npm.cmd --prefix app run test:e2e
```

---

## 9. Antigravity × ChatGPT × GitHub 開發協作規範

**目前實際由一位專案負責人主導，Antigravity 負責程式實作，ChatGPT 負責 PR 技術審核**（第二組三人課程提案資料維持不變，不預設另外兩人參與開發）。流程：GitHub Issue → Antigravity 功能分支與測試 → Pull Request → ChatGPT 查看最新 Diff／CI 並留言 → Antigravity 修正 → **專案負責人確認 CI 通過、無未解決 BLOCKER 後決定 Merge**。

- [AGENTS.md](AGENTS.md) ｜ [協作流程](docs/development-workflow.md) ｜ [Reviewer 固定清單](docs/reviewer-checklist.md) ｜ [依賴版本策略](docs/dependency-policy.md)
- [GitHub Actions Python CI](.github/workflows/python-ci.yml)（Python 3.11／3.12、CPU-only Linux Py3.12 合成 Parity、暫時性 PostgreSQL 16 整合）與 [Web CI](.github/workflows/web-ci.yml)（ESLint、TypeScript、Vitest 30 項、Next.js Build、Playwright E2E 6 組）
- 手動雲端煙霧測試工作流（零 Secrets、僅 `workflow_dispatch`）：[`w6a-cloud-smoke.yml`](.github/workflows/w6a-cloud-smoke.yml)、[`w6b-live-moenv-smoke.yml`](.github/workflows/w6b-live-moenv-smoke.yml)、[`w6c-live-ml-smoke.yml`](.github/workflows/w6c-live-ml-smoke.yml)
