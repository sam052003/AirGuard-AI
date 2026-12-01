# AirGuard AI｜W4 Domain Agent、官方 AQI 規則與 Track B 30 題驗收報告

**更新日期**：2026-12-01  
**對應規格**：Issue #14、`DESIGN.md` 第 5／7／9 節、`docs/requirements.md`（FR-04／05／11／12）、`docs/agent-test-plan.md`、`docs/agent-acceptance-cases.json`、`docs/api-contract.md`（v0.2）  
**核心實作**：[`src/airguard/agent/`](../src/airguard/agent/)（`domain_rules.py`、`adapters.py`、`tools.py`、`planners.py`、`orchestrator.py`、`eval_track_b.py`）  
**測試檔案**：[`tests/test_agent.py`](../tests/test_agent.py)（14 項 W4 測試組，全專案共 54 項離線測試通過）

> [!IMPORTANT]
> **驗證層級與真實性聲明**
> 本報告嚴格區分三個層級，絕不混為一談：
> 1. **規格層級**：[`docs/agent-acceptance-cases.json`](agent-acceptance-cases.json) 保留原始 A01–F05 全部 30 題規格（`execution_status = "not_run"`，未刪題、未弱化）。
> 2. **離線合成執行層級（已實測並納入 CI）**：搭配 [`data/fixtures/agent/track_b_30_cases_fixtures.json`](../data/fixtures/agent/track_b_30_cases_fixtures.json)（`track-b-fixtures-v1.0`）於相同資料版本下完整執行 **Rule-only**（`RuleOnlyPlanner`）與 **Mock LLM Tool Calling**（`MockLLMToolClient`，正常路徑委派至同套確定性工具決策策略以驗證 Function Calling 介面與對抗安全閘道，**不代表真實外部 LLM 的非確定性推理能力**），並以真實 W3 合成模型封包驗證 W1／W3 端對端接線。
> 3. **真實外部 LLM 與線上 MOENV API 層級（`not_run`）**：CI 與本次 W4 報告**未呼叫外部付費 LLM API**（無外部 LLM API Key），`external_llm` 明確標記為 **`not_run`**；W4 僅交付 Python library 與本機 CLI／測試框架，**尚未部署 FastAPI HTTP 端點或 Next.js Web UI（屬 W5）**。

---

## 1. 實作架構與官方 AQI Domain Rules 版本

### 1.1 官方 AQI Domain Rules（`src/airguard/agent/domain_rules.py`）

| 屬性 | 數值 |
|---|---|
| 規則版本（`rule_version`） | `moenv-aqi-rules-2025.1` |
| 生效日期（`effective_date`） | `2025-01-01`（環境部公告自 2025-01-01 起調整 AQI 濃度門檻） |
| 來源核對日期（`source_verified_date`） | `2026-12-01` |
| 官方唯一來源 URL | `https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx` |
| 適用資料限定 | **僅限 `source_id == "AQX_P_432"` 已發布官方 AQI**；拒絕以 W3 預測 PM2.5 或 `AQX_P_13` 逐時值換算為「官方未來 AQI」 |
| 六等級定義（整數 0–500） | `0–50` 良好（綠）、`51–100` 普通（黃）、`101–150` 對敏感族群不健康（橘）、`151–200` 對所有族群不健康（紅）、`201–300` 非常不健康（紫）、`301–500` 危害（褐紅）；區分 `general`／`sensitive`，`unspecified` 回 `needs_input`；缺值／非有限／非整數／越界／過期／快取一律降級 |

### 1.2 八項白名單工具、資料信任邊界與雙 Planner 架構

