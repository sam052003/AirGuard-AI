# AirGuard AI｜W6c1 真實 W3 PM2.5 模型部署準備、資料鮮度架構與 W6c2 上線計畫

**對應 Issue**：`#30`（W6c1｜可信任 W3 六站模型封包、Live 新鮮觀測資料策略與離線推論驗收）  
**最後更新**：2026-12-21  
**目前階段**：**W6c1 部署前準備（本機模型預檢、離線因果融合契約、離線端到端測試與 W6c 驗收工具已完成；雲端 `ml_live_verified=not_run`，尚未於 Production 掛載正式模型或啟用持久化資料服務）**

> **誠實狀態聲明**：
> - **W6a Production Synthetic Demo**：已結案（[Run #48252207893](https://github.com/sam052003/AirGuard-AI/actions/runs/48252207893)，12/12 passed）。
> - **W6b2 Production Live MOENV**：已結案（[Live Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830) 6/6 passed、[Synthetic-only Run #48261195869](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869) 10/10 passed；`live_moenv_verified=passed`）。
> - **W6c1 真實 W3 六站模型準備**：本機工作區（Git-ignored `models/w3_taichung6/`）已實測通過 `scripts/w6c_model_preflight.py --verify-load`（54/54 `.joblib` SHA256 與 18/18 最佳模型全數吻合）。**但 GitHub 倉庫不含任何 `.joblib` 模型檔、Vercel 雲端尚未部署正式模型封包、亦尚未啟用持久化每小時 `AQX_P_432` 快照儲存**，因此雲端 **`ml_live_verified=not_run`**、**`external_llm_verified=not_run`**，且 **W3 Test 維持密封未評分**。

---

## 1. 驗證與阻擋狀態總覽表

| 項目 | 狀態 | 證據／說明 |
|---|---|---|
| `w6a_production_synthetic_demo` | **`passed`** | [Run #48252207893](https://github.com/sam052003/AirGuard-AI/actions/runs/48252207893) 12/12 passed；[Run #48261195869](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869) `synthetic_only` 10/10 passed |
| `w6b2_cloud_live_moenv_verified` | **`passed`** | [Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830) 6/6 passed（`AQX_P_07`/`432`/`13` 全數 verified；`AQX_P_13` 實測滯後 `17.42h`） |
| `w6c1_local_w3_bundle_preflight`（本機實測） | **`passed`（含 1 項跨平台 ABI 警示）** | 本機 `models/w3_taichung6/` 通過 `scripts/w6c_model_preflight.py --verify-load`：`w3-v1-f25afb32-ffca6a0b`、manifest SHA256 吻合、54/54 `.joblib` SHA256 通過、18/18 最佳模型齊全、`test_excluded=true`；**警示**：訓練環境為 Windows Python `3.14.3`，部署前須驗證 Linux Python `3.12` ABI |
| `w6c1_offline_e2e_and_fusion_ci` | **`passed`** | Python 106 項（含 `tests/test_w6c_ml_readiness.py` 15 項）、Vitest 22 項、Playwright 4 組、ESLint／TypeScript／Build 全數通過（CI 僅使用純合成測試模型 `station_id=999` 與 6 站合成精選 18 檔契約測試，絕不冒充臺中真實模型） |
| `w6c1_validation_freshness_gate_oof`（本機實測） | **`passed`（重建回測，非真實發布延遲）** | 以 6 站既有 Frozen Split Validation 進行 5 折無洩漏 OOF 評估（Test 密封），量化 `max_age<=2h, min_valid_24h>=6` 與缺 `lag_0h` 誤差衝擊（詳見第 4 節）；因無歷史發布時間戳，`production_expected_error_verified=false` |
| `w6c2_cloud_model_artifact_delivery` | **`blocked`** | 須專案負責人審核交付方案（第 2.3 節）並於 Linux Python 3.12 容器驗證 ABI／數值一致後，方可於 W6c2 執行 |
| `w6c2_live_hourly_persistence_feed` | **`blocked`** | 須專案負責人核准持久化逐時 `AQX_P_432` 快照儲存與每小時收集排程（第 3.3 節）；Serverless 行程記憶體無法跨實例持久保存 |
| `ml_live_verified`（Vercel 雲端） | **`not_run`** | 僅於 W6c2 正式上線並執行 `.github/workflows/w6c-live-ml-smoke.yml` 全數通過後始可更新 |
| `w3_test_split` | **`sealed_not_evaluated`** | 嚴格遵守研究治理規範，W6c1 全程未解封亦未評分 W3 Test |

---

## 2. 既有六站 W3 模型封包實測稽核（`models/w3_taichung6/`）

### 2.1 本機 Preflight 實測結果（2026-12-21）

已於本機工作區執行唯讀預檢工具 [`scripts/w6c_model_preflight.py`](../scripts/w6c_model_preflight.py)：

```powershell
py scripts/w6c_model_preflight.py `
  --bundle-dir models/w3_taichung6 `
  --split-manifest experiments/w2_frozen_split_manifest_taichung6.json `
  --expected-manifest-sha256 c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced `
  --expected-model-version w3-v1-f25afb32-ffca6a0b `
  --verify-load
```

| 稽核項目 | 實測結果 |
|---|---|
| 檔案存在性 | **存在**（Git-ignored `models/w3_taichung6/bundle_manifest.json` ＋ 54 個 `.joblib` 檔案） |
| 預檢總狀態 | **`ready`**（`verified_trusted_w3_bundle`；附 1 項跨平台 Python 次版本 ABI 警示） |
| 模型封包版本（`model_version`） | `w3-v1-f25afb32-ffca6a0b`（與 `docs/w3-ml-results.md` 完全一致） |
| `bundle_manifest.json` SHA256 | `c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced`（完全吻合） |
| Frozen Split Manifest SHA256 | `ffca6a0b446d7ea68298eef9f64c5fca0546f568ab92e47b5fdb368bb96c6b92`（與 `experiments/w2_frozen_split_manifest_taichung6.json` 完全吻合） |
| 封包／特徵 Schema | `w3.model_bundle.v1` ／ `w3.features.v1`（42 維嚴格因果特徵順序完全一致） |
| 訓練切分與 Test 密封證據 | 全數 **54/54** 模型皆為 `fit_window_role="train_plus_validation_excluding_test"`、`test_excluded=true` |
| 模型檔案完整性（SHA256） | **54/54** 個 `.joblib` 檔案 SHA256 全數吻合，且 `PM25ForecastService.load()` 成功載入 54 個管線 |
| 臺中 6 站 × 1/3/6h 最佳模型覆蓋 | **18/18** 齊全（XGBoost 10 組、Ridge 5 組、Random Forest 3 組） |
| 磁碟與解壓體積（全部 54 檔＋manifest） | 壓縮後 **`73.75 MiB`** ／ 估算解壓 **`235.49 MiB`** |
| 磁碟與解壓體積（**僅精選 18 組最佳模型＋manifest**） | 壓縮後 **`12.76 MiB`** ／ 估算解壓 **`41.00 MiB`**（體積縮小 **82.7%**！） |
| 訓練環境版本（`manifest.runtime_versions`） | Python **`3.14.3`**、`numpy==2.4.4`、`scipy==1.17.1`、`scikit-learn==1.7.2`、`joblib==1.5.3`、`xgboost==3.2.0` |

### 2.2 18 組測站×時距最佳模型與檔案大小明細

| 測站 | 1h 最佳模型（磁碟大小） | 3h 最佳模型（磁碟大小） | 6h 最佳模型（磁碟大小） |
|---|---|---|---|
| `28` 豐原 | `random_forest`（3,219.4 KiB） | `ridge`（2.3 KiB） | `ridge`（2.3 KiB） |
| `29` 沙鹿 | `xgboost`（92.6 KiB） | `xgboost`（58.3 KiB） | `xgboost`（41.4 KiB） |
| `30` 大里 | `xgboost`（94.1 KiB） | `xgboost`（258.4 KiB） | `random_forest`（3,219.4 KiB） |
| `31` 忠明 | `xgboost`（57.7 KiB） | `xgboost`（58.2 KiB） | `xgboost`（58.5 KiB） |
| `32` 西屯 | `xgboost`（90.9 KiB） | `xgboost`（54.7 KiB） | `random_forest`（5,700.6 KiB） |
| `88` 臺灣大道 | `ridge`（2.3 KiB） | `ridge`（2.3 KiB） | `ridge`（2.3 KiB） |

> **跨平台 ABI 關鍵發現**：
> 1. 雖然 `requirements.lock.txt` 已鎖定與 manifest 相同的 `numpy==2.4.4`、`scipy==1.17.1`、`scikit-learn==1.7.2`、`joblib==1.5.3`、`xgboost==3.2.0`，但原始封包於 **Windows 64-bit Python `3.14.3`** 序列化，而 Vercel Production 執行 **Linux x86_64 Python `3.12`**。
> 2. **W6c2 上線前必做**：必須於 Linux Python `3.12` 環境實測 `PM25ForecastService.load()` 與推論數值一致性（驗證無 pickle protocol／NumPy dtype／XGBoost 二進位不相容）；若出現版本不相容，應於 Linux Python `3.12` 依既有 `w2_frozen_split_manifest_taichung6.json` 與固定種子 `42` 重產受信任封包（**嚴格維持 Test 密封**），並更新鎖定 SHA256。

### 2.3 Vercel Runtime 資源限制、511.78 MB 實測修復與兩種受控模型交付方案

依據 `air-guard-ai-pm7m` 實際 Vercel Preview 建置紀錄（2026-12-21）：
- **先前記錄過期與實測超限根因**：2026-12-08 建置包為 `490.58 MB`；2026-12-21 於 PR #31 初版（Commit `6e38706`，Deployment `dpl_FG88pk8dTYmVyHHhgP7WVgfgzAdt`）實測因 PyPI `pyproject.toml` 寬鬆範圍解析更新，即使**尚未放入任何 `.joblib` 模型檔**，完整 ML＋Linux `nvidia-nccl-cu12`（`xgboost` 附帶約 `300+ MB` GPU 輪子）已膨脹至 **`511.78 MB`**，直接觸發 Vercel **`LAMBDA_SIZE_EXCEEDED`**（超過 `500 MB` 上限）。
- **W6c1 最小安全修復（解除 500 MB 阻擋並保留 W6b2 Lite 效能）**：
  - 依 `docs/w6-vercel-deployment.md` §4.2 備援策略，將 W3 ML 套件（`numpy`、`scipy`、`scikit-learn`、`joblib`、`xgboost`）移至 `pyproject.toml` 的 `[project.optional-dependencies].ml`，預設 `[project].dependencies` 僅保留核心 FastAPI／MOENV 執行期（`python-dotenv`、`fastapi`、`uvicorn`、`httpx`），並同步於 `vercel.json` 排除 `scripts/**`。於 PR #31 第二輪 Preview（`dpl_Eb4h7iPHW1ZCB8Eo3jgK3fcWWaPi`）已確認後端建置轉為 **`READY`**（`LAMBDA_SIZE_EXCEEDED` 已解除）；**誠實邊界**：本機量測核心套件（`18.30 MB`）與 Vercel 上傳之建置快取（`14.03 MB`）均不等同部署後 Serverless Function 實際總體積，W6c2 啟用 CPU-only ML 與模型前仍須實測完整 Linux Python 3.12 Function 體積低於 500 MB（下表 `~240–270 MB` 屬尚未實測之規劃估算）。
  - GitHub Actions CI（`python-ci.yml`、`web-ci.yml`）改採 `python -m pip install -c requirements.lock.txt -e ".[ml]"`，完整保留單一 `requirements.lock.txt` 與全部 W1–W6c1 106 項測試（`Live` `/forecast` 於未安裝 ML 套件時安全降級回傳 `503 ml_runtime_not_installed`，W6a Synthetic Demo 與 W6b2 Live MOENV 全部 7 項端點完全不受影響）。
- **精選 18 模型實作載入支援（已於 W6c1 補齊程式，非僅文件構想）**：
  - `src/airguard/ml.py` 已實作 `export_selected_model_bundle()`（從 54 檔封包匯出僅含 18 檔最佳模型之最小封包，標記 `bundle_scope="selected_best_only"` 與 `parent_bundle_manifest_sha256`，並產出新版鎖定 `bundle_manifest.json` SHA256），同時 `PM25ForecastService.load(..., selected_only=True, expected_manifest_sha256=...)` 與 `scripts/w6c_model_preflight.py --selected-only` 皆已支援直接驗簽載入 18 檔精簡封包（磁碟僅 **`12.76 MiB`**、估算解壓 **`41.00 MiB`**，缺少非選定 36 檔不阻擋，缺少或竄改任一選定檔必 fail-closed）。
  - `src/airguard/api/service.py` 支援透過環境變數 `AIRGUARD_MODEL_MANIFEST_SHA256` 與 `AIRGUARD_MODEL_LOAD_MODE=selected_only` 於啟動期鎖定核准之 Manifest SHA256；**W6c2 上線門檻**：Production 正式啟用模型封包前，必須強制改為未設定 `AIRGUARD_MODEL_MANIFEST_SHA256` 即 fail-closed（不可僅依未鎖定 Manifest 自述雜湊載入）。

| 評估構面 | 方案 A（推薦 MVP）：**Vercel CPU-only ML 執行期（`xgboost-cpu`）＋ 精選 18 模型私有 Artifact Store（SHA256 鎖定）** | 方案 B：**精選 18 模型獨立推論服務（Stateless Container）** |
|---|---|---|
| **如何符合 500 MB 限制** | W6c2 啟用 ML 時，以官方 CPU-only 輪子 `xgboost-cpu`（移除 Linux `nvidia-nccl-cu12` 約 `300+ MB` GPU 依賴）搭配 `numpy`/`scipy`/`scikit-learn`/`joblib` 與精選 18 檔（`12.76 MiB`），預估總體積約 **`~240–270 MB`**（低於 500 MB 上限，保留 >200 MB 餘裕）；未啟用前 Vercel 維持 `~20 MB` Lite 核心 | 將 FastAPI + 完整鎖定 ML + 18 模型封裝於獨立 Docker 容器（如 Cloud Run / Fly.io），不受 Vercel 500 MB Serverless 限制且鎖定 Linux Python 3.12 ABI |
| **交付方式與 Manifest SHA 轉換** | 負責人於本機或受控建置流程呼叫 `export_selected_model_bundle()` 產生 18 檔精簡封包（記錄原 54 檔 `parent_bundle_manifest_sha256` 與新 18 檔 `bundle_manifest_sha256`），放於私有 GitHub Release Asset 或私有 Vercel Blob；部署端以 `AIRGUARD_MODEL_MANIFEST_SHA256` 驗簽後始得 `PM25ForecastService.load(selected_only=True)` | 同等 `export_selected_model_bundle()` ＋ `AIRGUARD_MODEL_MANIFEST_SHA256` 驗簽流程 |
| **Git 倉庫影響** | **零二進位膨脹**（絕不提交 `.joblib` 進 Git） | 零 Git 膨脹 |
| **費用與授權** | 私有 GitHub Release 建置期下載為 **$0**；私有 Vercel Blob 位於 Hobby 免費額度內，須專案負責人核准建立權杖 | 需新開雲端容器帳號與計費綁定（超出現行雙 Vercel 專案範圍） |
| **安全性與回滾** | 無公開二進位 URL、未鎖定 SHA 必遭拒絕；回滾僅需移除 `AIRGUARD_MODEL_BUNDLE_DIR`／`AIRGUARD_MODEL_MANIFEST_SHA256` 並 Redeploy 即可退回 W6b2 503 安全降級 | 同等驗簽要求，回滾為切回原 Vercel 後端 |

> **W6c1 紀律**：本階段僅完成設計與預檢工具，**不建立任何私有儲存、不修改 Vercel Production 環境變數、不開放公開二進位連結**。

---

## 3. Live PM2.5 資料鮮度策略與因果融合架構（`w6c.hourly_fusion.v1`）

### 3.1 為何單靠 `AQX_P_13` 無法支援 Live 預測

- W6b2 正式雲端實測（[Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830)）證實：`AQX_P_13` 為環境部**每日批次更新**資料集，於下午 16:00 TST 查詢時最新觀測為前一日 23:00 TST（滯後 **`17.42 小時`**）。
- W3 推論安全門檻（`src/airguard/ml.py`）強制要求：
  1. 最新有效觀測距預測起點 **`<= 2 小時`**（`max_observation_age_hours = 2`）。
  2. 過去 24 小時內至少 **`>= 6 筆`** 有效逐時觀測（`min_valid_history_24h = 6`）。
  3. 缺值維持 `null` 絕不補 0、嚴禁使用未來觀測、嚴禁以 `official_aqi` 或 `pm25_moving_avg_ug_m3` 冒充逐時原始 PM2.5。
- 單次請求即時查詢 `AQX_P_432` 僅能得到 **1 筆**當小時觀測（不足 6 筆，且缺 `lag_1h..lag_16h`），絕不可將單一數值回填偽造成 24 小時歷史；同時 Vercel Serverless 行程記憶體不保證跨請求與多實例持久化。

### 3.2 多官方來源因果融合架構

```mermaid
flowchart LR
    P13["環境部 AQX_P_13\n每日批次逐時 PM2.5\n(權威優先序 1，官方 QC)"] --> FUSE["src/airguard/live_history.py\nfuse_hourly_pm25_observations()\n契約: w6c.hourly_fusion.v1"]
    P432["環境部 AQX_P_432\n每小時發布當小時 pm2.5\n(嚴禁 pm2.5_avg 與 aqi)"] -->|"W6c2 每小時持久化寫入\n(需負責人授權)"| STORE["受控持久化逐時快照表\n(近 168h 滾動視窗\n保留 observed/published/retrieved/available)"]
    STORE -->|"權威優先序 3\n(含 available_at_utc)"| FUSE
    P488["選配：環境部 AQX_P_488\n歷史逐時對照 pm2.5\n(權威優先序 2)"] -.-> FUSE
    FUSE -->|"嚴格過濾:\nobserved <= origin\navailable <= as_of\n衝突標記 invalid"| ML["PM25ForecastService.predict()\n42 維 w3.features.v1\nmax_age<=2h, min_valid_24h>=6"]
    ML -->|"通過新鮮度"| OK["POST /api/v1/forecast (200)\n+ /activity/estimate\n+ Rule-only Agent"]
    ML -->|"過期／稀疏／衝突"| DEG["HTTP 503 unavailable\n(stale_observations /\ninsufficient_recent_history)"]
```

### 3.3 逐列資料契約、去重優先序與衝突規則（已實作於 `src/airguard/live_history.py`）

- **每列必備欄位**：`station_id`、`pollutant="PM2.5"`、`unit="μg/m³"`、`averaging_window="hourly"`、`observed_at_utc`（含時區整點 UTC）、`published_at_utc`（若有）、`retrieved_at_utc`（含時區 UTC）、`available_at_utc`（保守取 `max(published_at_utc, retrieved_at_utc)`）、`source_id ∈ {AQX_P_13, AQX_P_488, AQX_P_432}`、`quality_flag ∈ {ok, missing, invalid}`、`value_ug_m3`（`missing`/`invalid` 必為 `null`）、`fusion_version="w6c.hourly_fusion.v1"`。
- **反洩漏雙時間邊界（Fail-closed）**：
  - 強制 `observed_at_utc <= origin_at_utc` 且 `observed_at_utc <= as_of_utc`。
  - 強制 `published_at_utc >= observed_at_utc`、`retrieved_at_utc >= observed_at_utc`，且呼叫端若傳入 `available_at_utc`，必須滿足 **`available_at_utc >= max(observed_at_utc, published_at_utc, retrieved_at_utc)`**；任何相互矛盾的時間戳立即 **fail-closed** 回傳 `status="unavailable"`（`contradictory_availability_timestamp`／`contradictory_provenance_timestamp`），防止以偽造 `available_at_utc` 繞過 as-of 洩漏防線。
  - 任何 `available_at_utc`、`published_at_utc` 或 `retrieved_at_utc` 晚於 `as_of_utc` 的紀錄一律物理排除。
- **重疊時槽決定性規則（完整 3×3 `ok`/`missing`/`invalid` 組合、與輸入順序無關、零 `assert`）**：
  1. **優先序**：`AQX_P_13`（1）＞ `AQX_P_488`（2）＞ `AQX_P_432`（3）。
  2. **高權威 QC `invalid` 不可推翻**：若高權威來源（如 `AQX_P_13`）將該時槽標記為 `invalid`，無論低權威來源為 `ok`/`missing`/`invalid` 一律維持 `invalid`／`null` 並記入 `conflict_log`。
  3. **低權威 `invalid` 不得崩潰或覆蓋高權威 `ok`**：若高權威來源為 `ok` 而低權威快照為 `invalid`，安全保留高權威 `ok` 並將異常記錄於 `conflict_log`（`low_authority_invalid_ignored_for_authoritative_ok`）；若高權威為 `missing` 而低權威為 `invalid`，保留較嚴格之 `invalid`／`null`。
  4. **同優先序 `ok` vs `invalid`**：一律 fail-closed 標記為 `invalid`／`null`（`conflict_same_priority_invalid_vs_ok`）。
  5. **一致去重與顯著衝突**：兩來源 `ok` 差值 `<= 0.1 μg/m³` 保留高權威來源；差值 `> 0.1 μg/m³` 預設採 `flag_invalid`（`invalid`／`null`）並留存 `conflict_log`。

### 3.4 W6c2 持久化儲存候選評估（本階段未啟用，須負責人授權）

- **為何不可用 Serverless 記憶體**：Vercel Fluid Compute 具多實例水平擴展與閒置回收，記憶體快取在冷啟動或跨實例間會遺失，無法穩定維持過去 24–168 小時逐時序列。
- **低成本受控候選方案（僅供 W6c2 決策，W6c1 零啟用）**：
  - **候選 1（推薦）**：單一受控免費層關聯／KV 儲存（如 Supabase Postgres Free Tier 或 Neon Postgres Free Tier，僅存臺中 6 站近 168h 逐時快照，共 `6 × 168 = 1,008` 列／約 `< 1 MB`）＋ 單一受控每小時收集排程（例如 GitHub Actions 獨立收集工作流或 Vercel Cron 每小時 1 次查詢 `AQX_P_432` 共 1 次 API 請求寫入 6 站，每天僅 24 次 MOENV API 呼叫，遠低於限額）。
  - **限制與治理**：須專案負責人明示授權建立資料庫與寫入憑證；若收集排程中斷超過 2 小時，融合管線自然觸發 `stale_observations` 並由 `/forecast` 安全降級回傳 `HTTP 503`（絕不偽造數值）。
  - **回滾**：停用收集排程並移除讀取環境變數即可立即退回僅 `AQX_P_13` 安全降級狀態。

---

## 4. 線上新鮮度門檻對 Validation MAE 與覆蓋率之實測影響（Test 嚴格密封）

為彌補 `docs/w3-ml-results.md` §6.3 所揭露之門檻差異（W3 Validation 採 `min_valid_history_24h=1`、線上推論採 `max_observation_age_hours=2` 且 `min_valid_history_24h=6`），已於本機以既有 6 站 `data/raw/aqx_p_13_site{28..32,88}` 與 `experiments/w2_frozen_split_manifest_taichung6.json` 執行**無洩漏 5 折擴張前向 OOF 重評**（僅使用既有選定超參數、嚴格於各折訓練窗重擬合，**絕不使用 `train+val` 重擬合封包做樣本內評分，亦未接觸 Test**）：

| 測站 | 時距 | 最佳模型 | W3 基準（`min1`）MAE / 覆蓋率 | 線上門檻（`<=2h, >=6`）MAE / 覆蓋率 | 被線上門檻拒算筆數 | 缺 `lag_0h` 延遲 1–2h 子集（`n` / MAE） | 僅日更 `AQX_P_13`（`<=2h`）理論覆蓋率 |
|---|---|---|---:|---:|---:|---:|---:|
| `28` 豐原 | 1h | `random_forest` | 2.5285 / 99.91% | 2.5282 / 99.42% | 17 | `n=16` / **4.3337** | **4.20%** |
| `28` 豐原 | 3h | `ridge` | 3.3865 / 99.91% | 3.3680 / 99.13% | 27 | `n=16` / **5.1148** | **4.20%** |
| `28` 豐原 | 6h | `ridge` | 4.0637 / 99.91% | 4.0336 / 98.78% | 39 | `n=19` / 4.5524 | **4.20%** |
| `29` 沙鹿 | 1h | `xgboost` | 2.8533 / 99.91% | 2.8507 / 99.48% | 15 | `n=20` / **4.9759** | **4.19%** |
| `29` 沙鹿 | 3h | `xgboost` | 3.8202 / 99.91% | 3.8030 / 99.31% | 21 | `n=21` / 3.3782 | **4.19%** |
| `29` 沙鹿 | 6h | `xgboost` | 4.5117 / 99.91% | 4.4935 / 99.08% | 29 | `n=21` / 4.6917 | **4.19%** |
| `30` 大里 | 1h | `xgboost` | 2.8288 / 99.91% | 2.8313 / 99.42% | 17 | `n=19` / **4.2086** | **4.20%** |
| `30` 大里 | 3h | `xgboost` | 3.7356 / 99.91% | 3.7228 / 99.13% | 27 | `n=21` / **5.9179** | **4.20%** |
| `30` 大里 | 6h | `random_forest` | 4.4446 / 99.91% | 4.4225 / 98.78% | 39 | `n=24` / 4.8095 | **4.20%** |
| `31` 忠明 | 1h | `xgboost` | 2.7057 / 99.91% | 2.7022 / 99.48% | 15 | `n=18` / 3.1843 | **4.19%** |
| `31` 忠明 | 3h | `xgboost` | 3.4752 / 99.91% | 3.4661 / 99.31% | 21 | `n=20` / 3.1106 | **4.19%** |
| `31` 忠明 | 6h | `xgboost` | 4.1374 / 99.91% | 4.1064 / 99.05% | 30 | `n=20` / 3.8913 | **4.19%** |
| `32` 西屯 | 1h | `xgboost` | 2.9099 / 99.94% | 2.9073 / 99.65% | 10 | `n=25` / **11.1948** | **4.18%** |
| `32` 西屯 | 3h | `xgboost` | 3.8583 / 99.94% | 3.8481 / 99.54% | 14 | `n=25` / 4.2996 | **4.16%** |
| `32` 西屯 | 6h | `random_forest` | 4.6873 / 99.94% | 4.6655 / 99.37% | 20 | `n=25` / 4.3291 | **4.18%** |
| `88` 臺灣大道 | 1h | `ridge` | 2.4521 / 99.91% | 2.4509 / 99.39% | 6 | `n=8` / 2.0500 | **4.26%** |
| `88` 臺灣大道 | 3h | `ridge` | 3.1584 / 99.74% | 3.1635 / 99.04% | 8 | `n=9` / 2.0576 | **4.17%** |
| `88` 臺灣大道 | 6h | `ridge` | 3.6521 / 99.74% | 3.6689 / 98.52% | 14 | `n=9` / 3.7438 | **4.26%** |

**三項關鍵實證結論與誠實邊界**：
1. **具連續逐時觀測時**：套用線上保守門檻（`<=2h, >=6`）僅減少約 `0.3%–1.2%` 覆蓋率（維持 `98.52%–99.65%`），整體 MAE 幾乎不變或微幅改善（變化 `±0.03 μg/m³` 內）。
2. **缺少 `lag_0h`（延遲 1–2h）誤差顯著放大**：以 1h 預測最明顯（西屯 `32` MAE 由 `2.91` 跳升至 **`11.19 μg/m³`**、沙鹿 `2.85 → 4.98`、豐原 `2.53 → 4.33`、大里 `2.83 → 4.21`），實證 `PM25ForecastService` 對缺 `lag_0h` 情境回傳 `partial` ＋ `freshness_warning` 不可或缺。
3. **單靠日更 `AQX_P_13` 覆蓋率崩跌至 ~4.2%**：即使樂觀假設前一日 23:00 TST 資料於隔日 01:00 TST 即上架，全日僅約 1 小時滿足 `max_age<=2h`（日間全為 `0%`），量化證明 W6c2 必須具備持久化每小時 `AQX_P_432` 快照管線。
4. **反洩漏誠實限制**：本表係基於 `AQX_P_13` 重建時間軸（`availability_evidence = "reconstructed_from_observed_at_not_true_publication_delay"`），**不代表真實 `AQX_P_432` 發布延遲下之線上預期誤差**（`production_expected_error_verified = false`）；真實線上誤差須於 W6c2 上線後以真實 `as_of` 快照前瞻記錄評估。

---

## 5. W6a／W6b／W6c 驗收分流與 W6c2 上線／回滾程序

### 5.1 雲端驗收 Profile 分流（避免假回歸）

| 工作流／腳本 | Profile | 適用階段 | 行為與退出碼 |
|---|---|---|---|
| `scripts/w6a_cloud_smoke.py` + `w6a-cloud-smoke.yml` | `synthetic_only` | **W6b2 與 W6c2 後常態回歸** | 10 項 Synthetic Demo 驗收，始終可重跑不誤報 |
| `scripts/w6b_live_moenv_smoke.py` + `w6b-live-moenv-smoke.yml` | `w6b_no_model`（預設） | 歷史無模型階段（W6b2） | 6 案例（含無模型 `forecast`/`activity` 必回 503 守衛） |
| `scripts/w6b_live_moenv_smoke.py` + `w6b-live-moenv-smoke.yml` | **`moenv_only`**（W6c1 新增） | **W6c2 部署正式模型後** | 4 案例（僅驗 `LIVE_HEALTH`＋`AQX_P_07`/`432`/`13`），避免 `model_bundle_ready=true` 造成 W6b 假失敗 |
| **`scripts/w6c_live_ml_smoke.py` + `.github/workflows/w6c-live-ml-smoke.yml`**（W6c1 新增） | 專用 Live ML 7 案例 | **W6c2 正式啟用模型與新鮮資料後手動觸發** | 零金鑰、`workflow_dispatch` 專屬；**強制要求負責人鎖定 `--expected-model-version`**（未提供一律回 `blocked` exit 2，絕不憑版本不含 `synthetic` 判定通過），可選配 `--expected-station-series-sha256` 鎖定目標測站之 `canonical_series_sha256`（比對 `forecast.dataset_version`，明確區隔於全域 `split_manifest_sha256`），強制核對 1/3/6h 與 Agent 預測具備有限非負離線 Validation MAE（`error_reference.mae_ug_m3`，明確標示非預測信賴區間），並跨 `/forecast`、`/activity/estimate`、`/agent/query` 一致核對模型版本、測站 ID、官方來源與 Live Header；優先序 `failed(1) > blocked(2) > degraded(3) > passed(0)` |

> **三種 SHA256 身分清楚分工（避免誤比不同雜湊）**：
> 1. **`bundle_manifest.json` SHA256**：模型封包根信任雜湊，由 `scripts/w6c_model_preflight.py --expected-manifest-sha256` 與後端 `AIRGUARD_MODEL_MANIFEST_SHA256` 驗簽。
> 2. **`split_manifest_sha256`**：全域 Frozen Split Manifest SHA256（如 `ffca6a0b...`），由 `w6c_model_preflight.py --split-manifest` 核對。
> 3. **`stations[sid].canonical_series_sha256`**：單一測站標準化訓練序列 SHA256，由 `PM25ForecastService.predict()` 輸出於 `forecast[*].dataset_version`（可由 `w6c_model_preflight.py` 之 `station_canonical_series_sha256` 查得），供 `w6c_live_ml_smoke.py --expected-station-series-sha256` 核對。

### 5.2 W6c2 正式上線前置條件（目前尚缺／待負責人核准項目）

1. **Linux Python 3.12 ABI 實測或同版重產**：於 Linux Python 3.12 容器驗證 `models/w3_taichung6/` 精選 18 模型 `joblib.load()` 與數值一致（若不相容則依原 Frozen Split 重產並更新 SHA256，維持 Test 密封）。
2. **核准模型資產受控交付通道**：選定方案 A（私有 GitHub Release / 私有 Vercel Blob + 鎖定 SHA256 驗簽）並由負責人配置權杖，絕不開啟公開二進位下載或提交 `.joblib` 進 Git。
3. **核准持久化每小時 `AQX_P_432` 快照儲存與收集排程**：建立低成本受控儲存（存臺中 6 站近 168h 逐時 `observed_pm25_ug_m3`，嚴格套用 `w6c.hourly_fusion.v1`）並接線至 `LiveW1W3ToolProvider`。
4. **上線後手動執行三套雲端驗收**：依序觸發 `w6c-live-ml-smoke.yml`（確認 `ml_live_verified=true`）、`w6b-live-moenv-smoke.yml`（`profile=moenv_only`）與 `w6a-cloud-smoke.yml`（`profile=synthetic_only`）。

### 5.3 緊急回滾方案（W6c2 專用）

- 若 W6c2 模型推論出現異常、冷啟動逾時或資料融合故障：
  1. 於後端 `air-guard-ai-pm7m` 移除 `AIRGUARD_MODEL_BUNDLE_DIR`（及選用持久化連線變數）並立即 **Redeploy**（或執行 **Instant Rollback** 回至 W6b2 Deployment）。
  2. 系統立即恢復 W6b2 狀態：`AIRGUARD_DATA_MODE=synthetic_demo` 不受影響、Live MOENV（`AQX_P_07`/`432`/`13`）持續正常運作、Live `/forecast` 與 `/activity/estimate` 誠實安全降級回傳 `HTTP 503 unavailable`、`coverage_ratio=0.0`。
