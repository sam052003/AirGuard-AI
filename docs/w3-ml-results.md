# AirGuard AI｜W3 PM2.5 1／3／6h 機器學習模型實測報告（Validation 五折前向驗證）

**更新日期**：2026-12-01  
**對應規格**：Issue #12、`docs/requirements.md`（FR-03／FR-12）、`docs/evaluation-plan.md`（Track A）、`DESIGN.md` 第 4 節、`docs/dependency-policy.md`  
**實作程式**：[`src/airguard/features.py`](../src/airguard/features.py)（`w3.features.v1`）、[`src/airguard/ml.py`](../src/airguard/ml.py)（`w3.v1`、`w3.model_bundle.v1`）  
**測試檔案**：[`tests/test_ml.py`](../tests/test_ml.py)（8 項 W3 測試，全專案共 40 項離線測試通過）

> [!IMPORTANT]
> **研究邊界與資料治理聲明**
> 1. **嚴守 Test 密封原則**：W3 開發、特徵選擇與超參數調整**僅使用 Train 與 Validation**，**Test 未用於 W3 訓練、調參或評分；完整原始資料僅用於 Frozen Split Manifest 雜湊核對**（確認全序列 SHA256 與站點切分一致後，ML 管線隨即物理截斷至 `val_end_utc`）。**未使用亦不得使用 W2 已揭露的 Test 指標挑模或調參**，且本報告**未執行任何 W3 Test 評分**（`test_split_unsealed = false`，`metrics_by_split.test.status = "sealed_not_evaluated"`）。若未來經專案負責人明確授權針對既有 W2 Test 區間執行最終對照，亦須標註為 **locked historical comparison**（因 W2 Test 數據已公開，非嚴格未見盲測集）。
> 2. **檔案完整性 ≠ 官方獨立加密驗證**：沿用 W2 語意，本機原始快照通過分頁與批次 SHA256 核對（`snapshot_integrity_verified = true`），但因環境部 API 未提供數位簽章，來源證據一律標記 `official_origin_independently_verified = false`、`official_origin_evidence = "self_recorded_moenv_capture_not_independently_verified"`。
> 3. **重建歷史回測限制**：所有結果皆標記 `backtest_mode = "reconstructed_from_observed_at"`，因 `AQX_P_13` 未記錄歷史實際發布延遲時間戳。
> 4. **預測標的與醫療界線**：預測標的為官方測站逐時原始 PM2.5（單位 `μg/m³`），不等於官方 AQI；高污染分層門檻 `35.5 μg/m³` 僅為**分析分層門檻，非醫療安全標準**；MAE 下降不代表已實證改善戶外活動健康結果。

---

## 1. 資料來源、SHA256 與 Frozen Split Manifest 版本

W3 完全沿用 W2 版本化凍結切分設定（`manifest_version = "w2.split.v2"`），不重新切分既有資料，亦未改動 `data/raw/aqx_p_13_site32/` 原始快照：

| 項目 | 數值 |
|---|---|
| 優先試點測站 | 臺中西屯站（`station_id = 32`） |
| 原始快照目錄（Git ignored） | `data/raw/aqx_p_13_site32/`（W1 擷取時間 `2026-11-24T15:29:22Z`，未改動） |
| 原始快照批次 SHA256 | `68e8247f2f3745bedbf30eb46e17755056dee23c08de77e9e0df50612de4c213` |
| 測站正規化序列 SHA256（`canonical_series_sha256`） | `0744893b77c941a3bfa93580c277e4a1410801ff04b57c85a1389bfd393ad516` |
| Frozen Split Manifest 檔案 | [`experiments/w2_frozen_split_manifest_site32.json`](../experiments/w2_frozen_split_manifest_site32.json) |
| Frozen Split Manifest SHA256 | `1511e1bf619e6772c837c9958e33b9c24aeb17854fbfdb00801e27aada847c66` |
| QC 規則（與 W2 完全鎖定一致） | `on_duplicate = "dedup_identical"`、`max_valid_pm25_ug_m3 = 1000.0`（可調整啟發式門檻） |
| Train 目標時間窗（70%） | `2024-03-10T16:00:00Z`～`2026-01-31T05:00:00Z`（`2024-03-11 00:00`～`2026-01-31 13:00`+08:00，`16,598 h`） |
| Validation 目標時間窗（15%） | `2026-01-31T06:00:00Z`～`2026-06-28T09:00:00Z`（`2026-01-31 14:00`～`2026-06-28 17:00`+08:00，`3,556 h`） |
| Test 目標時間窗（15%，**W3 未用於訓練、調參或評分；完整原始資料僅用於 Frozen Manifest 雜湊核對**） | `2026-06-28T10:00:00Z`～`2026-11-23T15:00:00Z`（`3,558 h`，`sealed_not_evaluated`） |

