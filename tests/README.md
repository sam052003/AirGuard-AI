# 測試

`tests/test_moenv.py`（17 項）、`tests/test_baselines.py`（11 項）與 `tests/test_contracts.py`（4 項）共 32 項離線單元測試：
- W1：`.env` 載入與系統環境變數優先序、`station_id`／`item_eng_name`／`filters` 白名單驗證、`AQX_P_07`／`AQX_P_432`／`AQX_P_488`／`AQX_P_13` 解析、缺值／異常值／有限正數 QC 啟發式門檻（拒絕 `NaN`/`Infinity`/`<= 0` 與嚴格 `allow_nan=False` JSON）、分離完整性與官方來源證據、重複紀錄策略、`--raw-dir` 原始快照保存與完整品質報告重算（含 `source_id` 不符拒絕）、完整首尾日曆月 vs 日曆完整率達標月語意。
- W2：`1/3/6h` Persistence 與 Seasonal Naive 精確值、檔案完整性（`snapshot_integrity_verified`）與官方來源證據（`official_origin_evidence`）分離（自製快照不宣稱獨立核實官方來源）、時間間斷依真實 UTC timestamp 查表、naive datetime 時區拒絕、未來資料洩漏防護、70/15/15 時序切分無 test 洩漏、無 manifest 解封 Test 拒絕、同時 `--evaluate-test`＋`--save-split-manifest` 拒絕、多來源快照完整 SHA256 與站點集合驗證（改動第一份不改第二份必拒絕）、版本化 Frozen Split Manifest 結構與無秘密檢查、matched pairs 公平比較、Skill 分母為 0／無共同樣本／非有限指標保護、磁碟 JSON 含完整 `artifacts` 欄位及非 hourly 資料拒絕。

執行：`py -m unittest discover -s tests -v`。全部測試均使用合成資料與假金鑰，不讀取本機真實 `.env`。
