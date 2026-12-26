# AirGuard AI｜智慧空氣品質預測與生活決策代理人

## 🌐 Live Demo（正式線上系統）

### **[立即開啟 AirGuard-AI → https://air-guard-ai-mu.vercel.app/](https://air-guard-ai-mu.vercel.app/)**

**Real ML Live 已上線｜2026-12-26 正式驗收：7/7 Live Smoke PASS、臺中六站 × +1/+3/+6 小時共 18/18 真實預測 PASS。**  
預設為 **Live Mode**，使用環境部官方資料、Neon PostgreSQL 逐時歷史及已驗證的 W3 ML 模型（`w3-v1-f25afb32-ffca6a0b`），`is_synthetic=false`。系統提供官方 AQI／PM2.5、活動暴露估算與 Rule-only 決策代理人。

### 📸 系統畫面展示

> **截圖日期：2026-12-22（正式 Live 網站實拍）**。下列畫面是**12/26 真實 ML 切流之前**的歷史 UI 快照，因此部分畫面仍顯示「ML 尚未部署」及安全降級訊息；**並非目前線上 ML 狀態**。目前的 ML 上線結果請以 [Live Demo](https://air-guard-ai-mu.vercel.app/) 與下方 2026-12-26 驗收紀錄為準。截圖未修圖，且不將當時監測值視為目前數值。

| 桌面版：正式 Live 狀態與臺中六站地圖 | 手機版：響應式 Live 介面 |
|:---:|:---:|
| ![AirGuard-AI 桌面版：Live 狀態與六站地圖，拍攝於 2026-12-22](docs/screenshots/w6-final-live/01-desktop-live-hero-map.png) | <img src="docs/screenshots/w6-final-live/04-mobile-live-responsive.png" alt="AirGuard-AI 手機版 Live 介面，拍攝於 2026-12-22" width="280" /> |

| 官方 AQI 與 24 小時歷史趨勢 | 活動估算與 Rule-only Agent Trace |
|:---:|:---:|
| ![AirGuard-AI AQI 與歷史 PM2.5，拍攝於 2026-12-22](docs/screenshots/w6-final-live/02-desktop-live-aqi-trend.png) | ![AirGuard-AI 活動與 Agent Trace，拍攝於 2026-12-22](docs/screenshots/w6-final-live/03-desktop-live-activity-agent.png) |

<details>
<summary>另外查看離線合成示範（Synthetic Demo）畫面</summary>

![手動切換 Synthetic Demo 的歷史截圖，非真實線上 ML](docs/screenshots/w6-final-live/05-desktop-synthetic-demo-manual.png)

此畫面為手動切換的離線合成資料（`is_synthetic=true`），不可當作官方即時監測或真實 ML 預測結果。

</details>

---

**物聯網數據分析與應用（AIoT-DA）｜三人團體期末專題**  
**第二組｜組長：林宏陽（7115056179）｜組員：蔡明憲（7115056013）、許鈵昆（8114056002）**  
**研究與設計版本：v3｜Production ML Cutover 更新：2026-12-26（PR #72）**

## ✅ Production Real ML 上線驗收（2026-12-26）

| 驗收項目 | 結果 |
|---|---|
| 原網站 Live ML Smoke | **7/7 PASS**，0 failed、0 degraded、0 blocked（外部腳本驗收） |
| 六站 × 三時距真實預測 | **18/18 PASS**，六站 `28/29/30/31/32/88`，+1／+3／+6h |
| Model Runtime | `model_bundle_ready=true`、`ml_runtime_ready=true`、`model_trust_status=verified_pinned` |
| 模型來源、資料來源 | Private Blob 完整性 SHA256 綁定、Neon Pooled TLS 唯讀逐時歷史、環境部官方 AQI |
| 活動估算／Agent／安全契約 | 7/7 中含 1h 100% 覆蓋、2h 50% 覆蓋（不內插）、Rule-only Agent、非法時距與假未來來源 HTTP 422 拒絕 |
| HMAC 驗簽 | **外部離線驗簽 PASS**（含 Deployment ID、簽章及 Manifest 三項負向測試）；**線上 `ml_live_verified=false`／`not_attested`**，尚未將憑證配置於 Production |
| 正式 Deployment | `dpl_BMA4Q7wrJxPdrtXR9oNEz3PFfiqv`（[PR #72](https://github.com/sam052003/AirGuard-AI/pull/72)；Merge `79a7def`） |

> **誠實邊界**：真實 ML 預測已通過外部 7/7 與 18/18 驗收，但線上 Health 的 `ml_live_verified` 仍為 `false`（`not_attested`），不能誤稱線上簽章狀態已通過。Agent 為 **Rule-only**（`llm_ready=false`，尚未啟用外部 LLM）；離線 Validation MAE 是模型誤差參考，**不是**個別預測信賴區間；逐時長 lag 仍可能缺值，系統遵循不補零、安全降級。

**期末文件**：[最終報告](docs/final/AirGuard_AI_Final_Report.md) ｜ [5–8 分鐘展示腳本](docs/final/demo-script.md) ｜ [交付檢核清單](docs/final/submission-checklist.md) ｜ [系統設計](DESIGN.md)

### 現場 Demo 建議流程（Live-first）

1. 開啟 [Live Demo](https://air-guard-ai-mu.vercel.app/)；確認 Live 模式及官方資料時間戳、來源、新鮮度。
2. 於六站地圖切換西屯（32）、大里（30）、豐原（28）、忠明（31）、沙鹿（29）、臺灣大道（88）。
3. 展示官方 AQI／PM2.5、24h 歷史趨勢與 **非合成** +1／+3／+6h W3 模型預測，辨別模型預測與官方現況。
4. 展示活動估算與 Agent 判斷依據；說明 MAE 誤差內採保守比較，以及 2h 不支援時點不內插。
5. 如需展示離線合成情境，手動切換 Synthetic Demo，並清楚標示與正式即時資料不同；展示後切回 Live。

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

## 4. 系統架構（2026-12-26 Production Real ML Live）

```mermaid
flowchart LR
    U["使用者"] --> FE["Vercel Next.js 前端：air-guard-ai<br/>Live-first／手動 Synthetic Demo"]
    FE -->|"/api/v1/*"| BE["Vercel FastAPI Python 3.12：air-guard-ai-pm7m"]
    BE --> MOENV["環境部 API：AQX_P_07／432／13"]
    BE --> PG["Neon PostgreSQL<br/>逐時歷史（唯讀）"]
    COL["Cloudflare Scheduler + GitHub Actions<br/>G3 逐時收集"] --> PG
    BE --> BLOB["Vercel Private Blob<br/>W3 18 組已驗證 ML 模型"]
    BE --> RULES["Rule-only Agent + 官方 AQI 活動指引"]
    BE --> DEMO["隔離 Synthetic Demo<br/>非即時監測"]
```

**可信任邊界**：真實模型僅產生測站尺度 +1／+3／+6h PM2.5 預測，不生成官方未來 AQI；Rule-only Agent 執行白名單工具、來源驗證與安全降級。長 lag 缺值不補 0；外部 LLM 未啟用。細節見 [架構文件](docs/architecture.mmd)、[Agent 流程](docs/agent-flowchart.mmd) 與 [期末報告](docs/final/AirGuard_AI_Final_Report.md)。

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

## 7. 文件導覽（含歷史上線準備文件）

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