---

## 2. 嚴格因果特徵規格與缺值規則（`w3.features.v1`）

於每個預測起點 `origin_at_utc = t` 抽取 **42 維**特徵（實作於 [`src/airguard/features.py`](../src/airguard/features.py)），所有查詢強制通過 `assert_no_future_leakage(lookup_utc, origin_at_utc)` 驗證，嚴格確保 `lookup_utc <= t` 且依真實 UTC timestamp 對齊（絕不對刪除缺值後的壓縮索引做 shift）：

| 類別 | 欄位（共 42 維） | 計算與缺值規則 |
|---|---|---|
| PM2.5 滯後值（8 維） | `lag_0h, lag_1h, lag_3h, lag_6h, lag_12h, lag_24h, lag_48h, lag_168h` | 依真實 UTC 時間 `t - k` 查表；缺失／無效／未觀測一律保留 `NaN`，**絕不填補為 `0 μg/m³`** |
| 滯後值缺值旗標（8 維） | `lag_{0,1,3,6,12,24,48,168}h_is_missing` | 缺失／無效／未觀測為 `1.0`，有效為 `0.0` |
| 因果滑動視窗統計（20 維） | 過去 `w ∈ {3, 6, 12, 24}` 小時（`[t-(w-1)h .. t]`）各含 `roll_{w}h_mean`, `roll_{w}h_std`, `roll_{w}h_min`, `roll_{w}h_max`, `roll_{w}h_valid_count` | 僅使用 `<= t` 的有效觀測；有效數 `= 0` 時 `mean/min/max` 為 `NaN`，有效數 `< 2` 時 `std` 為 `NaN` |
| 週期性時間特徵（6 維） | `hour_sin, hour_cos, dow_sin, dow_cos, month_sin, month_cos` | 僅由 `origin_at_utc` 轉 `Asia/Taipei` 決定性計算，不含未來資訊 |

- **樣本資格與拒算規則**：
  - 目標 `y(t + h)` 缺失／無效／未觀測者不納入評估（記錄於 `target_unavailable_reasons`）。
  - 若過去 24 小時完全無有效觀測（`roll_24h_valid_count < 1`），ML 明確標記 `insufficient_recent_history` 並拒算，不憑空輸出數值。
  - 所有補值（`SimpleImputer(strategy="median", keep_empty_features=True)`）與標準化（Ridge 專用 `StandardScaler`）皆封裝於 `sklearn.pipeline.Pipeline`，**僅於各折訓練窗內 `fit`**。
  - 模型預測後僅套用物理非負下限裁切 `max(0.0, y_hat)`（PM2.5 濃度不可為負），並檢查非有限數值。

---

## 3. 模型設定、有限超參數搜尋範圍與驗證方法

- **驗證方法**：**5 折擴張視窗前向重擬合（`expanding_window_rolling_origin_retraining`）**。
  - 將 Validation 區間依時間先後等分為 5 折 `F_1..F_5`（邊界與 W2 一致）。
  - 評估第 `k` 折時，訓練集僅包含 `target_at_utc < fold_k_start_utc` 的有效樣本（第 1 折僅用 `train`；第 2 折用 `train + F_1`；…；第 5 折用 `train + F_1..F_4`），**每折重新 `fit` Imputer、Scaler 與模型**，絕不接觸當折或未來資料。
  - 選模策略：以 5 折合併 OOF Validation MAE 最小者選出各模型超參數（平手取 RMSE 較低者）。**注意**：經由 Validation 選出超參數後的 Validation 指標屬 post-selection 結果（可能含輕微選模樂觀偏誤），並非無偏最終盲測估計。
- **固定種子**：`random_seed = 42`；候選搜尋格點如下：
  - **Ridge**：`Pipeline(SimpleImputer(median) → StandardScaler → Ridge)`；`alpha ∈ {0.1, 1.0, 10.0, 100.0}`（4 組）。
  - **Random Forest**：`Pipeline(SimpleImputer(median) → RandomForestRegressor)`；3 組有限候選：`(n_estimators=150, max_depth=10, min_samples_leaf=5, max_features=0.7)`、`(150, 16, 3, 0.7)`、`(200, 12, 10, "sqrt")`。
  - **XGBoost**：`Pipeline(SimpleImputer(median) → XGBRegressor(tree_method="hist", objective="reg:squarederror"))`；4 組有限候選：`(n_estimators=150, max_depth=4, lr=0.05, reg_lambda=1.0)`、`(250, 4, 0.05, 5.0)`、`(200, 6, 0.03, 5.0)`、`(200, 3, 0.08, 1.0)`（皆 `subsample=0.8, colsample_bytree=0.8`）。

