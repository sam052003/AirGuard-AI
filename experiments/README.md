# 模型與 Agent 實驗

此處存放版本化實驗設定與執行說明；實際輸出報告（`experiments/outputs/`）與模型二進位檔（`models/`）均由 `.gitignore` 排除，不將大型實驗檔、模型 pickle/joblib 或原始資料提交倉庫。

- **W2 Baseline（2026-12-01 已完成本機實測）**：
  - 版本化凍結切分設定（不含 API Key 或原始觀測資料）：[w2_frozen_split_manifest_site32.json](w2_frozen_split_manifest_site32.json)（試點西屯 `32`）、[w2_frozen_split_manifest_taichung6.json](w2_frozen_split_manifest_taichung6.json)（臺中 6 站）。
  - 日常開發預設密封 Test（`py -m airguard.baselines --input data/raw/aqx_p_13_site32 --station-id 32 --on-duplicate dedup_identical --split-manifest experiments/w2_frozen_split_manifest_site32.json --output-dir experiments/outputs/w2_site32_dev`）；結果摘要與限制記錄於 [docs/w2-baseline-results.md](../docs/w2-baseline-results.md)。
- **W3 ML 模型（Ridge／Random Forest／XGBoost，2026-12-01 已完成本機 Validation 5 折前向實測，Test 密封）**：
  - 嚴格沿用既有 W2 Frozen Split Manifest（`w2.split.v2`），不重新切分資料、不使用 W2 已公開 Test 指標挑模或調參，且 W3 預設**不評分 Test**。
  - 西屯站 `32` 優先試點指令（Windows PowerShell）：
    ```powershell
    py -m airguard.ml --input data/raw/aqx_p_13_site32 --split-manifest experiments/w2_frozen_split_manifest_site32.json --on-duplicate dedup_identical --rolling-folds 5 --seed 42 --n-jobs 4 --output-dir experiments/outputs/w3_site32 --save-models-dir models/w3_site32
    ```
  - 臺中 6 站擴充驗證指令：
    ```powershell
    py -m airguard.ml --input data/raw/aqx_p_13_site28 data/raw/aqx_p_13_site29 data/raw/aqx_p_13_site30 data/raw/aqx_p_13_site31 data/raw/aqx_p_13_site32 data/raw/aqx_p_13_site88 --split-manifest experiments/w2_frozen_split_manifest_taichung6.json --on-duplicate dedup_identical --rolling-folds 5 --seed 42 --n-jobs 8 --output-dir experiments/outputs/w3_taichung6 --save-models-dir models/w3_taichung6
    ```
  - 離線合成資料冒煙測試（GitHub CI 執行，不讀取原始快照或 API Key）：
    ```powershell
    py -m airguard.ml --input data/fixtures/aqx_p_13_ml_synthetic.json --rolling-folds 2 --fast-grid --source-kind synthetic
    ```
  - 完整實測數據、5 折擴張重擬合結果、高污染與尖峰失敗案例及限制詳見 [docs/w3-ml-results.md](../docs/w3-ml-results.md)。
- **W4 Agent Track B 30 題（2026-12-01 已完成 Rule-only 與 Mock LLM 離線合成驗收；外部真實 LLM 標記 `not_run`）**：
  - 執行指令：`py -m airguard.agent --eval-track-b --output experiments/outputs/w4_track_b_report.json`
  - 規格與合成 fixtures：`docs/agent-acceptance-cases.json`＋`data/fixtures/agent/track_b_30_cases_fixtures.json`（`track-b-fixtures-v1.0`）；完整逐題結果與指標見 [docs/w4-agent-results.md](../docs/w4-agent-results.md)。
- **W5 Web UI／FastAPI 與 P1 SHAP**：尚未實作，規格見 [docs/evaluation-plan.md](../docs/evaluation-plan.md)。
