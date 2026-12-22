# AirGuard AI｜智慧空氣品質預測與生活決策代理人

**物聯網數據分析與應用（AIoT-DA）｜三人團體期末專題**

**第二組｜組長：林宏陽（7115056179）｜組員：蔡明憲（7115056013）、許鈵昆（8114056002）**  
**研究與設計修訂：2026-11-24｜版本：v3（依公開資料重新收斂可實作範圍）**

> **目前 W6b2 Production Live MOENV 及 Synthetic-only 正式雲端驗收已通過，下一階段為 W6c 真實 W3 模型部署**：已完成 W1 環境部 `AQX_P_07`/`432`/`488`/`13` 驗證與快照重算、W2 Baseline（[docs/w2-baseline-results.md](docs/w2-baseline-results.md)）、W3 `Ridge`/`Random Forest`/`XGBoost` 5 折 Validation 實測與推論服務（[docs/w3-ml-results.md](docs/w3-ml-results.md)；Test 維持密封未評分）、W4 官方 AQI 規則（`moenv-aqi-rules-2025.1`）與 Domain Agent Track B 30 題合成驗收（[docs/w4-agent-results.md](docs/w4-agent-results.md)；Rule-only 與 Mock LLM 各 30/30，真實外部 LLM 標記 `not_run`）、W5 FastAPI 後端與 Next.js 響應式 Web Dashboard（[docs/w5-web-results.md](docs/w5-web-results.md)）、**W6a Vercel 雙專案正式部署與 Production Synthetic Demo 12/12 驗收通過**（Live Demo：https://air-guard-ai-mu.vercel.app/ ；GitHub Actions [Run #48252207893](https://github.com/sam052003/AirGuard-AI/actions/runs/48252207893)；詳見 [docs/w6a-production-acceptance.md](docs/w6a-production-acceptance.md)），以及 **W6b1 Live MOENV 接入準備與獨立雲端驗收工具**（`scripts/w6b_live_moenv_smoke.py`、`.github/workflows/w6b-live-moenv-smoke.yml`；詳見 [docs/w6b-live-moenv-acceptance.md](docs/w6b-live-moenv-acceptance.md)）。離線自動化驗證共 **Python 91 項、Vitest 22 項、Playwright E2E 4 組**；Live Demo 預設仍為固定 **2026-12-01 14:00 TST Synthetic Demo**，非即時環境部監測，**雲端 Live MOENV 已完成 6/6 正式驗收**（`live_moenv_verified=passed`）；待後續完成的是雲端 W3 Live 模型（`ml_live_verified=not_run`）、外部真實 LLM（`not_run`）、P1 SHAP 與 W6 期末整合報告；原始與 v3 提案文件均保留於 `docs/proposal/`。

## 線上示範與正式即時監測（W6c2b2b-P1 Live-first + 手動 Synthetic Demo）

- **線上網址**：https://air-guard-ai-mu.vercel.app/
- **預設模式（Live-first）與誠實狀態界線**：
  - **首次開啟與重新整理預設進入「正式模式（Live Mode）」**，直接顯示環境部官方即時資料：臺中六站座標（`AQX_P_07`）、官方即時 AQI／當小時 PM2.5／活動指引（`AQX_P_432`、`moenv-aqi-rules-2025.1`）與每日批次更新的歷史 PM2.5（`AQX_P_13`）。
  - 因真實 W3 1／3／6h 模型封包與雲端 PostgreSQL 逐時持久化尚未部署（`ml_live_verified=not_run`、`cloud_postgres=not_configured`），畫面會誠實提示「**官方監測正常、真實 ML 預測仍未部署**」，未來預測與活動估算安全降級為 `503 unavailable`（覆蓋率 `0%`），**絕不**以合成數值或當下／歷史濃度冒充未來預測；API 故障時亦**絕不自動回退**合成資料。
  - **手動切換「離線合成示範」**：使用者可隨時手動切換至 **Synthetic Demo（固定基準時間：2026-12-01 14:00 TST，Rule-only Planner）** 預覽 1／3／6h 離散預測、2h 50% 覆蓋暴露估算、8 種失效降級與 Agent Tool Trace；畫面明確標示「合成示範資料，非即時監測」。