---

## 4. 西屯站 `32` 實測結果（Validation 5 折前向驗證，Test 密封）

### 4.1 全五模型共同交集公平比較（`all_models_matched_comparison`）與資料覆蓋率

西屯站 Validation 期間（`2026-01-31 14:00`～`2026-06-28 17:00`+08:00，總時長 `3,556 h`）中，有效目標時槽 `n_eligible = 3,465`；全五模型同時具預測值之共同目標時間點 **`n_matched = 3,367`**（覆蓋 `97.17%` 有效目標，缺失差異來自 Persistence 需 `lag_0h`、Seasonal Naive 需 `t+h-24h`，而 ML 只需近 24h 具任一有效觀測故覆蓋率達 `99.94%`）：

| 時距 | 模型 | 全五模型共同 MAE (`μg/m³`) | 共同 RMSE (`μg/m³`) | Bias (`μg/m³`) | `ΔMAE vs Pers` | `Skill_MAE` | 自有覆蓋率（`n_pred / n_eligible`） | 缺失筆數 | 5 折 CV 訓練耗時（選定超參數） |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **1h** | Persistence | 3.0065 | 5.5073 | +0.0425 | 0.0000 | 0.0000 | 99.22% (`3,438/3,465`) | 27 | — |
| 1h | Seasonal Naive (24h) | 6.6579 | 9.6269 | +0.2302 | +3.6513 | -1.2145 | 97.89% (`3,392/3,465`) | 73 | — |
| 1h | Ridge (`alpha=100.0`) | 2.8728 | 4.5814 | +0.1424 | -0.1337 | +0.0445 | 99.94% (`3,463/3,465`) | 2 | 0.38s |
| 1h | Random Forest (`150, d=10, leaf=5, 0.7`) | 2.8662 | 4.1136 | +0.1380 | -0.1403 | +0.0467 | 99.94% (`3,463/3,465`) | 2 | 18.39s |
| 1h | **XGBoost (`200, d=3, lr=0.08, λ=1.0`)** | **2.8391** | **4.0776** | +0.1550 | **-0.1674** | **+0.0557** | 99.94% (`3,463/3,465`) | 2 | 2.11s |
| **3h** | Persistence | 4.2046 | 7.4514 | -0.0074 | 0.0000 | 0.0000 | 99.11% (`3,434/3,465`) | 31 | — |
| 3h | Seasonal Naive (24h) | 6.7128 | 10.1096 | +0.1913 | +2.5082 | -0.5965 | 97.89% (`3,392/3,465`) | 73 | — |
| 3h | Ridge (`alpha=100.0`) | 3.8691 | 6.3851 | +0.2260 | -0.3355 | +0.0798 | 99.94% (`3,463/3,465`) | 2 | 0.38s |
| 3h | Random Forest (`150, d=10, leaf=5, 0.7`) | 3.8657 | 6.2437 | +0.3141 | -0.3389 | +0.0806 | 99.94% (`3,463/3,465`) | 2 | 18.27s |
| 3h | **XGBoost (`150, d=4, lr=0.05, λ=1.0`)** | **3.8456** | **6.1817** | +0.4023 | **-0.3590** | **+0.0854** | 99.94% (`3,463/3,465`) | 2 | 1.84s |
| **6h** | Persistence | 5.2305 | 8.7268 | -0.0128 | 0.0000 | 0.0000 | 98.93% (`3,428/3,465`) | 37 | — |
| 6h | Seasonal Naive (24h) | 6.7113 | 10.1091 | +0.1838 | +1.4808 | -0.2831 | 97.89% (`3,392/3,465`) | 73 | — |
| 6h | Ridge (`alpha=100.0`) | 4.6694 | 7.2497 | +0.4286 | -0.5611 | +0.1073 | 99.94% (`3,463/3,465`) | 2 | 0.34s |
| 6h | **Random Forest (`200, d=12, leaf=10, sqrt`)** | **4.6629** | 7.0874 | +0.4343 | **-0.5675** | **+0.1085** | 99.94% (`3,463/3,465`) | 2 | 6.45s |
| 6h | XGBoost (`200, d=3, lr=0.08, λ=1.0`) | 4.6863 | **7.0856** | +0.7718 | -0.5442 | +0.1040 | 99.94% (`3,463/3,465`) | 2 | 1.83s |

