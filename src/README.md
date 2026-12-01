# 後端原始碼

目前已實作：
- W1 `src/airguard/moenv.py` 與 `src/airguard/__main__.py`：支援環境部 `AQX_P_07`、`AQX_P_432`、`AQX_P_488`、`AQX_P_13` 資料轉換、分頁擷取、原始快照保存與 SHA256／`source_id` 驗證重算、每站×每月品質報告及 `.env` 環境變數載入。
- W2 `src/airguard/baselines.py`：支援 `AQX_P_13` 逐時 PM2.5 `1/3/6h` `Persistence` 與 `Seasonal Naive (24h)` Baseline、目標時間 70/15/15 切分、Validation rolling-origin 與 Frozen Test 評估、共同有效樣本公平比較與 CSV／JSON 報告輸出。

**W3 ML 模型（Ridge／RF／XGBoost）、後端 Web API 與 Agent 尚未實作。** 參見 [W1 操作指引](../docs/w1-data-integration.md) 與 [W2 實測報告](../docs/w2-baseline-results.md)。