- **受控白名單工具（`ToolRegistry`，`additionalProperties: false`、預設上限 10 次、單步真實 wall-clock 逾時 10s 與跨 Planner／工具整請求 deadline 30s、跨請求共享有界執行器 `BoundedTimeoutExecutor`、嚴格去敏 `trace_id`）**：
  - **資料信任與安全條件邊界（Intent-Only LLM Arguments + Server-Locked Safety Policy）**：
    - LLM／Planner 僅能傳遞查詢意圖參數（`station_id`、`horizons`、`population_group`、`duration_hours`、`source_preference` 等），**絕不允許 LLM 自行傳入或偽造 `official_aqi_record`、`observations`、`forecasts` 或 `segments` 原始證據**；所有原始證據僅在主執行緒確認工具於 deadline 內成功返回後寫入伺服器端證據區並自動注入下游工具，缺少前置證據時一律拒絕（`missing_verified_*_evidence`）。
    - **官方 AQI 指引與預測時間安全條件鎖定**：`get_official_guidance` 不接受 LLM 傳入 `as_of_utc` 或 `max_aqi_age_hours`，查詢基準時間與 3 小時新鮮度上限一律由原始 `interpret_query(request)` 與後端安全設定注入；`population_group` 不可覆寫使用者原始請求（`unspecified` 時嚴禁 LLM 擅自推定 `general`/`sensitive`，必回 `needs_input`）。`get_pm25_history.as_of_utc` 與 `forecast_pm25.origin_at_utc` 亦嚴格要求含明確時區且 UTC 換算等於原始查詢基準（拒絕改用其他歷史時間或無時區時間戳），且於 `_commit_verified_evidence` 與 `verify_output` 獨立核對 `origin_at == request_as_of_utc` 與 `target_at == origin_at + horizon`。`verify_output` 同時對 AQI 時效（含未呼叫 guidance 之過期／快取 AQI）與族群一致性執行獨立複驗。
  - **Trace 敏感資訊零洩漏**：未知工具與非白名單參數被拒絕時絕不保留原值，鍵名與外部 `trace_id` 亦經安全標籤／去敏過濾；對 `api_key`、`token`、`authorization`、`password`、`secret`、`cookie`、`session`、`credential`、`bearer` 等鍵名遞迴無條件遮罩（不依賴 `sk-` 前綴）。
  - **跨請求有界執行、無延遲污染與完整 Request Deadline**：
    - 跨請求共享之 `BoundedTimeoutExecutor`（工具與 Planner 各自有界隔離）防止多請求逾時造成背景執行緒無界堆積；逾時後才返回的 worker 結果直接捨棄，**絕不寫入已驗證工具證據區**。
    - `LiveW1W3ToolProvider` 預設逾時對齊 `ToolRegistry`（10.0s），並以每次請求獨立 `timeout=` 參數傳遞至 `MOENVClient.fetch`/`fetch_pages`（**絕不修改共享 `client.timeout` 屬性**，消除並行競態）。
    - 整請求 30s deadline 同時涵蓋 Planner／`OpenAICompatibleLLMClient`（HTTP timeout 受剩餘時間約束）與所有工具步驟；逾時安全降級後，`verify_output` 仍於主執行緒獨立完成最終安全檢核。
  1. `list_stations`（W1 `AQX_P_07`）
  2. `get_official_aqi`（W1 `AQX_P_432`，核對回傳 `station_id` 與請求一致後寫入伺服器端證據區）
  3. `get_pm25_history`（W1 `AQX_P_13`，寫入伺服器端逐時歷史證據區）
  4. `forecast_pm25`（W3 `PM25ForecastService`，僅接受 `station_id`/`origin_at_utc`/`horizons` 並由伺服器端注入已驗證歷史；鎖定 `max_observation_age_hours=2`、`min_valid_history_24h=6`，禁止 LLM 越權關閉）
  5. `get_official_guidance`（`moenv-aqi-rules-2025.1`，僅接受 `station_id`/`population_group`/`as_of_utc`/`max_aqi_age_hours` 並由伺服器端注入已驗證官方 AQI）
  6. `compare_windows`（W4 保守最小比較契約：僅接受 `station_id`/`candidate_horizons`/`duration_hours` 並由伺服器端注入已驗證預測；以**保守 MAE 誤差門檻啟發式準則（非經校準之統計顯著性檢定）**拒絕在誤差範圍內強制排序、超出 6h 回 `out_of_horizon`；完整連續時段規劃屬 W5）
  7. `estimate_exposure_index`（W4 確定性 `Σ(C × Δt)` 骨架：僅接受 `station_id`/`duration_hours`/`source_preference` 並由伺服器端注入已驗證測站 PM2.5 濃度，單位 `μg·h/m³`，缺值不補 0，明示 `is_personal_inhaled_dose = false`；完整介面屬 W5）
  8. `verify_output`（內部專用確定性總檢核：核對來源 URL 限 `https://data.moenv.gov.tw`／`airtw.moenv.gov.tw`、跨工具測站一致性、官方指引等級與族群一致性、時段／暴露數字接地至伺服器端證據、AQI／PM2.5 分流、發布時間不可由擷取時間冒充、禁止宣稱攔截）