> **兩兩配對檢核（`pairwise_vs_persistence`，不排除 Seasonal Naive 缺值樣本）**：
> - 1h（`n = 3,438`）：Persistence `3.0122` vs Ridge `2.8762`（Skill `+4.52%`）、RF `2.8680`（`+4.79%`）、XGBoost `2.8412`（`+5.68%`）。
> - 3h（`n = 3,434`）：Persistence `4.2073` vs Ridge `3.8789`（`+7.81%`）、RF `3.8706`（`+8.00%`）、XGBoost `3.8502`（`+8.49%`）。
> - 6h（`n = 3,428`）：Persistence `5.2325` vs Ridge `4.6799`（`+10.56%`）、RF `4.6719`（`+10.71%`）、XGBoost `4.6887`（`+10.39%`）。
> 結論與全五模型共同交集完全一致，確認 ML 優勢並非由缺值篩選偏差造成。

### 4.2 Validation 五折擴張重擬合逐折 MAE（全五模型共同交集，`μg/m³`）

| 時距 | Fold | 驗證期間（Asia/Taipei） | 折內訓練樣本數 | 共同驗證樣本 | Persistence | Seasonal 24h | Ridge | Random Forest | XGBoost |
|---|---|---|---|---:|---:|---:|---:|---:|---:|
| 1h | Fold 1 | `2026-01-31`～`2026-03-02` | 16,165 | 697 | 3.396 | 8.479 | 3.193 | 3.226 | **3.182** |
| 1h | Fold 2 | `2026-03-02`～`2026-03-31` | 16,872 | 696 | 3.345 | 7.398 | 3.237 | 3.244 | **3.208** |
| 1h | Fold 3 | `2026-03-31`～`2026-04-30` | 17,578 | 696 | 3.661 | 6.935 | 3.331 | 3.212 | **3.196** |
| 1h | Fold 4 | `2026-04-30`～`2026-05-30` | 18,284 | 663 | 2.626 | 5.878 | 2.546 | **2.524** | 2.540 |
| 1h | Fold 5 | `2026-05-30`～`2026-06-28` | 18,963 | 615 | **1.852** | 4.283 | 1.932 | 2.009 | 1.951 |
| 3h | Fold 1 | `2026-01-31`～`2026-03-02` | 16,159 | 697 | 4.851 | 8.482 | **4.480** | 4.521 | 4.532 |
| 3h | Fold 2 | `2026-03-02`～`2026-03-31` | 16,866 | 696 | 4.717 | 7.368 | 4.454 | 4.351 | **4.328** |
| 3h | Fold 3 | `2026-03-31`～`2026-04-30` | 17,572 | 696 | 4.948 | 7.182 | 4.286 | 4.161 | **4.109** |
| 3h | Fold 4 | `2026-04-30`～`2026-05-30` | 18,278 | 663 | 3.664 | 5.923 | **3.382** | 3.425 | 3.423 |
| 3h | Fold 5 | `2026-05-30`～`2026-06-28` | 18,957 | 615 | 2.634 | 4.286 | **2.570** | 2.714 | 2.679 |
| 6h | Fold 1 | `2026-01-31`～`2026-03-02` | 16,153 | 697 | 6.544 | 8.498 | **5.679** | 5.784 | 5.827 |
| 6h | Fold 2 | `2026-03-02`～`2026-03-31` | 16,860 | 696 | 5.866 | 7.369 | 5.322 | **5.139** | 5.155 |
| 6h | Fold 3 | `2026-03-31`～`2026-04-30` | 17,566 | 696 | 5.806 | 7.197 | 4.993 | **4.812** | 4.947 |
| 6h | Fold 4 | `2026-04-30`～`2026-05-30` | 18,272 | 663 | 4.563 | 5.903 | **4.021** | 4.122 | 4.183 |
| 6h | Fold 5 | `2026-05-30`～`2026-06-28` | 18,952 | 615 | **3.091** | 4.263 | 3.119 | 3.267 | 3.110 |

- **季節／低濃度觀察**：在冬春季高變異月份（Fold 1～4，2026-02～05），三種 ML 穩定優於 Persistence（6h MAE 減少 `0.54`～`0.99 μg/m³`）；但在夏季低濃度穩定期間（Fold 5，2026-06，PM2.5 均值顯著偏低），ML 反而略遜於 Persistence（1h Persistence `1.852` vs ML `1.932`～`2.009`；6h Persistence `3.091` vs ML `3.110`～`3.267`），顯示純單站濃度特徵在低背景期易受均值回歸拉高（正向 bias `+0.14`～`+0.77 μg/m³`）。

### 4.3 高污染分層（`≥ 35.5 μg/m³` 分析門檻）與預測失敗案例

