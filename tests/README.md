# 測試

`tests/test_moenv.py`（16 項）、`tests/test_baselines.py`（7 項）與 `tests/test_contracts.py`（4 項）共 27 項離線單元測試：
- W1：`.env` 載入與系統環境變數優先序、`station_id`／`item_eng_name`／`filters` 白名單驗證、`AQX_P_07`／`AQX_P_432`／`AQX_P_488`／`AQX_P_13` 解析、缺值／異常值／可配置 QC 啟發式門檻、重複紀錄策略、`--raw-dir` 原始快照保存與完整品質報告重算（含 `source_id` 不符拒絕）、完整首尾日曆月 vs 日曆完整率達標月語意。
- W2：`1/3/6h` Persistence 與 Seasonal Naive 精確值、時間間斷依真實 UTC timestamp 查表、未來資料洩漏防護、70/15/15 時序切分無 test 洩漏、matched pairs 公平比較、Skill 分母為 0／無共同樣本保護、CLI 端對端快照重跑與非 hourly 資料拒絕。

執行：`py -m unittest discover -s tests -v`。全部測試均使用合成資料與假金鑰，不讀取本機真實 `.env`。
