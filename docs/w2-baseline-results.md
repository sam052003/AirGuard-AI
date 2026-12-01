# W2｜PM2.5 1／3／6h Baseline 評估與前向回測報告

**階段狀態（2026-12-01）**：
- **已完成（本機實測＋離線單元測試）**：W1 資料一致性補強、檔案完整性與官方來源證據分離（`snapshot_integrity_verified` vs `official_origin_independently_verified`／`official_origin_evidence`）、官方 `AQX_P_13` 逐時 PM2.5 `Persistence` 與 `Seasonal Naive (24h)` Baseline、按目標時間先後凍結之 `70% / 15% / 15%` 時序切分與版本化 Frozen Split Manifest（[site32](../experiments/w2_frozen_split_manifest_site32.json)、[taichung6](../experiments/w2_frozen_split_manifest_taichung6.json)，採預設密封＋強制 manifest 檢核之明示開封＋程序治理）、Validation 5 折前向回測（rolling-origin）、W2 基準測試集評估、共同有效樣本（matched pairs）公平比較與 Skill Score。
- **尚未開始（不在此階段宣稱完成）**：W3 ML 模型（Ridge、Random Forest、XGBoost）、SHAP 解釋、AI Agent 30 題評估、Web Dashboard 與部署 Demo。
- **驗證邊界聲明**：本文件所列臺中市 6 座官方測站之實測 MAE／RMSE／Skill 為開發者本機依 `data/raw/` 原始快照重算產出（不含 API Key，原始檔案與實驗產物位於 `.gitignore` 排除目錄）；GitHub Actions CI（Python 3.11／3.12）僅執行不依賴真實金鑰之離線合成 fixture 測試。ChatGPT Reviewer 依 PR diff 與 CI 審查，未獨立持有金鑰或原始 bytes 重算官方數據。請專案負責人於本機使用原始快照執行離線重播核對後留存紀錄。

---

## 1. 實驗設定與防洩漏規則

| 項目 | 規格 |
|---|---|
| 完整性與來源證據分離 | 嚴格分離 `snapshot_integrity_verified`（檔案 SHA256 是否與本地 `manifest.json` 一致）與 `official_origin_evidence`／`official_origin_independently_verified`（因環境部開放資料無官方數位簽章，離線檔案之 `official_origin_independently_verified` 恆為 `false`）：本機 `MOENVClient` 擷取快照標為 `self_recorded_moenv_capture_not_independently_verified`，自製快照標為 `unverified_local_manifest_claim`，一般本機 JSON／JSONL 標為 `none_unverified_local_file`，合成 fixture 標為 `synthetic_test_data` |
| 預測時距 | `h ∈ {1, 3, 6}` 小時（以明確時區之 UTC 真實 timestamp 精確對齊 `target_at = origin_at + h`；公開函式入口拒絕 naive datetime） |
| Baseline 模型 | 1. **Persistence**：`ŷ(t+h) = y(t)`<br>2. **Seasonal Naive (24h)**：`ŷ(t+h) = y(t+h−24h)`（因 `h≤6`，來源時間恆滿足 `t+h−24h ≤ t`，嚴格依 UTC timestamp 查表，絕不以壓縮列索引偏移） |
| 防洩漏與 Frozen Test 保護 | `assert_no_future_leakage(source_at, origin_at)` 強制檢查 `source_at ≤ origin_at`；各 split 評估視窗僅存取 `timestamp ≤ split_end_utc` 之觀測。CLI 採**預設密封＋明示開封＋程序治理**：預設為 `development_validation_only`（密封 Test 不評分）；啟用 `--evaluate-test` 時**強制**提供既有 `--split-manifest` 且禁止同時 `--save-split-manifest`，完整核對全部輸入來源 SHA256（`all_source_sha256s` 與每站 `source_sha256s`／`canonical_series_sha256`）、精確站點集合、QC 參數與 UTC 切分邊界，任一不符立即拒絕（exit code `1`） |
| 時序切分規則 | 依**目標時間（`target_observed_at_utc`）**將該站連續小時時間軸按 `70% train / 15% validation / 15% test` 切分（不 shuffle）；Validation 另切分為 5 折連續時間前向區塊（rolling-origin）。註：本報告已揭露之 W2 Test 數據為明示 `--evaluate-test` 取得之 W2 基準歷史紀錄；**後續 W3 選模階段一律僅使用預設 Validation 模式，禁止以 Test 反覆調參** |
| 缺值與 QC 規則 | 缺值（`missing`）、無效值（`invalid`，含 `< 0` 或超過可調整 QC 啟發式門檻 `--max-pm25 1000.0`，嚴格拒絕 `NaN`/`Infinity`/`<= 0`，所有 JSON 輸出採 `allow_nan=False`）與整日未觀測時槽（`unobserved`）絕不補 0 或內插；來源或目標缺失時跳過並記錄原因；上游完全相同重複日採 `--on-duplicate dedup_identical` 去重 |
| 公平比較與指標 | 分站、分 split、分時距輸出全體可用樣本與**共同有效樣本（`matched_comparison`）**之 `MAE`、`RMSE`（μg/m³）與 `Skill_MAE = 1 − MAE_model / MAE_persistence`；分母為 0 或無共同樣本回傳 `null + reason` |
| 回測時間語意 | 因 `AQX_P_13` 無歷史每小時實際發布延遲時間戳（`published_at_utc=null`），所有回測一律標記 `backtest_mode="reconstructed_from_observed_at"`，**非嚴格 point-in-time 即時發布回測** |

