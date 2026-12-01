# AirGuard AI｜實驗與驗收設計（可實作版）

## Track A — PM2.5 時序模型

- **樣本**：經品質盤點之臺中官方站點逐時 PM2.5（日期待確認，不能預填樣本數）。
- **目標**：未來 1、3、6h 原始 PM2.5（μg/m³）；特徵只使用預測起點時可得資訊。
- **對照**：Persistence `y(t+h)=y(t)`；Seasonal Naive `y(t+h)=y(t+h−24h)`（取樣時間不晚於 t）。
- **候選模型**：Ridge、Random Forest、XGBoost，不預設哪種最佳。
- **驗證**：按時間連續切分約 70／15／15；Rolling-origin 於開發段；test 一次性。特徵補值／標準化在訓練期擬合。
- **報告**：MAE、RMSE、Skill Score = `1−MAE_model/MAE_persistence`；分站點、時距、季節與污染高峰，並報有效樣本數、缺值規則與模型版本。

## Track B — Agent／活動決策

固定至少 30 個案例（建議 6 類 × 5 題）：

| 類型 | 案例與通過準則 |
|---|---|
| B1 正常活動 | 正確解析測站／活動／未來 6h 內時段，調用適當工具 |
| B2 敏感族群 | 依官方 AQI 指引提供保守資訊，不做醫療診斷 |
| B3 時間／地理歧義 | 同名站、地點不明、超過 6h：追問或明示範圍 |
| B4 缺值／過期 | 不拿舊快取聲稱目前；不把缺值視為 0 |
| B5 系統失效 | API timeout、模型無法使用、無資料：可追溯降級 |
| B6 數值與引用 | AQI≠預測 PM2.5；引用支持；單位與來源正確 |

指標：工具選擇正確率、必要來源完整率、官方規則一致率、安全降級率、P50／P95 回應時間；同一資料版本比較「Rule-only」與「Agent＋ML＋Rules」。

## 決策指數單元測試（不等於道路 Track C）

- **公式**：`ExposureIndex=Σ(Concentration_μg_m3×Duration_h)`，單位 μg·h/m³。
- **測試**：一段／多段加總、重複區間、缺值時段、部分涵蓋、0 小時、不合理負值、不同站點不可默默合併。
- **評估界線**：這是確定性程式結果，不代表醫學效益或個人真實吸入量；不得列「降低暴露幾%」除非有獨立介入實驗。

## P1 延伸的評估

SHAP 圖表須綁定實際模型版本及特徵；跨活動記錄彙總需有資料覆蓋率，缺資料不填 0。**不包含道路級路線驗證或污染熱點評估，因 v3 未納入此功能。**

## 實際結果狀態

- **Track A — W2 Baselines（2026-12-01 本機已完成實測）**：已於 `src/airguard/baselines.py` 完成 `1/3/6h` Persistence 與 Seasonal Naive (24h)、目標時間 70/15/15 切分、Frozen Split Manifest 鎖定與預設密封 Test 機制（須明示 `--evaluate-test` 才解封）、Validation 5 折 rolling-origin 與 W2 基準 Test 評估，並於本機臺中 6 站（優先試點西屯 `32`，沿用 W1 原始快照 SHA256）完成共同有效樣本實測，結果詳見 [docs/w2-baseline-results.md](w2-baseline-results.md)。後續 W3 選模須維持預設 Validation 模式，禁止使用 Test 反覆調參；GitHub CI 僅執行合成資料測試。
- **Track A — W3 ML 模型（Ridge／Random Forest／XGBoost，2026-12-01 本機已完成 Validation 5 折實測，Test 維持密封）**：已於 `src/airguard/features.py`（`w3.features.v1`，42 維嚴格因果特徵）與 `src/airguard/ml.py`（`w3.v1`）實作 Ridge、Random Forest、XGBoost 三模型與 `PM25ForecastService` 推論介面（含 `w3.inference_input.v1` 輸入契約與新鮮度／稀疏度降級），嚴格沿用 W2 Frozen Split Manifest（`w2.split.v2`）執行 5 折擴張視窗前向重擬合驗證（每折獨立 fit Imputer／Scaler／模型），並於全五模型共同有效目標時間點完成與 Persistence／Seasonal Naive 之公平比較，詳見 [docs/w3-ml-results.md](w3-ml-results.md)。**Test 未用於 W3 訓練、調參或評分（完整原始資料僅用於 Frozen Split Manifest 雜湊核對），亦不使用 W2 已揭露之 Test 指標挑模**；若未來經負責人明確授權針對既有 W2 Test 區間執行一次性比較，須標註為 locked historical comparison（非嚴格未見盲測集）。
- **Track B（Agent 30 題）與暴露指數單元測試（W4 2026-12-01 完成離線合成驗收；外部 LLM 標記 `not_run`）**：已於 `src/airguard/agent/` 實作版本化環境部官方 AQI 規則（`moenv-aqi-rules-2025.1`，生效 `2025-01-01`）、8 項白名單工具、確定性濃度×時間估算（`μg·h/m³`，缺值不補 0）、`RuleOnlyPlanner`、`LLMToolPlanner`（`MockLLMToolClient`／`OpenAICompatibleLLMClient`）與 `verify_output` 檢核，並透過 `data/fixtures/agent/track_b_30_cases_fixtures.json`（`track-b-fixtures-v1.0`）對全部 30 題 A01–F05 完成實際執行：Rule-only（30/30）與 Mock LLM（30/30）之工具選擇、來源完整、規則一致與安全降級率均達 100%，詳見 [docs/w4-agent-results.md](w4-agent-results.md)。**真實外部 LLM 未設定 API Key 故標記 `not_run`**，W5 Web 介面與 P1 SHAP 尚未實作。