| 時距 | 分析分層 | 共同樣本數 `n` | Persistence MAE | Ridge MAE (`Skill`) | RF MAE (`Skill`) | XGBoost MAE (`Skill`) |
|---|---|---:|---:|---:|---:|---:|
| 1h | 一般（`< 35.5 μg/m³`） | 3,320 | 2.902 | 2.760 (`+4.92%`) | 2.760 (`+4.91%`) | **2.732 (`+5.88%`)** |
| 1h | **偏高（`≥ 35.5 μg/m³`）** | 47 | **10.362** | 10.871 (`-4.92%`) | 10.369 (`-0.07%`) | 10.431 (`-0.66%`) |
| 3h | 一般（`< 35.5 μg/m³`） | 3,319 | 3.967 | **3.626 (`+8.60%`)** | 3.643 (`+8.15%`) | 3.626 (`+8.58%`) |
| 3h | **偏高（`≥ 35.5 μg/m³`）** | 48 | 20.646 | 20.689 (`-0.21%`) | 19.235 (`+6.83%`) | **19.008 (`+7.93%`)** |
| 6h | 一般（`< 35.5 μg/m³`） | 3,319 | 4.996 | 4.383 (`+12.28%`) | **4.380 (`+12.32%`)** | 4.414 (`+11.65%`) |
| 6h | **偏高（`≥ 35.5 μg/m³`）** | 48 | **21.438** | 24.485 (`-14.22%`) | 24.203 (`-12.90%`) | 23.494 (`-9.59%`) |

- **誠實揭露負 Skill 與尖峰失敗案例**：
  - 在 **6h 偏高濃度時段（`n = 48`）**，三種 ML 模型皆呈**負 Skill（`-9.59%`～`-14.22%`）**；1h 偏高時段亦略遜或打平 Persistence（`-0.07%`～`-4.92%`）。主因是僅憑單站 PM2.5 歷史滯後特徵、缺少風場／逆溫／上游測站傳輸資訊時，平方誤差損失下的回歸模型會對罕見極端值產生明顯均值回歸（低估突發飆升）。
  - **西屯站最大預測失敗案例（沿用 W2 已觀察之 2026-04-21 突發尖峰）**：
    1. `2026-04-21 11:00+08:00`（實測 `212.0 μg/m³`）：
       - 1h（前 1h 缺失，Persistence 跳過）：XGBoost 預測 `21.40 μg/m³`（絕對誤差 **`190.60 μg/m³`**）。
       - 3h（origin 濃度 `27.0`）：XGBoost 預測 `29.02 μg/m³`（絕對誤差 **`182.98 μg/m³`**）。
       - 6h（origin 濃度 `26.0`）：Random Forest 預測 `24.56 μg/m³`（絕對誤差 **`187.44 μg/m³`**）。
    2. `2026-04-21 02:00+08:00`（實測 `113.0 μg/m³`）：1h／3h／6h 最佳 ML 預測僅 `26.86`／`24.23`／`20.19 μg/m³`（絕對誤差 `86.14`～`92.81 μg/m³`），與 Persistence 幾乎同幅低估，顯示純單站時間序列模型無法預警局部突發排放或感測器瞬時飆高事件。
    3. `2026-02-15 23:00+08:00`（實測 `57.0 μg/m³`）：1h／3h／6h 最佳 ML 預測 `17.63`／`19.12`／`11.88 μg/m³`（絕對誤差 `37.88`～`45.12 μg/m³`）。

---

## 5. 臺中 6 站擴充驗證結果（沿用 `w2_frozen_split_manifest_taichung6.json`）

以 [`experiments/w2_frozen_split_manifest_taichung6.json`](../experiments/w2_frozen_split_manifest_taichung6.json)（SHA256：`ffca6a0b446d7ea68298eef9f64c5fca0546f568ab92e47b5fdb368bb96c6b92`）鎖定臺中 6 座官方測站原始快照與切分邊界，於本機完成 5 折擴張重擬合 Validation 評估（總耗時 `929.309 s`，`--n-jobs 8`，Test 全面密封；模型封包版本 `w3-v1-f25afb32-ffca6a0b`，`models/w3_taichung6/bundle_manifest.json` SHA256：`c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced`）：

