# 模型與 Agent 實驗

此處存放實驗腳本與輸出目錄說明；實際產出（`experiments/outputs/`）由 `.gitignore` 排除，不將大型實驗檔或原始資料提交倉庫。

- **W2 Baseline（2026-12-01 已完成本機實測）**：
  - 版本化凍結切分設定（不含 API Key 或原始觀測資料）：[w2_frozen_split_manifest_site32.json](w2_frozen_split_manifest_site32.json)（試點西屯 `32`）、[w2_frozen_split_manifest_taichung6.json](w2_frozen_split_manifest_taichung6.json)（臺中 6 站）。
  - 日常開發預設密封 Test（`py -m airguard.baselines --input data/raw/aqx_p_13_site32 --station-id 32 --on-duplicate dedup_identical --split-manifest experiments/w2_frozen_split_manifest_site32.json --output-dir experiments/outputs/w2_site32_dev`），解封 Test 時強制同時提供既有 `--split-manifest` 與 `--evaluate-test`；結果摘要與限制記錄於 [docs/w2-baseline-results.md](../docs/w2-baseline-results.md)。
- **W3 ML 模型（Ridge／RF／XGBoost）與 Agent 30 題實驗**：尚未執行，規格見 [docs/evaluation-plan.md](../docs/evaluation-plan.md)。
