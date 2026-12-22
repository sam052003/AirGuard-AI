# AirGuard AI｜智慧空氣品質預測與生活決策代理人 — 期末專題最終報告

**課程**：物聯網數據分析與應用（AIoT-DA）  
**組別與成員**：第二組｜組長：林宏陽（7115056179）｜組員：蔡明憲（7115056013）、許鈵昆（8114056002）（保留原始課程提案成員資訊，不虛構未經確認之個人分工）  
**報告版本**：v3 證據化最終主檔（Markdown）｜**更新日期**：2026-12-22  
**正式線上系統（Live Demo）**：https://air-guard-ai-mu.vercel.app/  
**程式碼倉庫**：https://github.com/sam052003/AirGuard-AI  

> **誠實與繳交格式聲明**：
> 1. 本報告所有量化指標與實機截圖皆嚴格取自倉庫內已核實之 W1–W6 實驗報告、自動化 CI 紀錄與 2026-12-22 正式網址唯讀實測，**未捏造、未修圖、未解封 W3 Test、亦未將離線合成示範冒充真實線上 ML 預測**。
> 2. 尚未取得授課教師對期末繳交格式（如 PDF／DOCX／PPTX 或特定頁數）之正式書面規範，故先交付完整版本化 Markdown 主檔；待確認課程規範後可依本檔直接轉製。
> 3. **Issue #40 維持 HOLD**：目前 Production 已上線即時環境部官方監測（Live-first）與手動 Synthetic Demo；真實 W3 18 檔模型尚未於雲端啟用，相關實體 Gate 均誠實標記為 `blocked`／`not_run`／`not_configured`／`disabled`。

---

## 1. 摘要、研究動機與問題範圍