| 測站 | 時距 | 共同／有效目標 (`n`) | Persistence MAE | Seasonal 24h MAE | Ridge MAE (`Skill`) | Random Forest MAE (`Skill`) | XGBoost MAE (`Skill`) | Validation 最佳 ML |
|---|---|---:|---:|---:|---:|---:|---:|---|
| 28 豐原 | 1h | 3,336 / 3,455 | 2.608 | 5.997 | 2.521 (`+3.34%`) | **2.520 (`+3.35%`)** | 2.521 (`+3.32%`) | `random_forest` |
| 28 豐原 | 3h | 3,332 / 3,455 | 3.630 | 6.004 | **3.352 (`+7.67%`)** | 3.388 (`+6.67%`) | 3.376 (`+7.01%`) | `ridge` |
| 28 豐原 | 6h | 3,327 / 3,455 | 4.532 | 6.010 | **4.020 (`+11.31%`)** | 4.043 (`+10.80%`) | 4.066 (`+10.29%`) | `ridge` |
| 29 沙鹿 | 1h | 3,345 / 3,463 | 2.985 | 6.706 | 2.859 (`+4.23%`) | 2.865 (`+4.04%`) | **2.834 (`+5.08%`)** | `xgboost` |
| 29 沙鹿 | 3h | 3,345 / 3,463 | 4.122 | 6.706 | 3.797 (`+7.90%`) | 3.820 (`+7.32%`) | **3.790 (`+8.06%`)** | `xgboost` |
| 29 沙鹿 | 6h | 3,344 / 3,463 | 5.129 | 6.693 | 4.549 (`+11.32%`) | 4.569 (`+10.92%`) | **4.501 (`+12.24%`)** | `xgboost` |
| 30 大里 | 1h | 3,325 / 3,450 | 2.968 | 6.622 | 2.840 (`+4.31%`) | 2.839 (`+4.33%`) | **2.814 (`+5.20%`)** | `xgboost` |
| 30 大里 | 3h | 3,319 / 3,450 | 4.139 | 6.620 | 3.767 (`+8.99%`) | 3.717 (`+10.20%`) | **3.693 (`+10.77%`)** | `xgboost` |
| 30 大里 | 6h | 3,313 / 3,450 | 4.975 | 6.618 | 4.433 (`+10.88%`) | **4.393 (`+11.69%`)** | 4.407 (`+11.41%`) | `random_forest` |
| 31 忠明 | 1h | 3,357 / 3,464 | 2.902 | 5.999 | 2.728 (`+6.01%`) | 2.719 (`+6.33%`) | **2.702 (`+6.89%`)** | `xgboost` |
| 31 忠明 | 3h | 3,354 / 3,464 | 3.878 | 6.009 | 3.526 (`+9.06%`) | 3.506 (`+9.59%`) | **3.471 (`+10.49%`)** | `xgboost` |
| 31 忠明 | 6h | 3,354 / 3,464 | 4.826 | 6.001 | 4.176 (`+13.46%`) | 4.140 (`+14.21%`) | **4.112 (`+14.79%`)** | `xgboost` |
| 32 西屯 | 1h | 3,367 / 3,465 | 3.007 | 6.658 | 2.873 (`+4.45%`) | 2.866 (`+4.67%`) | **2.842 (`+5.46%`)** | `xgboost` |
| 32 西屯 | 3h | 3,367 / 3,465 | 4.205 | 6.713 | 3.869 (`+7.98%`) | 3.866 (`+8.06%`) | **3.845 (`+8.54%`)** | `xgboost` |
| 32 西屯 | 6h | 3,367 / 3,465 | 5.230 | 6.711 | 4.669 (`+10.73%`) | **4.663 (`+10.85%`)** | 4.685 (`+10.43%`) | `random_forest` |
| 88 臺灣大道 | 1h | 1,098 / 1,151 | 2.617 | 4.825 | **2.447 (`+6.48%`)** | 2.448 (`+6.43%`) | 2.448 (`+6.43%`) | `ridge` |
| 88 臺灣大道 | 3h | 1,095 / 1,151 | 3.499 | 4.823 | **3.173 (`+9.31%`)** | 3.248 (`+7.17%`) | 3.201 (`+8.50%`) | `ridge` |
| 88 臺灣大道 | 6h | 1,092 / 1,151 | 4.275 | 4.818 | **3.685 (`+13.79%`)** | 3.735 (`+12.62%`) | 3.701 (`+13.42%`) | `ridge` |