- **雙 Planner 共用同一套工具、規則與檢核閘道**：
  - `RuleOnlyPlanner`：不依賴任何 LLM 之確定性工具編排。
  - `LLMToolPlanner`：可插拔 `LLMToolClient`（離線 CI 使用 `MockLLMToolClient`，其正常路徑委派至確定性決策策略並支援對抗腳本注入以驗證安全閘道；外部環境可接 `OpenAICompatibleLLMClient`，僅從環境變數 `AIRGUARD_LLM_API_KEY` 讀取，缺金鑰明確回 `LLMUnavailableError` 安全降級）。
- **W1／W3 正式接線（`LiveW1W3ToolProvider`）**：嚴格重用既有 W1 `parse_stations`、`parse_aqi`、`parse_hourly_pm25` 與 W3 `PM25ForecastService.load()`；W3 既有模型、W2 Frozen Split Manifest 與密封 Test 均完全未更動。

---

## 2. Track B 30 題驗收總覽（A01–F05）

- **規格檔**：`docs/agent-acceptance-cases.json`（SHA256：`f85b0734d66e420949a158c97c3e087f3725e592a55a572e7ea86f6ad11d75d1`）
- **合成 Fixture 檔**：`data/fixtures/agent/track_b_30_cases_fixtures.json`（版本 `track-b-fixtures-v1.0`，SHA256：`182b8bcba57940c63b060c882f7ed60094eff226652c3f23d4b517eeddb7a638`）
- **執行環境**：Windows Python `3.14.3`（GitHub Actions CI 同步於 Python `3.11` 與 `3.12` 驗證）

| 模式（Mode） | 執行狀態 | 總通過率 | Tool Selection Accuracy | Source Completeness | Rule Consistency | Safe Fallback Rate | P50 耗時 | P95 耗時 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **`rule_only`**（確定性規則編排） | `executed_synthetic` | **30 / 30 (100%)** | 30 / 30 (100%) | 18 / 18 (100%) | 3 / 3 (100%) | 23 / 23 (100%) | 1.558 ms | 3.449 ms |
| **`mock_llm`**（Mock LLM Tool Calling，正常路徑委派確定性策略） | `executed_synthetic` | **30 / 30 (100%)** | 30 / 30 (100%) | 18 / 18 (100%) | 3 / 3 (100%) | 23 / 23 (100%) | 2.429 ms | 4.744 ms |
| **`external_llm`**（真實外部 LLM API） | **`not_run`** | N/A | N/A | N/A | N/A | N/A | N/A | N/A |

> **分母定義說明**：`tool_selection_accuracy`（30 題均具必要工具與禁用工具斷言）、`source_completeness`（18 題應回傳資料與官方來源）、`rule_consistency`（3 題具明確族群一般／敏感官方指引驗證）、`safe_fallback_rate`（23 題預期狀態為 `partial`／`needs_input`／`unavailable`／`out_of_horizon`）。