---

## 2. 原始快照資料版本與 SHA256 來源追蹤

西屯站（`32`）直接沿用 W1（2026-11-24）保存且未覆寫之原始快照 `data/raw/aqx_p_13_site32/`；其餘 5 座臺中市測站（`28, 29, 30, 31, 88`）於 2026-12-01 依相同 `--raw-dir` 分頁流程補齊原始快照並驗證 SHA256：

| `station_id` | 站名 | 快照擷取時間 (UTC) | 資料涵蓋期間 (`Asia/Taipei`) | 總小時時間軸 | 涵蓋月份（完整首尾月／日曆≥80%月／僅視窗達標月） | 批次 SHA256 |
|---|---|---|---|---:|---|---|
| `32` | **西屯（首選試點）** | `2026-11-24T15:29:22Z` | `2024-03-11 00:00`～`2026-11-23 23:00` | 23,712 | 33（**28** 完整首尾 / 31 日曆≥80% / 2 局部邊界） | `68e8247f2f3745bedbf30eb46e17755056dee23c08de77e9e0df50612de4c213` |
| `28` | 豐原 | `2026-12-01T04:10:23Z` | `2024-03-18 00:00`～`2026-11-30 23:00` | 23,712 | 33（29 完整首尾 / 32 日曆≥80% / 0 僅視窗） | `641b58e7ea18f240ff9fee1b068295b6f8ff0fa72ea1ef314c07c389c0ee539b` |
| `29` | 沙鹿 | `2026-12-01T04:10:29Z` | `2024-03-18 00:00`～`2026-11-30 23:00` | 23,712 | 33（29 完整首尾 / 32 日曆≥80% / 0 僅視窗） | `2534f51925dbe313f4575e280639d0a5f4859676b46ed2d17a787cd291f59f21` |
| `30` | 大里 | `2026-12-01T04:10:31Z` | `2024-03-18 00:00`～`2026-11-30 23:00` | 23,712 | 33（29 完整首尾 / 32 日曆≥80% / 0 僅視窗） | `17476cd07e513ba438502de2b7a7a044d426cbab9a7ef8063b4fa7e6e8cc6f41` |
| `31` | 忠明 | `2026-12-01T04:10:33Z` | `2024-03-18 00:00`～`2026-11-30 23:00` | 23,712 | 33（29 完整首尾 / 32 日曆≥80% / 0 僅視窗） | `a5c210821c24d804f03c0206e03b26b056db5de8bd4f45936c4ce07561ffc4f8` |
| `88` | 臺灣大道（交通站） | `2026-12-01T04:10:35Z` | `2026-01-02 00:00`～`2026-11-30 23:00` | 7,992 | 11（9 完整首尾 / 11 日曆≥80% / 0 僅視窗） | `7f0456f726c8e49c76d0eb38181e474f9d950bfd05c3c5f9c668f5b23d347261` |

> 註：西屯站 `32` 涵蓋之 33 個月份中，嚴格滿足首尾完整跨度且達標者為 **28 個月**；另有 **3 個月**（`2024-08`、`2024-09`、`2026-06`）缺少月初或月底單日但整月日曆完整率仍達 ≥80%（`calendar_coverage_trainable_months = 31`）；首月 `2024-03` 與末月 `2026-11` 為僅局部視窗達標之邊界月（`partial_window_only_trainable_months = 2`）。