### 1.1 研究背景與動機（外部文獻統計，非本系統成果）
空氣污染對戶外運動與敏感族群健康具顯著影響：世界衛生組織（WHO）估計全球 2019 年室外空氣污染造成約 **420 萬人過早死亡**（[WHO Fact Sheet](https://www.who.int/news-room/fact-sheets/detail/ambient-(outdoor)-air-quality-and-health)）；環境部統計臺灣 PM2.5 年平均濃度已由 2019 年 `16.2 μg/m³` 改善至 2025 年 `12.8 μg/m³`（[環境部新聞](https://enews.moenv.gov.tw/moenv-news/zh-tw/News/1844)），但在季節交替與大氣擴散不佳時仍常出現短時濃度上升。一般民眾雖可查詢單一時間點之官方 AQI，卻不易將「目前官方分級」、「未來 1／3／6 小時 PM2.5 變化」、「族群差異」與「資料缺漏／過期風險」整合為具證據支持的活動決策。

### 1.2 研究問題與 v3 範圍收斂
本專題以**臺中市 6 座環境部官方監測站**為研究對象，回應核心問題：「*使用者計畫在未來 6 小時內進行戶外活動時，如何以公開官方測站資料、短期機器學習模型、官方健康規則與可追溯 AI Agent 提供保守且誠實的時段參考？*」

經 v3 可行性審查（[`docs/feasibility-audit.md`](../feasibility-audit.md)、[`docs/decisions/2026-11-24-scope-decision.md`](../decisions/2026-11-24-scope-decision.md)）與規格收斂（[`docs/requirements.md`](../requirements.md)），本系統嚴格遵守三大工程界線：
1. **測站尺度（Station-scale）**：所有觀測、預測與暴露估算僅代表官方測站尺度，**明確排除**道路級污染熱點、低污染改道導航、個人真實吸入劑量與醫療診斷。
2. **三類數值嚴格分離**：**官方已發布 AQI（`AQX_P_432`）≠ 模型預測逐時 PM2.5（`μg/m³`）≠ 測站尺度濃度×時間估算指數（`μg·h/m³`）**；嚴禁以 PM2.5 預測值換算並宣稱為「官方未來 AQI」。
3. **安全降級（Fail-closed）**：缺值一律保留 `null` 不補 0；過期快取不冒充即時；無經驗證未來預測時，絕不以當下／歷史觀測或合成資料替代。

---

## 2. 官方資料來源與品質盤點（W1 實證）

本系統串接環境部資料開放平臺 API v2 四組官方資料集與現行官方活動分級標準（詳見 [`docs/data-sources.md`](../data-sources.md) 與 [`docs/w1-data-integration.md`](../w1-data-integration.md)）：

| 資料集／來源 | 官方更新頻率與角色 | 實測關鍵欄位與處理契約 |
|---|---|---|
| [`AQX_P_07`](https://data.moenv.gov.tw/dataset/detail/AQX_P_07) | 測站地理與屬性 | 臺中市共 6 站（5 一般站＋1 交通站），TWD97 經緯度轉 WGS84 僅標示測站位置；缺座標回 `null` 不捏造圖釘 |
| [`AQX_P_432`](https://data.moenv.gov.tw/dataset/detail/AQX_P_432) | 每小時即時 AQI | 嚴格分欄 `official_aqi`、當小時 `observed_pm25_ug_m3`（`pm2.5`）與移動平均 `pm25_moving_avg_ug_m3`（`pm2.5_avg`），強制核對 3 小時新鮮度 |
| [`AQX_P_488`](https://data.moenv.gov.tw/dataset/detail/AQX_P_488) | 歷史 AQI 對照 | `datacreationdate` 轉 `observed_at_utc`；因無歷史發布延遲紀錄，`published_at_utc=null` |
| [`AQX_P_13`](https://data.moenv.gov.tw/dataset/detail/AQX_P_13) | **每日批次更新**逐時寬表 | `monitorvalue00..23` 轉長表（`PM2.5`，`μg/m³`）；處理尾端空白與月底完全重複列（`dedup_identical`）；所有歷史回測標記 `backtest_mode="reconstructed_from_observed_at"` |
| [環境部官方 AQI 指引](https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx) | 規則引擎唯一正式依據 | 規則版本 `moenv-aqi-rules-2025.1`（生效 `2025-01-01`），六級距（0–500）區分一般民眾／敏感族群，未指定族群回 `needs_input` |

### 臺中六站 `AQX_P_13` 原始快照盤點（W1／W2 驗證）
原始分頁回應均保存於本機 Git-ignored `data/raw/` 並透過 `manifest.json` 逐頁計算 SHA256（詳見 [`docs/w2-baseline-results.md`](../w2-baseline-results.md) §2）：

| 站碼 | 測站名稱（類型） | 建模快照涵蓋期間（`Asia/Taipei`） | 總小時軸 | 完整月份（日曆 ≥80%） | 批次 SHA256（前 16 碼） |
|---|---|---|---:|---:|---|
| `28` | 豐原（一般站） | `2024-03-18 00:00`～`2026-11-30 23:00` | 23,712 | 32 / 33 | `641b58e7ea18f240` |
| `29` | 沙鹿（一般站） | `2024-03-18 00:00`～`2026-11-30 23:00` | 23,712 | 32 / 33 | `2534f51925dbe313` |
| `30` | 大里（一般站） | `2024-03-18 00:00`～`2026-11-30 23:00` | 23,712 | 32 / 33 | `17476cd07e513ba4` |
| `31` | 忠明（一般站） | `2024-03-18 00:00`～`2026-11-30 23:00` | 23,712 | 32 / 33 | `a5c210821c24d804` |
| `32` | **西屯（優先試點，一般站）** | `2024-03-11 00:00`～`2026-11-23 23:00` | 23,712 | 31 / 33（28 完整首尾） | `68e8247f2f3745be` |
| `88` | 臺灣大道（交通站） | `2026-01-02 00:00`～`2026-11-30 23:00` | 7,992 | 11 / 11 | `7f0456f726c8e49c` |

> **關鍵工程發現（W5／W6b 實證）**：環境部 `AQX_P_13` 屬**每日批次更新**（例如 2026-12-09 16:25 TST 實測滯後 `17.42h`；2026-12-22 12:01 TST 最新為前日 `23:00 TST`），因此**無法單獨滿足** W3 模型線上推論之 `<=2 小時` 新鮮度門檻，必須於未來搭配每小時持久化收集 `AQX_P_432` 當小時 PM2.5 與 `AQX_P_13` 因果融合（[`src/airguard/live_history.py`](../../src/airguard/live_history.py)）。

---

## 3. 系統架構（Production 現況 vs 離線／待授權邊界）

本系統依據 [`DESIGN.md`](../../DESIGN.md) 八模組設計（原始圖檔：[`docs/architecture.mmd`](../architecture.mmd)、[`docs/agent-flowchart.mmd`](../agent-flowchart.mmd)）實作為 **雙 Vercel 專案隔離架構**，前端預設 Live-first，後端嚴格重用 W1–W4 確定性模組。下圖以實線標示**目前 Production 已上線元件**，以虛線標示**離線已驗證但於 Issue #40 HOLD 尚未部署至雲端之元件**：

```mermaid
flowchart TB
    subgraph PROD["Production 已部署（Vercel 雙專案 READY，2026-12-22）"]
        U["使用者瀏覽器\n桌面 / 手機"] -->|"HTTPS 同源 /api/v1/*"| FE["Vercel 前端：air-guard-ai\nNext.js 15 App Router + TypeScript\n預設 Live-first ＋ 手動 Synthetic Demo"]
        FE -->|"Server-side Rewrite\n(無 NEXT_PUBLIC 金鑰)"| BE["Vercel 後端：air-guard-ai-pm7m\nFastAPI Python 3.12 Lite\n7 個 /api/v1/* 端點"]
        BE -->|"Live Mode（MOENV_API_KEY Secret）"| MOENV["環境部 API v2\nAQX_P_07 / 432 / 13"]
        BE --> RULES["官方 AQI Domain Rules\nmoenv-aqi-rules-2025.1"]
        BE --> AGENT["W4 受控 Domain Agent\nRule-only Planner ＋ 8 白名單工具 ＋ verify_output"]
        BE -->|"手動 Synthetic Demo"| SYNTH["確定性合成 6 站與 8 情境\n2026-12-01 14:00 TST"]
    end

    subgraph HOLD["離線／CI 已驗證，尚未雲端啟用（Issue #40 HOLD）"]
        W3["本機 W3 18 檔模型封包\nw3-v1-f25afb32-ffca6a0b\n(Git-ignored，待 Linux ABI 與私有交付)"]
        PG["雲端 PostgreSQL（三角色最小權限）\n＋ 每小時 AQX_P_432 Collector\n(CI PG16 5/5 通過，未建雲端實體)"]
        LLM["外部真實 LLM API\n(external_llm_verified=not_run)"]
    end

    BE -.->|"目前 Live /forecast 回 HTTP 503"| W3
    BE -.->|"目前 hourly_store_configured=false"| PG
    AGENT -.->|"可插拔介面，目前 Rule-only"| LLM
```

### 受控 Domain Agent 執行流程（對應 [`docs/agent-flowchart.mmd`](../agent-flowchart.mmd)）

```mermaid
flowchart TD
    S["接收自然語言或結構化活動查詢"] --> A{"測站／族群／6h 時距完整？"}
    A -- "否（缺條件或 >6h）" --> Q["回傳 needs_input 或 out_of_horizon"]
    A -- "是" --> B["受控 Planner 選擇白名單工具\n(Intent-only 參數，禁傳偽造證據)"]
    B --> C["伺服器端呼叫 W1 AQX_P_07/432/13\n鎖定 as_of_utc / origin_at_utc / 3h 鮮度"]
    C --> D{"來源、單位、鮮度與模型有效？"}
    D -- "否（如缺模型或資料過期）" --> Z["安全降級：僅呈現可驗證官方現況\n不補 0、不捏造預測"]
    D -- "是" --> E["W3 1/3/6h 推論 → 保守比較 → 濃度×時間估算"]
    E --> F["確定性 verify_output 複驗\nURL 白名單 / 數值接地 / 時區 / 禁醫療與導航"]
    Z --> F
    F --> O["輸出結構化報告、官方來源與去敏 Tool Trace"]
```

---

## 4. 研究與工程方法

### 4.1 時序防洩漏與凍結切分治理（W2／W3 共用）
- **版本化 Frozen Split Manifest（`w2.split.v2`）**：依目標時間先後切分 `70% Train / 15% Validation / 15% Test`（不隨機洗牌），由 [`experiments/w2_frozen_split_manifest_site32.json`](../../experiments/w2_frozen_split_manifest_site32.json)（SHA256 `1511e1bf...`）與 [`experiments/w2_frozen_split_manifest_taichung6.json`](../../experiments/w2_frozen_split_manifest_taichung6.json)（SHA256 `ffca6a0b...`）鎖定所有來源檔案雜湊、測站正規化序列 SHA256、QC 參數與 UTC 邊界。
- **Test 密封機制**：W3 ML 管線僅於核對 Manifest SHA256 時讀取完整原始序列雜湊，隨後隨即物理截斷至 `val_end_utc`；**Test 未用於任何 W3 訓練、超參數選擇或評分**（`test_split_unsealed=false`）。

### 4.2 Baseline 與機器學習方法
- **W2 Baselines（[`src/airguard/baselines.py`](../../src/airguard/baselines.py)）**：`Persistence`（`ŷ(t+h) = y(t)`）與 `Seasonal Naive 24h`（`ŷ(t+h) = y(t+h-24h)`），強制依明確 UTC timestamp 查表並以 `assert_no_future_leakage(source_at, origin_at)` 防洩漏。
- **W3 42 維嚴格因果特徵（[`src/airguard/features.py`](../../src/airguard/features.py)，`w3.features.v1`）**：
  - 8 維滯後值（`lag_0/1/3/6/12/24/48/168h`，缺值保留 `NaN` 不補 0）＋ 8 維缺值旗標。
  - 20 維因果滑動統計（過去 3／6／12／24h 之 `mean/std/min/max/valid_count`）。
  - 6 維週期性時間特徵（`Asia/Taipei` 小時、星期、月份之 `sin/cos`）。
- **W3 模型與 5 折擴張重擬合（[`src/airguard/ml.py`](../../src/airguard/ml.py)）**：比較 `Ridge`、`Random Forest`、`XGBoost`（固定種子 `42`），所有 `SimpleImputer(median)` 與 `StandardScaler` 均封裝於 `Pipeline` 內逐折僅於訓練窗擬合；最終 18 組（6 站 × 3 時距）最佳模型以 `Train + Validation` 重擬合（`test_excluded=true`），線上推論強制核對 `AIRGUARD_MODEL_MANIFEST_SHA256`、`max_observation_age_hours=2` 與 `min_valid_history_24h=6`。

### 4.3 受控 Domain Agent 與活動決策安全契約（W4／W5）
- **8 項白名單工具**（`list_stations`、`get_official_aqi`、`get_pm25_history`、`forecast_pm25`、`get_official_guidance`、`compare_windows`、`estimate_exposure_index`、`verify_output`），所有原始觀測與預測證據皆由伺服器端跨工具綁定注入，LLM 僅提供意圖參數。
- **FR-06 保守時段比較**：僅比較支援之 1／3／6h 離散時點；若候選濃度差落於保守 MAE 門檻內，明確標示 `ranking_reliable=false` 不強制選出最佳時段。
- **FR-08 測站尺度暴露估算**：`ExposureIndex = Σ (C_i × Δt_i)`（單位 `μg·h/m³`），不內插未採樣之 2／4／5h、缺值不補 0、明示 `is_personal_inhaled_dose=false`。

---

## 5. 實驗與驗收結果（全部引自倉庫已驗證紀錄）

### 5.1 Track A — W2 Baseline 與 W3 ML 五折 Validation 結果（Test 維持密封）

以下數據全部摘錄自 [`docs/w2-baseline-results.md`](../w2-baseline-results.md) 與 [`docs/w3-ml-results.md`](../w3-ml-results.md)（全五模型共同有效樣本 `all_models_matched_comparison`，單位 `μg/m³`）：

#### （1）優先試點站：臺中西屯站（`station_id=32`，Validation `n_matched = 3,367 / 3,465`）

| 時距 | Persistence MAE / RMSE | Seasonal 24h MAE / RMSE | Ridge MAE (`Skill`) | Random Forest MAE (`Skill`) | XGBoost MAE (`Skill`) | Validation 最佳模型 |
|---|---:|---:|---:|---:|---:|---|
| **1h** | 3.0065 / 5.5073 | 6.6579 / 9.6269 | 2.8728 (`+4.45%`) | 2.8662 (`+4.67%`) | **2.8391 (`+5.57%`)** | `xgboost` |
| **3h** | 4.2046 / 7.4514 | 6.7128 / 10.1096 | 3.8691 (`+7.98%`) | 3.8657 (`+8.06%`) | **3.8456 (`+8.54%`)** | `xgboost` |
| **6h** | 5.2305 / 8.7268 | 6.7113 / 10.1091 | 4.6694 (`+10.73%`) | **4.6629 (`+10.85%`)** | 4.6863 (`+10.40%`) | `random_forest` |

#### （2）臺中 6 站 × 1／3／6h（18 組）跨站 Validation 最佳模型總覽（[`docs/w3-ml-results.md`](../w3-ml-results.md) §5）

| 測站 | 1h Persistence → 最佳 ML（`Skill`） | 3h Persistence → 最佳 ML（`Skill`） | 6h Persistence → 最佳 ML（`Skill`） |
|---|---|---|---|
| `28` 豐原 | 2.608 → **2.520** RF (`+3.35%`) | 3.630 → **3.352** Ridge (`+7.67%`) | 4.532 → **4.020** Ridge (`+11.31%`) |
| `29` 沙鹿 | 2.985 → **2.834** XGB (`+5.08%`) | 4.122 → **3.790** XGB (`+8.06%`) | 5.129 → **4.501** XGB (`+12.24%`) |
| `30` 大里 | 2.968 → **2.814** XGB (`+5.20%`) | 4.139 → **3.693** XGB (`+10.77%`) | 4.975 → **4.393** RF (`+11.69%`) |
| `31` 忠明 | 2.902 → **2.702** XGB (`+6.89%`) | 3.878 → **3.471** XGB (`+10.49%`) | 4.826 → **4.112** XGB (`+14.79%`) |
| `32` 西屯 | 3.007 → **2.842** XGB (`+5.46%`) | 4.205 → **3.845** XGB (`+8.54%`) | 5.230 → **4.663** RF (`+10.85%`) |
| `88` 臺灣大道 | 2.617 → **2.447** Ridge (`+6.48%`) | 3.499 → **3.173** Ridge (`+9.31%`) | 4.275 → **3.685** Ridge (`+13.79%`) |

- **正向發現**：18/18 組於 Validation 共同樣本全數優於 Persistence（`Skill_MAE` `+3.35%`～`+14.79%`），且隨預測時距拉長改善幅度單調擴大；沒有單一演算法獨霸全站（XGBoost 10 組、Ridge 5 組、RF 3 組）。
- **誠實揭露負向結果與失敗案例**：於西屯站偏高濃度分層（`≥ 35.5 μg/m³` 分析門檻，`n = 48`），6h 三種 ML 模型均呈**負 Skill（`-9.59%`～`-14.22%`）**；在 `2026-04-21 11:00 TST` 單小時驟升至 `212.0 μg/m³` 事件中，純單站模型產生 `182.98`～`190.60 μg/m³` 絕對誤差，顯示缺乏風場與上游測站空間特徵時難以預警突發尖峰。
- **Test 狀態**：W3 Test 維持 **`sealed_not_evaluated`**，未參與任何調參或評分。

### 5.2 Track B — W4 Domain Agent 30 題合成驗收（[`docs/w4-agent-results.md`](../w4-agent-results.md)）

| Planner 模式 | 執行狀態 | 總通過率（A01–F05） | Tool Selection | Source Completeness | Rule Consistency | Safe Fallback | P50 / P95 延遲 |
|---|---|---:|---:|---:|---:|---:|---:|
| **`rule_only`** | `executed_synthetic` | **30 / 30 (100%)** | 30/30 | 18/18 | 3/3 | 23/23 | 1.558 ms / 3.449 ms |
| **`mock_llm`**（驗證工具介面與對抗閘道） | `executed_synthetic` | **30 / 30 (100%)** | 30/30 | 18/18 | 3/3 | 23/23 | 2.429 ms / 4.744 ms |
| **`external_llm`**（真實外部 LLM API） | **`not_run`** | N/A | N/A | N/A | N/A | N/A | N/A |

### 5.3 工程自動化測試與雲端驗收證據

| 驗證軌道 | 實測結果 | 來源報告／GitHub Actions 證據 |
|---|---|---|
| **Python CI（3.11 / 3.12）** | **150 項離線測試通過**（另含 5 項 Postgres 整合，合計 **155 項**） | [`tests/README.md`](../../tests/README.md)、[PR #42 Run #50966019108](https://github.com/sam052003/AirGuard-AI/actions/runs/50966019108) |
| **Linux Py3.12 CPU-only 與合成 Parity CI** | `[ml-cpu,postgres]` ＋ 程式碼實測 `302.95 MiB`、`nvidia-* = 0.00 MiB`；無 Mock 公開合成正向＋6 項負向通過（標記 `not_applicable_synthetic_fixture`） | [`docs/w6c2b2b-no-install-roadmap.md`](../w6c2b2b-no-install-roadmap.md)、[Job #157339717779](https://github.com/sam052003/AirGuard-AI/actions/runs/50966019108/job/157339717779) |
| **暫時性 PostgreSQL 16 整合 CI** | **5/5 通過**（冪等遷移、並行 `pg_advisory_xact_lock`、SQLite 100% 契約一致、三角色最小權限與六站 Readiness） | [`docs/sql/w6c2b_postgres_least_privilege.sql`](../sql/w6c2b_postgres_least_privilege.sql)、[Job #157339717356](https://github.com/sam052003/AirGuard-AI/actions/runs/50966019108/job/157339717356) |
| **Web CI（Next.js + FastAPI E2E）** | ESLint 0 錯誤、TypeScript、`next build`、**Vitest 30/30**、**Playwright E2E 6/6** | [`docs/w5-web-results.md`](../w5-web-results.md)、[PR #42 Run #50966019146](https://github.com/sam052003/AirGuard-AI/actions/runs/50966019146) |
| **W6a Production Synthetic Demo（歷史 2026-12-09）** | **12/12 Passed**（後置 `synthetic_only` 回歸 **10/10 Passed**） | [`docs/w6a-production-acceptance.md`](../w6a-production-acceptance.md)、[Run #48252207893](https://github.com/sam052003/AirGuard-AI/actions/runs/48252207893)、[Run #48261195869](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869) |
| **W6b2 Production Live MOENV（歷史 2026-12-09）** | **6/6 Passed**（`AQX_P_07`/`432`/`13` 三源核實＋兩項無模型 503 保護；`live_moenv_verified=passed`） | [`docs/w6b-live-moenv-acceptance.md`](../w6b-live-moenv-acceptance.md)、[Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830) |

---

## 6. 正式線上系統實機展示與圖說（2026-12-22 實拍）

所有圖片均以無頭 Chromium 直接造訪正式網址 **https://air-guard-ai-mu.vercel.app/** 擷取，無 Mock、無修圖。同期唯讀公開 API 證據（`2026-12-22 12:01 TST`）：
- `GET /api/v1/health?mode=live`：`HTTP 200`、`is_synthetic=false`、`moenv_ready=true`、`model_bundle_ready=false`、`hourly_store_configured=false`、`planner_mode="rule_only"`（`trace_id=health-5fba52c99b9e`）。
- `GET /api/v1/stations?county=臺中市&mode=live`：`HTTP 200`、`is_synthetic=false`、臺中 6 站 `["28","29","30","31","32","88"]`（`trace_id=stn-44ca1ee48009`）。
- `GET /api/v1/aqi?station_id=32&population_group=general&mode=live`：`HTTP 200`、`is_synthetic=false`、西屯站 AQI `74`（普通）、當小時 PM2.5 `17.0 μg/m³`、移動平均 `20.9 μg/m³`、發布時間 `2026-12-22 11:00 TST`（`trace_id=aqi-d0ae4762fc71`）。
- `GET /api/v1/history?station_id=32&hours=24&mode=live`：`HTTP 200`、`is_synthetic=false`、`AQX_P_13` 有效 `24/24` 筆、最新觀測 `2026-12-21 23:00 TST`（`trace_id=hist-e94b77397624`）。

### 圖 1：桌面正式 Live Mode 首屏、誠實狀態橫幅與臺中六站地圖
> **圖說**：`mode=live`、`is_synthetic=false`｜拍攝時間：`2026-12-22 12:02 TST`（當時快照，非固定即時值）。頁首區分「MOENV 金鑰／來源設定：已設定（個別資料依實際查詢結果判斷）」、「W3 模型封包：未部署」、「雲端逐時持久化：未設定」，並標註臺中六站位置僅供測站定位、非道路污染熱點。

![圖 1：桌面正式 Live Mode 首屏與臺中六站地圖](../screenshots/w6-final-live/01-desktop-live-hero-map.png)

### 圖 2：正式 Live 官方 AQI（`AQX_P_432`）、24h 官方歷史（`AQX_P_13`）與 ML 安全降級
> **圖說**：`mode=live`、`is_synthetic=false`｜拍攝時間：`2026-12-22 12:04 TST`（西屯站當時快照：AQI `74` 普通、當小時 PM2.5 `17.0 μg/m³`、移動平均 `20.9 μg/m³`）。官方 AQI 與活動指引（`moenv-aqi-rules-2025.1`）獨立顯示；右側預測卡誠實顯示「官方監測正常、真實 ML 預測仍未部署（`model_bundle_missing`）」；下方繪製 `AQX_P_13` 24 小時日更歷史趨勢。

![圖 2：正式 Live 官方 AQI、ML 安全降級與 24h 趨勢圖](../screenshots/w6-final-live/02-desktop-live-aqi-trend.png)

### 圖 3：正式 Live 活動暴露 0% 安全降級與 Rule-only Agent 去敏 Tool Trace
> **圖說**：`mode=live`、`is_synthetic=false`｜拍攝時間：`2026-12-22 12:04 TST`。無已驗證未來預測時，暴露估算指數顯示「無法計算」、資料覆蓋率 `0% (0h/1h)`（來源 `missing_future_forecast`，明示非個人吸入劑量）；下方 Live Rule-only Agent 回傳 `狀態：partial`、`verify_output：通過`（`trace_id=ag-431c6066fb74`），並展開 6 步去敏 Tool Trace 清楚揭露 `forecast_pm25` 為 `unavailable (model_bundle_missing)`。

![圖 3：正式 Live 活動估算降級與 Rule-only Agent Tool Trace](../screenshots/w6-final-live/03-desktop-live-activity-agent.png)

### 圖 4：手機正式 Live Mode 響應式版面（`390×844`）
> **圖說**：`mode=live`、`is_synthetic=false`｜拍攝時間：`2026-12-22 12:03 TST`。於 `390×844` 視窗實測零水平溢位（`scrollWidth <= clientWidth + 2`），完整保留模式切換、誠實狀態警語與測站地圖。

<img src="../screenshots/w6-final-live/04-mobile-live-responsive.png" alt="圖 4：手機正式 Live Mode 響應式介面" width="320" />

### 圖 5：手動切換「離線合成示範（Synthetic Demo）」完整預測展示（非即時監測）
> **圖說**：`mode=synthetic_demo`、`is_synthetic=true`｜拍攝時間：`2026-12-22 12:03 TST`（於正式網址手動點擊切換）。畫面頂部顯示琥珀色「**合成示範資料，非即時監測**」（固定基準 `2026-12-01 14:00 TST`），展示 1／3／6h 離散預測卡片與 ±Validation MAE，**僅供系統完整互動流程示範，絕非臺中市當下即時監測或線上真實 W3 預測**。

![圖 5：手動切換離線合成示範畫面](../screenshots/w6-final-live/05-desktop-synthetic-demo-manual.png)

---

## 7. 系統限制、未完成關卡與未來工作

### 7.1 尚待 Owner 核准之雲端 ML Release Gates（Issue #40 維持 HOLD）

| Release Gate | 目前狀態 | 技術原因與解阻條件 |
|---|---|---|
| `real_w3_linux_py312_abi_parity` | **`blocked`** | 本機 Windows Python `3.14.3` 產出之真實 18 檔 `.joblib` 尚未獲授權傳送至受控 Linux Python `3.12` 實測跨版本反序列化與 `abs_tol/rel_tol <= 1e-4` 誤差 |
| `private_model_delivery` | **`not_run`** | 尚未核准私有 Artifact Store（Private GitHub Release Asset 或 Private Vercel Blob）與最小權限唯讀 Token |
| `vercel_real_ml_function_size` | **`not_run`** | 隔離 Linux venv `302.95 MiB` ＋ 18 檔推估 `360.66 MB` 非實際 Vercel 500 MB Function 部署實測，須建立隔離 ML Canary Preview 量測實際 Build Log 體積、冷啟動與 Peak RSS |
| `cloud_postgres` | **`not_configured`** | 尚未建立雲端 PostgreSQL（如 Neon Free）並套用三角色最小權限 SQL 與連線池 `pg_advisory_xact_lock` 驗證 |
| `hourly_collector_schedule` | **`disabled`** | `AQX_P_13` 為每日批次更新；須啟用每小時 `AQX_P_432` 收集（範本存於 [`docs/templates/w6c2b2-hourly-collector.workflow.yml.example`](../templates/w6c2b2-hourly-collector.workflow.yml.example)）累計 6–24h 達標 6/6 站 `ml_history_ready=true` |
| `ml_live_verified` | **`not_run`** | 須待上述完成後手動執行 7-Case `w6c-live-ml-smoke.yml` 與 W6a／W6b 回歸 |
| `external_llm_verified` | **`not_run`** | 現行使用確定性 Rule-only Planner；未來接外部 LLM 須另行評測非確定性工具選擇率與延遲 |
| `w3_test_split` | **`sealed_not_evaluated`** | 維持密封未參與調參或評分，保留供最終受控評比或新日期 prospective holdout |

### 7.2 方法與資料面限制與未來改進方向
1. **高濃度突發尖峰預測不足**：現行 42 維特徵僅含單站歷史 PM2.5 與時間週期，於 6h 偏高濃度時段（`≥35.5 μg/m³`）呈負 Skill；未來可納入經時戳對齊之風速／風向（如 `AQX_P_488` 或氣象署授權資料）與臺中跨站空間滯後特徵。
2. **環境部 API 配額與邊緣限流**：FastAPI 行程內限流在 Serverless 多實例間不共享，公開大流量使用前建議於 Vercel Firewall／WAF 設定邊緣 IP 限流。
3. **P1 擴充功能**：完成真實 ML 上線後，可依 [`docs/requirements.md`](../requirements.md) 接續實作 `FR-09` SHAP 特徵貢獻解釋（標明不等於物理因果）與 `FR-10` 跨日活動紀錄彙總（缺資料標 `unknown` 不補 0）。

---

## 8. 參考來源與倉庫可核實證據索引

- 系統設計與規格：[`DESIGN.md`](../../DESIGN.md)、[`docs/requirements.md`](../requirements.md)、[`docs/api-contract.md`](../api-contract.md)、[`docs/data-sources.md`](../data-sources.md)、[`docs/evaluation-plan.md`](../evaluation-plan.md)
- W1–W6 實測與驗收報告：[`docs/w1-data-integration.md`](../w1-data-integration.md)、[`docs/w2-baseline-results.md`](../w2-baseline-results.md)、[`docs/w3-ml-results.md`](../w3-ml-results.md)、[`docs/w4-agent-results.md`](../w4-agent-results.md)、[`docs/w5-web-results.md`](../w5-web-results.md)、[`docs/w6a-production-acceptance.md`](../w6a-production-acceptance.md)、[`docs/w6b-live-moenv-acceptance.md`](../w6b-live-moenv-acceptance.md)
- W6c Release Gates 與免安裝準備：[`docs/w6c2b2a-release-gates.md`](../w6c2b2a-release-gates.md)、[`docs/w6c2b2b-no-install-roadmap.md`](../w6c2b2b-no-install-roadmap.md)、[`docs/w6c2b2b-live-first-release-prep.md`](../w6c2b2b-live-first-release-prep.md)
- 凍結切分 Manifest：[`experiments/w2_frozen_split_manifest_site32.json`](../../experiments/w2_frozen_split_manifest_site32.json)、[`experiments/w2_frozen_split_manifest_taichung6.json`](../../experiments/w2_frozen_split_manifest_taichung6.json)
- 外部參考來源：[WHO Ambient Air Quality Fact Sheet](https://www.who.int/news-room/fact-sheets/detail/ambient-(outdoor)-air-quality-and-health)、[環境部新聞（2025 PM2.5 年均）](https://enews.moenv.gov.tw/moenv-news/zh-tw/News/1844)、[環境部空氣品質指標官方指引](https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx)、[環境部開放資料 API 說明](https://data.moenv.gov.tw/paradigm)
