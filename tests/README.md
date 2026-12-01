# 測試

`tests/test_moenv.py`（17 項）、`tests/test_baselines.py`（11 項）、`tests/test_ml.py`（8 項）、`tests/test_agent.py`（14 項，含 Track B 30 題實跑、資料／預測時間／指引安全信任邊界、去敏、跨請求有界執行與完整 request deadline 測試）與 `tests/test_contracts.py`（4 項）共 **54 項離線單元與整合測試**：
- **W1**（`test_moenv.py`）：`.env` 載入與系統環境變數優先序、`station_id`／`item_eng_name`／`filters` 白名單驗證、`AQX_P_07`／`AQX_P_432`／`AQX_P_488`／`AQX_P_13` 解析、缺值／異常值／有限正數 QC 啟發式門檻、分離完整性與官方來源證據、重複紀錄策略、`--raw-dir` 原始快照保存與完整品質報告重算、完整首尾日曆月語意。
- **W2**（`test_baselines.py`）：`1/3/6h` Persistence 與 Seasonal Naive、完整性與官方來源證據分離、真實 UTC timestamp 查表、未來洩漏防護、70/15/15 切分、Frozen Split Manifest 強制驗證與多來源 SHA256／站點集合鎖定、matched pairs 與零分母保護。
- **W3**（`test_ml.py`）：42 維嚴格因果特徵、Train-only Imputer／Scaler、5 折擴張重擬合零洩漏、Ridge／Random Forest／XGBoost 1/3/6h 重現性、原始快照無條件強制 Frozen Split Manifest（禁任何 synthetic／目錄豁免）、Test 預設密封、`w3.inference_input.v1` 輸入契約與過期／稀疏／缺 `lag_0h` 降級、JSONL 單位一致性與模型封包 SHA256 驗證。
- **W4**（`test_agent.py`）：環境部官方 AQI 6 級上下界（`0/50/51/100/101/150/151/200/201/300/301/500`）與一般／敏感族群指引（`moenv-aqi-rules-2025.1`）、禁止模型 PM2.5 換算官方未來 AQI、8 項白名單工具意圖參數校驗與伺服器端證據綁定（攔截 LLM 偽造 AQI／observations／forecasts／segments 及缺少前置證據呼叫）、後端鎖定 `as_of_utc`／`origin_at_utc`／`max_aqi_age_hours`／`population_group`（禁止改用舊歷史時間基準、無時區時間戳、提高新鮮度門檻或對 `unspecified` 擅自推定）、`verify_output` 獨立 AQI 時效／預測起點與目標時間（`origin == as_of`、`target == origin + h`）／族群／跨工具一致性／假 URL／未接地數字／禁用宣稱攔截、未知工具／非白名單參數／惡意鍵名／`trace_id` 密鑰零洩漏去敏、跨請求 `BoundedTimeoutExecutor` 有界執行／逾時後延遲返回絕不污染證據／並行共享 `MOENVClient` per-call timeout 隔離、完整整請求 wall-clock deadline（涵蓋阻塞 Planner 與 LLM HTTP timeout）、`compare_windows`（保守 MAE 門檻啟發式）與 `estimate_exposure_index` 確定性契約、對抗性 Mock LLM 越權工具與 Prompt Injection 防護、缺外部 LLM Key 安全降級、`LiveW1W3ToolProvider` 串接真實 W3 合成模型封包，以及 **Track B 全部 30 題（A01–F05）於 Rule-only 與 Mock LLM 雙模式實際執行**。
- **契約**（`test_contracts.py`）：API Request／Response JSON Schema Draft 2020-12 結構與 30 題規格完整性檢查。

執行：`py -m unittest discover -s tests -v`。全部測試均使用 `data/fixtures/` 合成資料與假金鑰，不讀取本機真實 `.env` 或 `data/raw/`。
