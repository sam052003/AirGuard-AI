# 模型與 Agent 實驗

此處存放實驗腳本與輸出目錄說明；實際產出（`experiments/outputs/`）由 `.gitignore` 排除，不將大型實驗檔或原始資料提交倉庫。

- **W2 Baseline（2026-12-01 已完成本機實測）**：日常開發預設僅評分 Train／Validation（`py -m airguard.baselines --input data/raw/aqx_p_13_site32 --station-id 32 --on-duplicate dedup_identical --save-split-manifest experiments/outputs/w2_site32/frozen_split_manifest.json --output-dir experiments/outputs/w2_site32_dev`），最終 Test 評分須明示 `--evaluate-test` 並搭配 `--split-manifest` 驗證；評估結果摘要與 SHA256 追蹤記錄於 [docs/w2-baseline-results.md](../docs/w2-baseline-results.md)。
- **W3 ML 模型（Ridge／RF／XGBoost）與 Agent 30 題實驗**：尚未執行，規格見 [docs/evaluation-plan.md](../docs/evaluation-plan.md)。