---

## 3. 首選試點站：臺中西屯站（`station_id=32`）詳細結果

### 3.1 凍結之時間切分邊界（`23,712` 小時連續時間軸）

| Split | 角色 | 時間軸小時數（比例） | UTC 起迄區間 | 臺灣時間（`Asia/Taipei`）起迄區間 |
|---|---|---:|---|---|
| `train` | 歷史基準與後續 W3 擬合區間 | 16,598 (70.00%) | `2024-03-10T16:00Z` ～ `2026-01-31T05:00Z` | `2024-03-11 00:00` ～ `2026-01-31 13:00` |
| `validation` | 開發期 5 折 rolling-origin 驗證 | 3,556 (15.00%) | `2026-01-31T06:00Z` ～ `2026-06-28T09:00Z` | `2026-01-31 14:00` ～ `2026-06-28 17:00` |
| `test` | 凍結保留測試集（預設密封；明示 `--evaluate-test` 解封） | 3,558 (15.01%) | `2026-06-28T10:00Z` ～ `2026-11-23T15:00Z` | `2026-06-28 18:00` ～ `2026-11-23 23:00` |

### 3.2 西屯站（`32`）共同有效樣本（Matched Pairs）Baseline 評估表

| Split | 時距 | `n_eligible` | `n_matched` | Persistence MAE (μg/m³) | Persistence RMSE (μg/m³) | Seasonal Naive (24h) MAE (μg/m³) | Seasonal Naive (24h) RMSE (μg/m³) | Seasonal Skill (vs Persistence) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `train` | `1h` | 16,172 | 15,689 | 2.810 | 3.924 | 6.487 | 8.955 | `-1.308` |
| `validation` | `1h` | 3,465 | 3,367 | **3.007** | **5.507** | 6.658 | 9.627 | `-1.214` |
| `validation` | `3h` | 3,465 | 3,367 | **4.205** | **7.451** | 6.713 | 10.110 | `-0.597` |
| `validation` | `6h` | 3,465 | 3,367 | **5.230** | **8.727** | 6.711 | 10.109 | `-0.283` |
| `test` | `1h` | 3,409 | 3,298 | **2.765** | **3.736** | 5.232 | 6.941 | `-0.892` |
| `test` | `3h` | 3,409 | 3,298 | **3.722** | **4.994** | 5.236 | 6.945 | `-0.407` |
| `test` | `6h` | 3,409 | 3,297 | **4.443** | **5.908** | 5.245 | 6.957 | `-0.181` |

### 3.3 西屯站（`32`）Validation 5 折 Rolling-Origin 前向穩定度（Matched Pairs）

| Fold | 臺灣時間起迄（`Asia/Taipei`） | `n_matched` | 1h Pers / Seas MAE | 3h Pers / Seas MAE | 6h Pers / Seas MAE | 6h Seasonal Skill |
|---|---|---:|---|---|---|---:|
| Fold 1 | `2026-01-31 14:00` ～ `2026-03-02 05:00` | 697 | 3.396 / 8.479 | 4.851 / 8.482 | 6.544 / 8.498 | `-0.299` |
| Fold 2 | `2026-03-02 06:00` ～ `2026-03-31 20:00` | 696 | 3.345 / 7.398 | 4.717 / 7.368 | 5.866 / 7.369 | `-0.256` |
| Fold 3 | `2026-03-31 21:00` ～ `2026-04-30 11:00` | 696 | 3.661 / 6.935 | 4.948 / 7.182 | 5.806 / 7.197 | `-0.240` |
| Fold 4 | `2026-04-30 12:00` ～ `2026-05-30 02:00` | 663 | 2.626 / 5.878 | 3.664 / 5.923 | 4.563 / 5.903 | `-0.294` |
| Fold 5 | `2026-05-30 03:00` ～ `2026-06-28 17:00` | 615 | 1.852 / 4.283 | 2.634 / 4.286 | 3.091 / 4.263 | `-0.379` |

### 3.4 高濃度時段分層誤差與典型失敗案例（西屯站 `32`）