- **跨站重要發現**：
  - 全部 6 站 × 3 時距（共 18 組）之三種 ML 模型在 Validation 全五模型共同交集下均優於 Persistence（最佳模型 `Skill_MAE` 介於 `+3.35%`～`+14.79%`），且隨預測時距拉長（1h → 3h → 6h）對 Persistence 的改善幅度單調增加。
  - **並非單一模型在所有測站皆勝出**：XGBoost 勝出 10/18 組（沙鹿、忠明全時距，大里與西屯 1h／3h）、Ridge 勝出 5/18 組（樣本較短之交通站臺灣大道 `88` 全時距與豐原 3h／6h）、Random Forest 勝出 3/18 組（豐原 1h、大里與西屯 6h），印證 `DESIGN.md` 不預設單一最佳模型的設計原則。
  - **多執行緒數值重現註記**：西屯 `32` 單站執行（`--n-jobs 4`）與 6 站批次執行（`--n-jobs 8`）間，Ridge 與 Random Forest 指標位元級完全一致，XGBoost `hist` 因多執行緒浮點加總順序在第三位小數有微小差異（1h MAE `2.839` vs `2.842`）；欲追求位元級一致重現請固定 `--n-jobs 1`（或固定相同 `--n-jobs`）。

---

## 6. 執行環境、訓練時間、版本與可重現指令

### 6.1 軟體環境與模型版本（西屯站 `32`）

| 欄位 | 實際紀錄 |
|---|---|
| 本機 Python 版本 | `3.14.3`（Windows 64-bit；GitHub Actions CI 以 Python `3.11` 與 `3.12` 驗證） |
| 核心 ML 套件版本（`requirements.lock.txt` 鎖定） | `numpy==2.4.4`、`scipy==1.17.1`、`scikit-learn==1.7.2`、`joblib==1.5.3`、`threadpoolctl==3.8.0`、`xgboost==3.2.0`、`python-dotenv==1.2.4` |
| 執行時基準 Git Commit | `f25afb32a40edee22beb7b91cc5b126b9831c7e8`（`main` 合併 PR #11 後） |
| 特徵規格版本 | `w3.features.v1`（42 維嚴格因果特徵） |
| W3 報告／模型封包 Schema | `w3.v1`／`w3.model_bundle.v1` |
| 西屯 `32` 模型封包版本（Git ignored `models/w3_site32/`） | `w3-v1-f25afb32-1511e1bf`（`bundle_manifest.json` SHA256：`80baa4c56f7013509b1a70ccd311dc67be1c920b34bbeae2efd450688a1b5966`；`fit_window_role = "train_plus_validation_excluding_test"`，`test_excluded = true`） |
| 西屯 `32` 完整 5 折格點搜尋＋重擬合總耗時 | `236.042 s`（`--n-jobs 4`） |

### 6.2 可重現指令（Windows PowerShell）

```powershell
# 1. 安裝鎖定依賴並執行全專案 39 項離線測試（W1/W2/W3/Contracts）
py -m pip install -c requirements.lock.txt -e .
py -m unittest discover -s tests -v

# 2. 合成資料離線冒煙測試（CI 同步執行，不讀取原始快照或 API Key）
py -m airguard.ml --input data/fixtures/aqx_p_13_ml_synthetic.json --rolling-folds 2 --fast-grid --source-kind synthetic

# 3. 西屯站 32 真實本機快照 5 折 Validation（強制核對 W2 Frozen Split Manifest，Test 密封）
py -m airguard.ml --input data/raw/aqx_p_13_site32 --split-manifest experiments/w2_frozen_split_manifest_site32.json --on-duplicate dedup_identical --rolling-folds 5 --seed 42 --n-jobs 4 --output-dir experiments/outputs/w3_site32 --save-models-dir models/w3_site32
```

### 6.3 W4／W5 推論介面、輸入契約與模型封包規格（`w3.model_bundle.v1`／`w3.inference_input.v1`）

