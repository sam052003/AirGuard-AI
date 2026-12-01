# 測試

`tests/test_moenv.py`（17 項）、`tests/test_baselines.py`（11 項）、`tests/test_ml.py`（8 項）與 `tests/test_contracts.py`（4 項）共 **40 項離線單元與整合測試**：
- **W1**（`test_moenv.py`）：`.env` 載入與系統環境變數優先序、`station_id`／`item_eng_name`／`filters` 白名單驗證、`AQX_P_07`／`AQX_P_432`／`AQX_P_488`／`AQX_P_13` 解析、缺值／異常值／有限正數 QC 啟發式門檻（拒絕 `NaN`/`Infinity`/`<= 0` 與嚴格 `allow_nan=False` JSON）、分離完整性與官方來源證據、重複紀錄策略、`--raw-dir` 原始快照保存與完整品質報告重算（含 `source_id` 不符拒絕）、完整首尾日曆月 vs 日曆完整率達標月語意。
- **W2**（`test_baselines.py`）：`1/3/6h` Persistence 與 Seasonal Naive 精確值、檔案完整性（`snapshot_integrity_verified`）與官方來源證據（`official_origin_evidence`）分離（自製快照不宣稱獨立核實官方來源）、時間間斷依真實 UTC timestamp 查表、naive datetime 時區拒絕、未來資料洩漏防護、70/15/15 時序切分無 test 洩漏、無 manifest 解封 Test 拒絕、同時 `--evaluate-test`＋`--save-split-manifest` 拒絕、多來源快照完整 SHA256 與站點集合驗證（改動第一份不改第二份必拒絕）、版本化 Frozen Split Manifest 結構與無秘密檢查、matched pairs 公平比較、Skill 分母為 0／無共同樣本／非有限指標保護、磁碟 JSON 含完整 `artifacts` 欄位及非 hourly 資料拒絕。
- **W3**（`test_ml.py`）：時間間斷下依真實 UTC timestamp 計算 `lag_0/1/3/6/12/24/48/168h` 與因果 trailing rolling（缺值／無效值保留 `NaN` 並附缺值旗標，絕不補 0）、竄改未來觀測對特徵零影響、`max_series_utc` 截斷與 naive datetime 防護、Train-only `SimpleImputer`／`StandardScaler` 驗證、竄改 Test 區間或未來 Validation Fold 對先前折零洩漏、Ridge／Random Forest／XGBoost 在 1／3／6h 之固定種子重現性、非合成資料與原始快照強制要求既有 `w2.split.v2` Frozen Split Manifest（拒絕 `--source-kind synthetic` 偽裝繞過、SHA／QC 不符拒絕執行且 Test 預設密封）、模型封包儲存與 `PM25ForecastService.load()` SHA256 竄改拒絕、`w3.inference_input.v1` 推論輸入契約與新鮮度／稀疏度降級（過期 `t-23h`、稀疏、缺 `lag_0h` 延遲揭露、錯誤單位、移動平均誤用、非法數值、重複時間戳、未來觀測忽略）及零分母 Skill 與非法模型／QC 門檻拒絕。
- **契約**（`test_contracts.py`）：API Request／Response JSON Schema Draft 2020-12 結構與 30 題 Agent 驗收規格檢查。

執行：`py -m unittest discover -s tests -v`。全部測試均使用 `data/fixtures/` 合成資料與假金鑰，不讀取本機真實 `.env` 或 `data/raw/`。