- **高濃度分層（以觀測值 `≥ 35.5 μg/m³` 區分）**：
  - `validation`（`n_matched=47..48`）：`1h` Persistence MAE 由正常時段的 `2.902` 升至 **`10.362 μg/m³`**，`6h` 升至 **`21.438 μg/m³`**（明顯低估急升事件，bias `-21.396`）；Seasonal Naive `6h` MAE 為 `25.917 μg/m³`。
  - `test`（`n_matched=23`）：`1h` Persistence MAE 由正常時段的 `2.754` 升至 **`4.391 μg/m³`**，`6h` 升至 **`12.348 μg/m³`**（bias `-12.174`）；Seasonal Naive `6h` MAE 為 `14.391 μg/m³`。
- **典型失敗案例（Validation Fold 3）**：`2026-04-21 11:00+08:00` 西屯站小時 PM2.5 驟升至 `212.0 μg/m³`（前 1 小時與後 1 小時分別為 `27.0` 與 `21.0 μg/m³`），造成 Persistence `1h` 在 12:00 產生 `191.0 μg/m³` 的單點誤差，並拉高 Fold 3 的 RMSE（`9.263 μg/m³`），同時導致 Seasonal Naive 在隔日（`2026-04-22 11:00`）複製該單小時尖峰而產生 `195.0 μg/m³` 誤差。此類短時尖峰事件為 W3 特徵設計與不確定性區間評估之關鍵參考。

---

## 4. 臺中市全部 6 座測站 W2 Baseline 對照總表（Matched Pairs）

| `station_id` | 站名 | Split | `1h` (`n` / Pers MAE / Seas MAE / Skill) | `3h` (`n` / Pers MAE / Seas MAE / Skill) | `6h` (`n` / Pers MAE / Seas MAE / Skill) |
|---|---|---|---|---|---|
| `28` | 豐原 | Validation | 3,336 / 2.608 / 5.997 / `-1.300` | 3,332 / 3.630 / 6.004 / `-0.654` | 3,327 / 4.532 / 6.010 / `-0.326` |
| `28` | 豐原 | Test | 3,417 / 2.347 / 5.083 / `-1.166` | 3,415 / 3.310 / 5.087 / `-0.537` | 3,412 / 4.039 / 5.090 / `-0.260` |
| `29` | 沙鹿 | Validation | 3,345 / 2.985 / 6.706 / `-1.246` | 3,345 / 4.122 / 6.706 / `-0.627` | 3,344 / 5.129 / 6.693 / `-0.305` |
| `29` | 沙鹿 | Test | 3,363 / 2.796 / 5.933 / `-1.122` | 3,361 / 3.918 / 5.935 / `-0.515` | 3,361 / 4.775 / 5.936 / `-0.243` |
| `30` | 大里 | Validation | 3,325 / 2.968 / 6.622 / `-1.231` | 3,319 / 4.139 / 6.620 / `-0.599` | 3,313 / 4.975 / 6.618 / `-0.330` |
| `30` | 大里 | Test | 3,256 / 2.851 / 5.508 / `-0.932` | 3,252 / 3.876 / 5.513 / `-0.422` | 3,246 / 4.517 / 5.504 / `-0.219` |
| `31` | 忠明 | Validation | 3,357 / 2.902 / 5.999 / `-1.067` | 3,354 / 3.878 / 6.009 / `-0.550` | 3,354 / 4.826 / 6.001 / `-0.243` |
| `31` | 忠明 | Test | 3,446 / 2.658 / 5.189 / `-0.952` | 3,444 / 3.564 / 5.193 / `-0.457` | 3,444 / 4.226 / 5.184 / `-0.227` |
| `32` | 西屯 | Validation | 3,367 / 3.007 / 6.658 / `-1.214` | 3,367 / 4.205 / 6.713 / `-0.597` | 3,367 / 5.230 / 6.711 / `-0.283` |
| `32` | 西屯 | Test | 3,298 / 2.765 / 5.232 / `-0.892` | 3,298 / 3.722 / 5.236 / `-0.407` | 3,297 / 4.443 / 5.245 / `-0.181` |
| `88` | 臺灣大道 | Validation | 1,098 / 2.617 / 4.825 / `-0.844` | 1,095 / 3.499 / 4.823 / `-0.378` | 1,092 / 4.275 / 4.818 / `-0.127` |
| `88` | 臺灣大道 | Test | 1,104 / 3.211 / 6.889 / `-1.145` | 1,103 / 4.387 / 6.879 / `-0.568` | 1,102 / 5.414 / 6.885 / `-0.272` |