- 儲存於 Git ignored 目錄（如 `models/w3_site32/`），包含 `bundle_manifest.json` 與各 `(station_id, horizon_h, model_name)` `.joblib` 檔案。
- **載入安全邊界**：`PM25ForecastService.load("models/w3_site32")` 於反序列化前強制驗證 `artifact_schema_version`、`feature_schema_version`、42 維 `feature_names` 順序以及每個 `.joblib` 檔案的 SHA256；**限內部受信任部署產物**，不可直接載入外部不可信來源之 `joblib`/`pickle`。
- **推論輸入契約（`w3.inference_input.v1`）**：`service.predict(station_id="32", origin_at_utc=..., observations=...)` 透過 `validate_inference_observations()` 強制校驗：
  - 僅保留 `observed_at_utc <= origin_at_utc`（自動忽略並於 `input_audit.future_observations_ignored` 記錄未來觀測）。
  - 嚴格核對 `pollutant = "PM2.5"`、`unit ∈ μg/m³`、`averaging_window = "hourly"`（拒絕 `moving_avg_24h` 等移動平均窗）、合法 `quality_flag`（`ok`/`missing`/`invalid`）、有限非負且符合 QC 上限之數值（拒絕 `NaN`/`Inf`/字串/負數/超門檻/重複時間戳）；違反契約時不拋出未處理例外，改回傳 `status = "unavailable"`、明確 `reason` 與 `validation_errors`。
  - **新鮮度與稀疏度保護**（門檻皆強制驗證為有限整數且可依產品與發布 SLA 調整）：預設 `max_observation_age_hours = 2`（整數 `0..24`）與 `min_valid_history_24h = 6`（整數 `1..24`）。無近期有效觀測回 `no_recent_valid_observations`、最新有效觀測超過 `max_observation_age_hours`（例如僅有 `t - 23h` 一筆觀測）回 `stale_observations`、近 24h 有效數低於 `min_valid_history_24h` 回 `insufficient_recent_history`，絕不將過期或極稀疏資料冒充即時 `ok` 預測。
  - **缺 `lag_0h` 延遲揭露與 Validation 門檻差異說明**：若當小時 `lag_0h` 缺失但最新有效觀測仍在 `max_observation_age_hours` 內且具足夠歷史，回傳 `data_freshness.freshness_status = "delayed_missing_lag_0h"`、明確 `latest_valid_observed_at_utc`／`observation_age_hours`，並於 `limitations` 與每筆預測的 `freshness_warning` 註明缺少 `lag_0h` 情境之誤差尚未單獨實測。請注意：W3 歷史 Validation 回測採 `min_valid_history_24h = 1`（且未施加 `max_observation_age_hours` 裁切）以對齊 W2 完整歷史覆蓋率，與線上推論預設（`max_observation_age_hours = 2`, `min_valid_history_24h = 6`）存在門檻差異；W4 正式整合前將補充相同推論門檻下的條件式 MAE 與覆蓋率評估。
  - 正常回傳 `DESIGN.md` 第 3.1 節相容之 1／3／6h `Forecast` 結構（含 `pm25_ug_m3`、`unit`、`model_name`、`model_version`、`dataset_version`、`feature_schema_version` 與 `error_reference`）。
  - 已於本機針對西屯 `32`（`origin = 2026-05-15T12:00+08:00`）完成端對端載入與 1／3／6h 推論驗證（`status = "ok"`）。

---

## 7. 已完成、尚未驗證與研究限制

- **已完成（已驗證）**：
  - 42 維嚴格因果 UTC 特徵工程（`src/airguard/features.py`）與 40 項離線單元／整合測試通過（涵蓋無未來洩漏、Train-only Imputer／Scaler、擴張折重擬合、非合成快照 `--source-kind synthetic` 繞過拒絕、Frozen Split Manifest 拒絕、推論輸入契約與新鮮度／稀疏度降級、模型封包 SHA256 防竄改與零分母保護）。
  - 鎖定 W1–W3 Python 依賴至單一 `requirements.lock.txt`，並驗證 Windows Python 3.14 與 CI Python 3.11／3.12 相容性。
  - 西屯站 `32` 與臺中 6 站真實快照 5 折 Validation 實測：三種 ML 模型在全部 6 站 × 1／3／6h（18/18 組）全五模型共同樣本均優於 Persistence（`Skill_MAE` `+3.35%`～`+14.79%`）與 24h Seasonal Naive。
- **尚未驗證／刻意未執行**：
  - **W3 Test 評分**：依研究治理規範於 W3 預設密封未執行（`not_run`）；後續須由專案負責人明確授權方可決定是否針對既有 W2 Test 區間執行一次性 locked historical comparison，或另行規劃新日期 prospective holdout。
  - **W4 Agent（30 題 Track B）、W5 Web UI、P1 SHAP 可解釋性**：均屬後續階段，尚未實作。
- **研究限制**：
  1. 目前僅使用單站歷史 PM2.5 與時間週期特徵，未整合風速／風向、大氣邊界層高度或上游測站空間特徵，因此無法預警突發局部尖峰（如 `2026-04-21`），且在 6h 偏高濃度時段（`≥ 35.5 μg/m³`）表現劣於 Persistence。
  2. Validation 超參數選擇於相同 5 折資料上進行，已誠實揭露 post-selection 樂觀偏誤風險。
  3. 歷史資料無真實 API 發布延遲時間戳（`backtest_mode = "reconstructed_from_observed_at"`），且 W3 Validation 評估採 `min_valid_history_24h = 1` 與線上 `PM25ForecastService` 預設門檻（`max_observation_age_hours = 2`, `min_valid_history_24h = 6`）不同；`error_reference` 反映整體 Validation 基準，不可直接解讀為缺 `lag_0h` 或嚴格新鮮度過濾後之已實測誤差（列為 W4 前置驗證事項）。