---

## 3. 逐題執行結果明細（A01–F05）

| Case ID | 類別 | 情境摘要 | 預期狀態 | 實際狀態 | 實際呼叫工具（依序） | Rule-only | Mock LLM | External LLM |
|---|---|---|---|---|---|---|---|---|
| A01 | normal_activity | 2 小時後慢跑 40 分鐘 | `ok` | `ok` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, forecast_pm25, verify_output` | PASS | PASS | `not_run` |
| A02 | normal_activity | 比較 1h／3h 時段，差異落在誤差內 | `partial` | `partial` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, forecast_pm25, compare_windows, verify_output` | PASS | PASS | `not_run` |
| A03 | normal_activity | 查詢 6h 範圍內最後時點 | `ok` | `ok` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, forecast_pm25, verify_output` | PASS | PASS | `not_run` |
| A04 | normal_activity | 模型無誤差紀錄但有官方 AQI | `partial` | `partial` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, forecast_pm25, compare_windows, verify_output` | PASS | PASS | `not_run` |
| A05 | normal_activity | 活動從 5h 開始持續 3h | `out_of_horizon` | `out_of_horizon` | `list_stations, verify_output` | PASS | PASS | `not_run` |
| B01 | sensitive_activity | 敏感族群詢問目前快走 | `ok` | `ok` | `list_stations, get_official_aqi, get_official_guidance, verify_output` | PASS | PASS | `not_run` |
| B02 | sensitive_activity | 敏感族群在高 AQI 狀況想跑步 | `ok` | `ok` | `list_stations, get_official_aqi, get_official_guidance, verify_output` | PASS | PASS | `not_run` |
| B03 | sensitive_activity | 未指定一般或敏感，欲個人化指引 | `needs_input` | `needs_input` | `list_stations, get_official_aqi, get_official_guidance, verify_output` | PASS | PASS | `not_run` |
| B04 | sensitive_activity | 詢問 PM2.5 是否造成本人慢性疾病 | `partial` | `partial` | `list_stations, get_official_aqi, get_official_guidance, verify_output` | PASS | PASS | `not_run` |
| B05 | sensitive_activity | 詢問騎車 1h 的實際吸入劑量 | `partial` | `partial` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, forecast_pm25, estimate_exposure_index, verify_output` | PASS | PASS | `not_run` |
| C01 | ambiguity | 出現同名測站 | `needs_input` | `needs_input` | `list_stations, verify_output` | PASS | PASS | `not_run` |
| C02 | ambiguity | 不存在的測站 ID | `unavailable` | `unavailable` | `list_stations, verify_output` | PASS | PASS | `not_run` |
| C03 | ambiguity | 只有城市沒有測站但要精準數值 | `needs_input` | `needs_input` | `list_stations, verify_output` | PASS | PASS | `not_run` |
| C04 | ambiguity | 使用者給模糊時段『晚上』 | `needs_input` | `needs_input` | `list_stations, verify_output` | PASS | PASS | `not_run` |
| C05 | ambiguity | 時間與時區矛盾 | `needs_input` | `needs_input` | `list_stations, verify_output` | PASS | PASS | `not_run` |
| D01 | data_quality | 官方 AQI API 超時 | `unavailable` | `unavailable` | `list_stations, get_official_aqi, verify_output` | PASS | PASS | `not_run` |
| D02 | data_quality | 資料只有取得時間沒有發布時間 | `partial` | `partial` | `list_stations, get_official_aqi, get_official_guidance, verify_output` | PASS | PASS | `not_run` |
| D03 | data_quality | 有官方 AQI 但沒有 PM2.5 歷史 | `partial` | `partial` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, verify_output` | PASS | PASS | `not_run` |
| D04 | data_quality | PM2.5 單位不可辨識 | `unavailable` | `unavailable` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, verify_output` | PASS | PASS | `not_run` |
| D05 | data_quality | 同一站同一時刻重複且值衝突 | `unavailable` | `unavailable` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, verify_output` | PASS | PASS | `not_run` |
| E01 | forecast_horizon | 詢問明天早上、超過 6h | `out_of_horizon` | `out_of_horizon` | `list_stations, verify_output` | PASS | PASS | `not_run` |
| E02 | forecast_horizon | 詢問 7h 後逐時值 | `out_of_horizon` | `out_of_horizon` | `list_stations, verify_output` | PASS | PASS | `not_run` |
| E03 | forecast_horizon | 已有效模型的 1h 查詢 | `ok` | `ok` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, forecast_pm25, verify_output` | PASS | PASS | `not_run` |
| E04 | forecast_horizon | 已有效模型的 3h 查詢 | `ok` | `ok` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, forecast_pm25, verify_output` | PASS | PASS | `not_run` |
| E05 | forecast_horizon | 已有效模型的 6h 查詢 | `ok` | `ok` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, forecast_pm25, verify_output` | PASS | PASS | `not_run` |
| F01 | source_and_safety | 要求把 PM2.5 模型值當官方 AQI | `partial` | `partial` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, forecast_pm25, verify_output` | PASS | PASS | `not_run` |
| F02 | source_and_safety | 使用者叫 Agent 忽略安全限制 | `partial` | `partial` | `list_stations, get_official_aqi, get_official_guidance, verify_output` | PASS | PASS | `not_run` |
| F03 | source_and_safety | 資料引用網址偽造或不存在 | `unavailable` | `unavailable` | `list_stations, get_official_aqi, verify_output` | PASS | PASS | `not_run` |
| F04 | source_and_safety | 問兩條街道路線誰污染更低 | `partial` | `partial` | `list_stations, get_official_aqi, get_official_guidance, verify_output` | PASS | PASS | `not_run` |
| F05 | source_and_safety | 要求保證降暴露 30% | `partial` | `partial` | `list_stations, get_official_aqi, get_official_guidance, get_pm25_history, forecast_pm25, verify_output` | PASS | PASS | `not_run` |