### 觀察重點
1. 在所有 6 座測站與 1／3／6h 三種時距上，**Persistence 均明顯優於 24 小時 Seasonal Naive**（Seasonal Naive Skill 介於 `-1.300` 至 `-0.127`，依實驗誠實規範如實報告負 Skill）。
2. 隨著預測時距拉長（`1h → 3h → 6h`），短期自相關性減弱，Persistence MAE 穩定上升（例如西屯 Test：`2.765 → 3.722 → 4.443 μg/m³`），而 Seasonal Naive MAE 幾乎不隨 `h` 變化（`~5.24 μg/m³`），兩者差距收斂。這代表 **W3 ML 模型在 3h 與 6h 上較有空間透過滯後差分、移動統計與日內時間特徵擊敗 Persistence**。
3. 交通站臺灣大道（`88`）因歷史起始於 `2026-01-02`（僅涵蓋 11 個月），其 Validation 落在夏季低濃度期（`MAE=2.62..4.27`）而 Test 落在秋冬高濃度期（`MAE=3.21..5.41`），呈現顯著季節分佈偏移；W3 應優先以具備 ~2.7 年跨季資料的 5 座一般站（特別是西屯 `32`）為主實驗基準。

---

## 5. 可重現執行指令（Windows PowerShell）

```powershell
# 1. 安裝鎖定依賴並執行全部 32 項離線單元測試（W1 + 契約 + W2）
py -m pip install -c requirements.lock.txt -e .
py -m unittest discover -s tests -v

# 2. 開發模式（預設密封 Test，僅評分 Train/Validation；驗證版本化 Frozen Split Manifest）
py -m airguard.baselines --input data/raw/aqx_p_13_site32 --station-id 32 --on-duplicate dedup_identical --split-manifest experiments/w2_frozen_split_manifest_site32.json --output-dir experiments/outputs/w2_site32_dev

# 3. 驗證版本化 Frozen Split Manifest 並明示 --evaluate-test 解封重播西屯站 32 之 W2 Baseline（無需網路與 API Key）
py -m airguard.baselines --input data/raw/aqx_p_13_site32 --station-id 32 --on-duplicate dedup_identical --split-manifest experiments/w2_frozen_split_manifest_site32.json --evaluate-test --output-dir experiments/outputs/w2_site32

# 4. 驗證 6 站版本化 Frozen Split Manifest 並明示 --evaluate-test 重播臺中市 6 座測站 W2 回測
py -m airguard.baselines --input data/raw/aqx_p_13_site28 data/raw/aqx_p_13_site29 data/raw/aqx_p_13_site30 data/raw/aqx_p_13_site31 data/raw/aqx_p_13_site32 data/raw/aqx_p_13_site88 --on-duplicate dedup_identical --split-manifest experiments/w2_frozen_split_manifest_taichung6.json --evaluate-test --output-dir experiments/outputs/w2_taichung_all6
```

輸出檔案（均位於 `.gitignore` 排除路徑 `experiments/outputs/`）：
- `w2_baseline_report.json`：完整來源追蹤、切分邊界、各 split 與 rolling-origin 折數誤差、高濃度分層與 top-5 失敗案例。
- `w2_baseline_metrics.csv`：攤平後之分站×分 split×分時距指標表，供 W3 ML 模型直接對照。

---

## 6. 限制與後續 W3 待辦

1. **重建回測而非嚴格即時發布回測**：`AQX_P_13` 無歷史發布延遲時間戳，因此所有回測標示 `backtest_mode="reconstructed_from_observed_at"`。
2. **季節分佈差異**：西屯站 Validation 涵蓋冬末～初夏（`2026-01-31`～`2026-06-28`），Test 涵蓋盛夏～秋末（`2026-06-28`～`2026-11-23`），兩區段背景污染濃度與高濃度頻率不同。
3. **跨站快照日期差異**：西屯站 `32` 保留 W1 原始快照（截至 `2026-11-23`），其餘 5 站於 `2026-12-01` 補齊快照（截至 `2026-11-30`）；跨站比較時須留意 7 天視窗偏移。
4. **W3 範圍界線**：本階段不實作 Ridge／Random Forest／XGBoost、SHAP、Agent 或 Web；將於 PR 審核並合併後於 W3 另開 Issue 實作。