- **正式驗收證據**：2026-12-09 透過 [`scripts/w6a_cloud_smoke.py`](scripts/w6a_cloud_smoke.py) 實測正式前端同源網域 **12/12 GET／POST／負向契約全數通過**，並於同日完成 **W6b2 Live MOENV 6/6 ＋ Synthetic-only 10/10** 雙重驗收，詳見 [W6a 正式驗收報告](docs/w6a-production-acceptance.md)、[W6b Live MOENV 報告](docs/w6b-live-moenv-acceptance.md) 與 [W6c2b2b-P1 Live-first 上線前置準備](docs/w6c2b2b-live-first-release-prep.md)。

### 系統展示截圖（2026-12-09 實機擷取自 Production Synthetic Demo）

| 臺中六站 Leaflet 地圖與合成示範警語 | 官方 AQI、1／3／6h 離散預測與 24h 歷史缺值圖表 |
|---|---|
| ![W6a 臺中六站地圖與清單](docs/screenshots/w6a/01-map-and-stations.png) | ![W6a AQI 與預測走勢圖](docs/screenshots/w6a/02-aqi-forecast-trend.png) |

| FR-06 保守時段比較與 FR-08 2h 50% 覆蓋估算（缺值未補 0） | W4 Rule-only Agent、`verify_output：通過` 與去敏 Tool Trace |
|---|---|
| ![W6a 活動比較與暴露估算](docs/screenshots/w6a/03-activity-exposure.png) | ![W6a Rule-only Agent 與 Tool Trace](docs/screenshots/w6a/04-agent-tool-trace.png) |

### W6b2 正式 Live MOENV 驗收（2026-12-09）