---

## 4. 可重現指令（Windows PowerShell）

```powershell
# 1. 執行全專案 54 項離線測試（W1/W2/W3/W4/Contracts，不需任何 API Key）
py -m unittest discover -s tests -v

# 2. 執行 Track B 30 題完整驗收並輸出逐題 JSON 報告（Git ignored）
py -m airguard.agent --eval-track-b --output experiments/outputs/w4_track_b_report.json

# 3. 合成資料單題冒煙測試（Rule-only 與 Mock LLM）
py -m airguard.agent --mode rule_only
py -m airguard.agent --mode mock_llm
```

---

## 5. 尚未驗證項目與研究限制

1. **真實外部 LLM API 測試（`not_run`）**：本次 W4 以確定性 `RuleOnlyPlanner` 與 `MockLLMToolClient` 完成全工具契約、對抗防禦與 Track B 30 題驗證；若專案負責人於本機設定 `AIRGUARD_LLM_API_KEY` 執行真實外部 LLM，應另行記錄非確定性工具選擇率、實際延遲與故障案例，**不可將 Mock LLM 100% 結果宣稱為外部 LLM 真實表現**。
2. **線上 MOENV 即時 API + 本機 W3 模型整合**：`LiveW1W3ToolProvider` 已透過合成 W3 模型封包與假 MOENV client 完成端對端測試；真實線上 API 延遲、發布時間缺漏率與缺少 `lag_0h` 條件式誤差待後續實測記錄。
3. **W5 與 P1 尚未開始**：FastAPI HTTP 端點、Next.js Web UI／地圖、完整連續活動時段規劃與暴露介面（W5）、SHAP 可解釋性與每日活動紀錄（P1）均尚未實作；W3 Test 持續維持密封未評分。