- **官方 Live MOENV 6/6 Passed**：[GitHub Actions Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830)，[JSON／Markdown Artifact #16263465151](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830/artifacts/16263465151)；正式同源 API 驗證 `AQX_P_07` 臺中 6 站、`AQX_P_432` AQI 與當小時 PM2.5、`AQX_P_13` 逐時歷史，並確認 Live 無 W3 模型時的兩項 HTTP 503 安全降級正確。
- **Synthetic-only 回歸 10/10 Passed**：[GitHub Actions Run #48261195869](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869)，[Artifact #16261923899](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869/artifacts/16261923899)，`profile=synthetic_only`；證實啟用 Production MOENV Secret 後原有示範功能未退化。
- **測試快照與限制**：2026-12-09 16:25 TST 西屯站 AQI 52、當小時 PM2.5 9 μg/m³，官方發布 16:00；`AQX_P_13` 最新歷史為 2026-12-08 23:00 TST（資料滯後 17.42h，依每日批次更新）。以上僅為驗收當時的資料快照，**不是固定的目前值或真實 W3 預測**。
- **驗收界線**：`live_moenv_verified=passed`、`synthetic_only_regression=passed`；`ml_live_verified=not_run`、`external_llm_verified=not_run`。金鑰只存放於既有 FastAPI 後端 Vercel Production Sensitive Environment Variable，未提交於 GitHub。
- 詳細證據見 [W6b Live MOENV 正式驗收文件](docs/w6b-live-moenv-acceptance.md)。兩個 Artifacts 預計 2026-12-23 到期，請於到期前保存供期末報告引用。

## 1. 專題定位

AirGuard AI 將環境部的**官方 AQI 與歷史每小時 PM2.5**、短期 ML 預測、官方活動建議及可追溯的 AI Agent 整合成情境式決策服務。主要使用情境是：「我接下來幾小時想慢跑 40 分鐘，哪個時段較值得考慮？依據是什麼？」

系統**只在有充分證據的測站尺度**提供比較；不將道路、巷弄或個人吸入量假裝已被官方測得。

### 研究背景（外部統計，非系統成果）

- WHO 估計全球 **2019 年**室外空污造成約 **420 萬人過早死亡**。[來源](https://www.who.int/news-room/fact-sheets/detail/ambient-(outdoor)-air-quality-and-health)
- 環境部公布臺灣 PM2.5 年平均濃度由 **2019 年 16.2** 降至 **2025 年 12.8 μg/m³**，約改善 21%；須注意手動／自動監測口徑不同。[來源](https://enews.moenv.gov.tw/moenv-news/zh-tw/News/1844)
- 官方 AQI 由多種污染物及不同平均窗組成，**不等於模型預測的單一 PM2.5 濃度**。[官方指引](https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx)

## 2. 核心功能與範圍

| 分級 | 功能 | 交付界線 |
|---|---|---|
| **P0 必做** | 官方 AQI／測站地圖／歷史資料、資料品質、PM2.5 1／3／6h ML、活動指引 | 環境部資料＋正確時間戳與來源 |
| **P0 必做** | Agent Tool Calling、活動時段比較、Web Dashboard、來源卡、錯誤降級 | 至少 30 個 Agent 情境驗收 |
| **P0 必做** | **測站尺度**活動濃度×時間估算、ML 與 Agent 雙軌評估 | 單位 μg·h/m³，非個人實測吸入量 |
| **P1 可選** | SHAP 可解釋性、手動活動記錄與估算累積值 | 完成 P0 後加入；缺資料不得以 0 補 |
| **明確排除** | 道路級污染熱點、可靠低污染導航／改道排序、真實個人吸入劑量 | 現有官方測站資料不能支撐道路級可信結論 |

**P1 是有公開方法可實作的擴充，不是本次最低驗收阻擋項**。詳見 [新版 SRS](docs/requirements.md) 與 [可行性審查](docs/feasibility-audit.md)。

## 3. 官方資料與取得限制

| 資料 | 來源 | 用途 |
|---|---|---|
| 即時 AQI | [AQX_P_432](https://data.moenv.gov.tw/dataset/detail/AQX_P_432) | 每小時 AQI、污染物與發布時間 |
| 歷史 AQI | [AQX_P_488](https://data.moenv.gov.tw/dataset/detail/AQX_P_488) | 按月歷史下載、趨勢與對照 |
| 逐時污染物 | [AQX_P_13](https://data.moenv.gov.tw/dataset/detail/AQX_P_13) | PM2.5 建模主資料，00–23 小時寬表轉長表 |
| 測站地理 | [AQX_P_07](https://data.moenv.gov.tw/dataset/detail/AQX_P_07) | 座標、測站地址與基本資料 |
| AQI 健康活動建議 | [官方指引](https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx) | Domain Rules 的唯一正式版本依據 |

**API 接入注意**：環境部 API 需要會員 API Key，請先申請並放在本機 `.env` 或部署秘密變數，**不要 Commit 到 GitHub**。歷史公開資料可按官方提供方式下載，快取與 Demo 必須標明資料時間，不宣稱快取是即時資料。[API 說明](https://data.moenv.gov.tw/paradigm)

## 4. 系統架構

```text
① Web UI／站點地圖 → ② Query Interpreter → ③ 受限 Planner Agent
  → ④ 資料取得與品質檢查 → ⑤ ML／分析／暴露估算
  → ⑥ 官方 Domain Rules → ⑦ 時段決策／保守排名 → ⑧ 圖表／引用／稽核
```

LLM 解析情境與呼叫白名單工具，**數值運算、模型推論、官方活動規則判定必須由確定性程式執行**。模型只有測站 **PM2.5 1、3、6 小時**預測，不產生官方未來 AQI。

## 5. 實驗規劃

- **Track A（ML）**：Persistence、Seasonal Naive vs Ridge／Random Forest／XGBoost；按時間 70／15／15＋Rolling-origin；MAE、RMSE、Skill Score，分時距與測站分析。
- **Track B（Agent／決策）**：≥30 固定情境；工具選擇正確率、來源完整率、官方規則一致率、安全降級率、P50／P95 延遲。
- **估算指數單元測試**：計算 `Σ(濃度 μg/m³ × 時長 h)` 的結果、單位與未知區間；不評估個人醫療安全性。

**沒有訓練完成的模型或實驗結果時，所有數字都應維持「待實測」。**

## 6. 四項 Proposal 交付與歷史版本

| 交付項目 | 既有繳交版 | 最新可行性修訂 |
|---|---|---|
| ① Proposal Document | [原始 Word](docs/proposal/AirGuard_AI_Final_Proposal.docx) | [v3 Word](docs/proposal/AirGuard_AI_Proposal_Feasible_v3.docx) |
| ② Proposal Presentation | [原始簡報](docs/proposal/AirGuard_AI_Final_Proposal_Presentation.pptx) | [v3 簡報](docs/proposal/AirGuard_AI_Proposal_Presentation_Feasible_v3.pptx) |
| ③ GitHub Repository | [本倉庫](https://github.com/sam052003/AirGuard-AI) | 本 README 與資料來源／評估／需求規格 |
| ④ DESIGN.md | Git 歷史版本 | [最新 DESIGN](DESIGN.md) |

本組為**第二組**，組長林宏陽（7115056179），組員蔡明憲（7115056013）、許鈵昆（8114056002）。**目前不預先分工**。

## 7. 文件導覽與目前狀態

- [Deep Research｜五個思維模式、三項爭論及十個深度問題](research/deep-research-v3-evidence-2026-11-24.md) — 追加原始文獻、正反證據、共識、未解問題及本組驗證方案。

- [DESIGN.md](DESIGN.md) — 八模組、資料流、AI Agent、ML、API 與安全條件。
- [可實作性審查](docs/feasibility-audit.md) — 逐項判斷公開資料是否足以支援。
- [需求與驗收規格](docs/requirements.md) — FR-01～FR-12、P0／P1／排除範圍。
- [官方資料來源](docs/data-sources.md) — 欄位、授權碼、下載與可靠性風險。
- [實驗計畫](docs/evaluation-plan.md)、[W2 Baseline 實測報告](docs/w2-baseline-results.md)、[W3 ML 實測報告](docs/w3-ml-results.md)、[W4 Agent 驗收報告](docs/w4-agent-results.md)、[W5 Web Dashboard 驗收報告](docs/w5-web-results.md)、[W6 Vercel 部署指南](docs/w6-vercel-deployment.md)、[W6a Production 正式驗收報告](docs/w6a-production-acceptance.md)、[W6b Live MOENV 正式驗收報告](docs/w6b-live-moenv-acceptance.md)、[W6c1 真實 W3 模型部署準備指南](docs/w6c-live-ml-readiness.md)、[W6c2a 模型執行期與持久化設計](docs/w6c2-model-runtime-and-storage.md)、[W6c2b 模型上線前決策與簽核文件](docs/w6c2b-model-rollout-decision.md)、[W6c2b2a 真實模型解阻與 Canary Release Gates](docs/w6c2b2a-release-gates.md)、[W6c2b2b-Prep 免安裝 Linux 路線圖與授權清單](docs/w6c2b2b-no-install-roadmap.md)、[W6c2b2b-P1 Live-first 與真實 ML 上線前置準備](docs/w6c2b2b-live-first-release-prep.md) 與 [開發路線圖](docs/implementation-roadmap.md)。
- [版本變更記錄](docs/decisions/2026-11-24-scope-decision.md) — 說明為何取消路線導航必做承諾。
- [myplan 文件索引](myplan/README.md) — 後續原始摘要與研究需求的重新整合。

**目前狀態**：W1–W6c2b2b-P1（官方資料工程、W2 Baseline、W3 ML Validation、W4 Domain Agent、W5 FastAPI + Next.js Web Dashboard、W6a Vercel 雙專案正式部署驗收、W6b2 Live MOENV 雲端驗收、W6c1–W6c2b2b-Prep 免安裝 Linux 合成 Parity CI 與 Canary Dry-Run，以及 **W6c2b2b-P1 預設 Live-first 前端、誠實區分 MOENV 金鑰設定與個別資料可用狀態、依 `model_bundle_ready` 與 API 原因區分未部署／過期／推論失敗、受信任載入器雙重 SHA／18 模型／ABI 防護與停用 ML Canary 範本**）已完成 **Python 150 項離線測試（另含 CI 真實 PostgreSQL 16 `[ml-cpu,postgres]` 整合測試 5 項，合計 155 項）＋ Vitest 30 項 ＋ Playwright E2E 6 組**驗證、本機真實 API 煙霧檢查、本機六站 W3 精選 18 模型匯出與 Windows 基線實測（詳見 [W6c2b2b-P1 Live-first 上線前置準備](docs/w6c2b2b-live-first-release-prep.md) 與 [W6c2b2b-Prep 免安裝路線圖](docs/w6c2b2b-no-install-roadmap.md)），以及 **2026-12-09 正式同源網址 `https://air-guard-ai-mu.vercel.app` 之 W6a 12/12 與 W6b2 6/6 實測**。雲端 `live_moenv_verified=passed`；**WSL2／Docker 非必要本機先決條件**，但在 Issue #40 尚未核准私有模型傳輸與雲端資源前，真實 W3 18 檔 Linux Python 3.12 ABI 維持 `blocked`、Vercel 實際 ML Function 體積維持 `not_run`、雲端 PostgreSQL 維持 `not_configured`、每小時排程維持 `disabled`、雲端 `ml_live_verified=not_run`、真實外部 LLM 維持 `not_run`，W3 Test 維持密封，P1 SHAP 與 W6 期末報告尚未開發。


## 8. W1–W6a 官方資料接入、Baseline、ML 模型、Domain Agent、Web Dashboard 與 Production Synthetic Demo（2026-12-09）

- **已寫程式與測試**：
  - W1：環境部 `AQX_P_07` 測站座標解析、`AQX_P_432` 與 `AQX_P_488` 的官方 AQI／當小時 PM2.5／移動平均 PM2.5 分離、`AQX_P_13` 的 24 小時寬表轉長表、分頁擷取與嚴格白名單 `filters` 驗證、原始分頁回應快照保存（`--raw-dir`）與離線重算（`--input <raw_dir>`，含 `manifest.source_id` 資料集一致檢查）、分離檔案完整性（`snapshot_integrity_verified`）與官方來源證據（`official_origin_evidence`，離線快照不宣稱已獨立加密核實官方來源）、同站同時刻重複紀錄策略、每站×每月完整率（嚴格區分完整首尾日曆月、日曆涵蓋率≥80%月與局部視窗月）、有限正數 QC 門檻與嚴格標準 JSON（`allow_nan=False`）及 `.env` 環境變數載入與 Key 保護。
  - W2：`src/airguard/baselines.py` 實作 `1/3/6h` `Persistence` 與 `Seasonal Naive (24h)`、依明確時區 UTC timestamp 防洩漏查詢、目標時間先後 70／15／15 切分、版本化 Frozen Split Manifest（`w2.split.v2`，完整鎖定多來源 SHA256、每站正規化序列 SHA256、站點集合、QC 參數與 UTC 切分邊界）、預設密封測試集（`--evaluate-test` 強制驗證既有 `--split-manifest` 且禁止同時 `--save-split-manifest`）、Validation 5 折 rolling-origin、共同有效樣本（matched pairs）公平比較、Skill Score 與 CSV／JSON 報告輸出。
  - W3：`src/airguard/features.py`（`w3.features.v1`，42 維嚴格因果 UTC lag 0/1/3/6/12/24/48/168h、過去 3/6/12/24h trailing rolling、缺值旗標與週期性時間特徵，缺值保留 `NaN` 不補 0）與 `src/airguard/ml.py`（`w3.v1`、`Ridge`／`Random Forest`／`XGBoost`、5 折擴張視窗前向重擬合、Train-only Imputer／Scaler、強制核對既有 `w2.split.v2` Frozen Split Manifest、Test 預設密封與 `PM25ForecastService` 版本化模型推論介面）。
  - W4：`src/airguard/agent/` 實作環境部現行官方 AQI 六級距規則（`moenv-aqi-rules-2025.1`，生效 `2025-01-01`）、8 項白名單工具（`list_stations`、`get_official_aqi`、`get_pm25_history`、`forecast_pm25`、`get_official_guidance`、`compare_windows`、`estimate_exposure_index`、`verify_output`）、伺服器端證據綁定／指引與預測時間信任邊界鎖定（`as_of_utc`/`origin_at_utc`/`target_at_utc` 明確時區與獨立檢核）、跨請求有界執行器（逾時結果不回寫證據與並行 per-call `MOENVClient` timeout）、涵蓋 Planner 與工具的完整 request deadline、`RuleOnlyPlanner` 與可替換 `LLMToolPlanner`（`MockLLMToolClient`／`OpenAICompatibleLLMClient`）、W1／W3 安全接線（`LiveW1W3ToolProvider`）、Prompt Injection／假 URL／未接地數字攔截與零洩漏去敏 `trace_id`，以及 Track B 30 題可執行驗收框架。
  - W5：`src/airguard/api/`（FastAPI 7 項 `/api/v1/*` 端點、嚴格 `live` vs `synthetic_demo` 隔離、Server Time Policy、CORS 白名單、64 KiB 請求上限、速率限制、去敏錯誤處理與 `docs/api-contract.md` v0.3／`docs/schemas/w5-api.schema.json`）與 `app/`（Next.js App Router + TypeScript + Tailwind CSS 響應式 Web Dashboard，含臺中六站 Leaflet 地圖、官方 AQI 與 W3 1／3／6h 預測分卡、歷史缺值斷點與離散預測 SVG 圖表、FR-06 保守時段比較、FR-08 測站濃度×時間指數、W4 Rule-only Agent 查詢與 Tool Trace，以及 8 種合成失效／邊界展示情境）。
  - W6a／W6b／W6c1 Vercel 部署與驗收準備：`api/__init__.py`＋`api/index.py`、`pyproject.toml` `[tool.vercel] entrypoint = "api.index:app"`、根目錄 `vercel.json`（Fluid Compute 相容，不設 `memory` 且不設衝突 `rewrites`）、延遲載入 W3 ML 套件、前端 fail-closed 503 與 64 KiB 串流保護、W6a 雲端煙霧腳本（`w6a_no_key`／`synthetic_only`）、W6b Live MOENV 煙霧腳本（`w6b_no_model`／`moenv_only`）、**W6c1 唯讀模型封包預檢工具（`scripts/w6c_model_preflight.py`）、Live 逐時 PM2.5 因果融合契約（`src/airguard/live_history.py`，`w6c.hourly_fusion.v1`）、W6c Live W3 ML 專用煙霧腳本（`scripts/w6c_live_ml_smoke.py` 與手動 `.github/workflows/w6c-live-ml-smoke.yml`）**、`AQX_P_432` `pm2.5_avg` 補齊、`AQX_P_13` `accessible_range` 揭露與 Live GET 速率限制保護。
- **自動化離線驗證已通過**：Python **150 項**離線單元／整合測試（另有 CI 真實 PostgreSQL 16 `[ml-cpu,postgres]` 整合測試 **5 項**，總計 **155 項**）、前端 **Vitest 30 項**元件／組態／Live-first／串流限制與非同步競態測試及 **Playwright 桌面／手機／Live-first／競態 E2E 6 組**全數通過；`data/fixtures/` 與 `synthetic_demo` 內均為**合成測試資料，不是官方監測結果**。
- **本機已完成真實 API 驗證、W2 Baseline、W3 Validation、W4 Track B 與 W5 本機煙霧檢查**：確認臺中市 6 座官方測站（豐原 `28`、沙鹿 `29`、大里 `30`、忠明 `31`、西屯 `32`、臺灣大道 `88`）。W3 Validation 5 折擴張重擬合全五模型共同交集於 6 站 × 1／3／6h（18/18 組）皆優於 Persistence（`Skill_MAE` `+3.35%`～`+14.79%`）；W4 Track B 30 題（A01–F05）於 Rule-only 與 Mock LLM 均達 30／30 通過（真實外部 LLM 未執行，標記 `not_run`）；W5 本機實測確認 `AQX_P_432`／`AQX_P_07`／`AQX_P_13` 端點串接正常，並實證 `AQX_P_13` 日批次延遲時 W3 推論依新鮮度門檻正確降級回傳 `HTTP 503`。W3 Test 維持密封未評分。
- **未完成／待後續階段**：已完成 **W6a Synthetic Demo 雙專案公開部署與 12/12 Production 同源 API 驗收**（Live Demo：https://air-guard-ai-mu.vercel.app/ ，固定基準時間 `2026-12-01 14:00 TST`，絕不等同當下臺中真實監測或 Live 模型）；尚未驗證與待後續開發項目為 **雲端 W3 Live 模型與即時滾動歷史緩衝（`ml_live_verified=not_run`）、真實外部 LLM 驗收（`external_llm_verified=not_run`）、P1 SHAP、經負責人授權之最終 Test 評分及 W6 期末報告**。
- 詳見 [W1 驗證報告](docs/w1-data-integration.md)、[W2 Baseline 實測報告](docs/w2-baseline-results.md)、[W3 ML 實測報告](docs/w3-ml-results.md)、[W4 Agent 驗收報告](docs/w4-agent-results.md)、[W5 Web 驗收報告](docs/w5-web-results.md)、[W6 Vercel 部署指南](docs/w6-vercel-deployment.md) 與 [W6a Production 正式驗收報告](docs/w6a-production-acceptance.md)；Python 3.10+、Node.js 20+。

### Windows PowerShell 設定與執行步驟（優先使用 `py`）

1. 在專案根目錄將 `.env.example` 複製為 `.env`，並填入向環境部申請的 `MOENV_API_KEY`（`.env` 已被 `.gitignore` 排除，切勿提交至 GitHub；若系統已設定 `$env:MOENV_API_KEY`，程式會優先使用系統環境變數）：

```powershell
Copy-Item .env.example .env
# 編輯 .env 填入 MOENV_API_KEY=您的環境部金鑰
```

2. 安裝套件（套用 `requirements.lock.txt` 版本約束）並執行離線單元測試與合成資料驗證：

```powershell
py -m pip install -c requirements.lock.txt -e ".[ml]"
py -m unittest discover -s tests -v
py -m airguard --dataset AQX_P_13 --input data/fixtures/aqx_p_13_synthetic.json
```

3. 使用本機 `.env` 或 `$env:MOENV_API_KEY` 執行環境部官方 API 真實資料核對、保存原始各頁回應快照（`--raw-dir`，位於已被 Git ignore 的 `data/raw/`）並驗證離線快照重算：

```powershell
py -m airguard --dataset AQX_P_07 --live --county 臺中市 --raw-dir data/raw/aqx_p_07_taichung
py -m airguard --dataset AQX_P_432 --live --county 臺中市 --raw-dir data/raw/aqx_p_432_taichung
py -m airguard --dataset AQX_P_488 --live --station-id 32 --limit 100 --raw-dir data/raw/aqx_p_488_site32
py -m airguard --dataset AQX_P_13 --live --station-id 32 --limit 500 --max-pages 2 --on-duplicate dedup_identical --raw-dir data/raw/aqx_p_13_site32 --report-output data/normalized/aqx_p_13_site32_report.json

# 不需網路與 API Key，直接由本機原始回應快照驗證 SHA256 並重算一致的品質報告
py -m airguard --dataset AQX_P_13 --input data/raw/aqx_p_13_site32 --station-id 32 --on-duplicate dedup_identical

# 執行 W2 Baseline（開發模式：預設密封 Test，並核對版本化 Frozen Split Manifest）
py -m airguard.baselines --input data/raw/aqx_p_13_site32 --station-id 32 --on-duplicate dedup_identical --split-manifest experiments/w2_frozen_split_manifest_site32.json --output-dir experiments/outputs/w2_site32_dev

# 驗證版本化 Frozen Split Manifest 並明示 --evaluate-test 執行最終測試集評分
py -m airguard.baselines --input data/raw/aqx_p_13_site32 --station-id 32 --on-duplicate dedup_identical --split-manifest experiments/w2_frozen_split_manifest_site32.json --evaluate-test --output-dir experiments/outputs/w2_site32

# 執行 W3 ML（Ridge／RF／XGBoost）5 折擴張重擬合 Validation（強制核對既有 Frozen Split Manifest，Test 維持密封）
py -m airguard.ml --input data/raw/aqx_p_13_site32 --split-manifest experiments/w2_frozen_split_manifest_site32.json --on-duplicate dedup_identical --rolling-folds 5 --seed 42 --n-jobs 4 --output-dir experiments/outputs/w3_site32 --save-models-dir models/w3_site32

# 執行 W4 Domain Agent Track B 30 題離線合成驗收（Rule-only ＋ Mock LLM，不需 API Key）
py -m airguard.agent --eval-track-b --output experiments/outputs/w4_track_b_report.json

# 執行 W5 Web Dashboard（離線合成示範，不需 API Key；請分開兩個視窗執行）
npm.cmd --prefix app ci
# 視窗 1：啟動 FastAPI 後端（http://127.0.0.1:8000）
py -m airguard.api --mode synthetic_demo --host 127.0.0.1 --port 8000
# 視窗 2：啟動 Next.js 前端（瀏覽器開啟 http://127.0.0.1:3000）
npm.cmd --prefix app run dev

# 執行 W5 前端靜態檢查、Vitest 元件測試、正式建置與 Playwright E2E
npm.cmd --prefix app run lint
npm.cmd --prefix app run typecheck
npm.cmd --prefix app test
npm.cmd --prefix app run build
npm.cmd --prefix app run test:e2e
```


## 9. Antigravity × ChatGPT × GitHub 開發協作規範（2026-11-24）

**目前實際由一位專案負責人主導，Antigravity 負責程式實作，ChatGPT 負責 PR 技術審核**（第二組三人課程提案資料維持不變，不預設另外兩人參與開發）。流程：GitHub Issue → Antigravity 功能分支與測試 → Pull Request → ChatGPT 查看最新 Diff／CI 並留言 → Antigravity 修正（需要時）→ **專案負責人確認 CI 通過、無未解決 BLOCKER 後決定 Merge**。不需第二位真人核准；ChatGPT `COMMENTED` 不等於正式 GitHub `APPROVED`，亦不會自動巡檢或合併。

- [AGENTS.md](AGENTS.md)：提供 Antigravity 與 ChatGPT 的權責、P0／P1 邊界與不允許行為。
- [協作流程](docs/development-workflow.md)、[Reviewer 固定清單](docs/reviewer-checklist.md)。
- [API Contract](docs/api-contract.md)：`/api/v1` v0.3 正式契約（`src/airguard/api/` 已實作，**外部公開環境尚未部署**）。
- [真實資料驗證 Gate](docs/data-validation-protocol.md)、[依賴版本策略](docs/dependency-policy.md)。
- [Agent 30 情境驗收規格](docs/agent-test-plan.md)：W4 已完成 Rule-only 與 Mock LLM 雙模式 30/30 合成實測（真實外部 LLM 標記 `not_run`）。
- [Antigravity W1 下一步 Prompt](docs/prompts/antigravity-w1-next.md)與[ChatGPT PR 審核 Prompt](docs/prompts/chatgpt-pr-review.md)。
- [GitHub Actions Python CI](.github/workflows/python-ci.yml) 與 [Web CI](.github/workflows/web-ci.yml)：只驗證離線合成資料／契約範例／Playwright 合成 E2E；真實官方 API 須在專案負責人持有金鑰的本機另行驗證。

.github/PULL_REQUEST_TEMPLATE.md 為 PR 模板，`.github/ISSUE_TEMPLATE/` 為 Issue 模板；建議倉庫管理員為 `main` 啟用 PR、Python CI 與禁止 Force Push，**但不要設定強制其他 Reviewer Approve**。目前 GitHub Rulesets 並未自動啟用，文件和 CI 檔本身也不會變更倉庫保護設定。


## 10. 第二組定稿版 Word／PPT（Deep Research 補強）

- [第二組 v3 Proposal Document（Deep Research 補強）](docs/proposal/AirGuard_AI_Proposal_v3_第二組_DeepResearch_補強.docx)：包含第二組組員資訊、五個思維模式、三項專業爭論與十個深度理解問題。
- [第二組 v3 Proposal Presentation（Deep Research 補強）](docs/proposal/AirGuard_AI_Presentation_v3_第二組_DeepResearch_補強.pptx)：與報告相同的組員及研究架構。
- [Deep Research 文字版與研究證據](research/deep-research-v3-evidence-2026-11-24.md)。

以上為**2026-11-24 修訂文件**；原始提案與前次 v3 Word／PPT 均保留作版本追溯，不覆蓋或冒稱當時已包含修改。正式繳交平台若需要直接上傳檔案，仍須依課程規定另行提交。
