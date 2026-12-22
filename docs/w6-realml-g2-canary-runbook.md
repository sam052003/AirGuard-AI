# AirGuard AI｜W6-RealML-G2 隔離 Vercel ML Canary 部署操作書與安全評估

**對應 Issue**：`#48`（W6-RealML-G2｜隔離 Vercel ML Canary 真實 18 模型推論、私有交付與實測；Parent `#40` 維持 OPEN／HOLD）  
**最後更新**：2026-12-22  
**目前階段**：**G2 Phase 2 實測已完成並通過驗收（獨立 Canary `prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`、Deployment `dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J` READY，18/18 非生產推論 PASS，Issue `#48` 驗收紀錄 `#issuecomment-7954554115`；Issue `#48` 是否關閉由 Owner 獨立確認；G3 雲端資料庫／排程與 G4 Production 切流仍未執行）**

> **嚴格誠實狀態總表（絕不將 G2 隔離實測冒充為 G3／G4 正式上線完成）**：
> - **G1｜真實 18 模型 Linux Python 3.12 ABI Parity**：**`passed`** — 2026-12-22 獨立私人倉庫實測（[Run `51063903844`](https://github.com/sam052003/airguard-w3-private-verify/actions/runs/51063903844)，`18/18`、`max_abs_diff_ug_m3=0.0`、`nvidia_cuda_mib=0.0`、冷載 `462.56 ms`、Peak RSS `217.43 MiB`）。
> - **G2｜隔離 Vercel ML Canary 實測**：**`accepted`（Phase 2 PASS）** — 獨立專案 `airguard-w3-ml-canary`（`prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`，Commit `83f7d23298b79d034dbc774735ace2af0726cc04`，Deployment `dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J` READY）：Build Log 最佳化前未壓縮 `244.11 MB`、Lambda Artifact `49,392,308 bytes`（`47.10 MiB`）（最終最佳化後未壓縮體積仍待獨立判定）、`cold_download_ms=885.59`、`cold_load_ms=2260.52`、`per_station_infer_ms_avg=11.789`、`peak_rss_mib=228.86`、`nvidia_cuda_mib=0.0`、18/18 非生產推論 PASS、匿名 `302` SSO 防護、未授權 `401`、Live `/forecast` 無 G3 資料誠實 `503`；既有 Production 前後端零異動。
> - **G3｜雲端 PostgreSQL ＋ 每小時 `AQX_P_432` Collector**：**`not_configured` / `disabled`**（詳見 [G3 操作書](w6-realml-g3-postgres-collector-runbook.md)，尚未建立資料庫、未啟用排程）。
> - **G4｜7-Case Live ML Smoke ＋ Production 切流**：**`not_run`**（`ml_live_verified=not_run`、`external_llm_verified=not_run`、`w3_test_split=sealed_not_evaluated`）。

---

## 1. 生產隔離保證與 Hobby 方案容量／成本預檢（Task A）

### 1.1 生產專案零更動界線

| Vercel Project（Team `team_CUfQ9qW8KQWHBigVq8RBHbxJ`, Hobby） | 角色 | G2 期間異動限制 |
|---|---|---|
| `prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn`（`air-guard-ai`） | 正式前端 Production | **零更動**（不改域名、不改 Env、不改流量、不觸發切流） |
| `prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`（`air-guard-ai-pm7m`） | 正式 Lite 後端 Production | **零更動**（根目錄 `pyproject.toml` 與 `vercel.json` 維持嚴格 Lite） |
| `air-guard-ai-v8rv`（既有雜項專案） | 非安全隔離專案 | **不假設可作為安全 Canary**，不複用其設定或憑證 |
| **`airguard-w3-ml-canary`（待 Phase 2 新建）** | **獨立一次性 G2 ML Canary** | 無自訂正式域名、強制 `X-Robots-Tag: noindex, nofollow`、啟用 Vercel Deployment Protection ＋ `X-AirGuard-Canary-Token`、僅設 Canary 專屬環境變數 |

### 1.2 Vercel Hobby Function 體積與計費限制誠實盤點

- **Function 未壓縮體積上限不確定性（必須實測，禁止以推估冒充通過）**：
  - Vercel 官方不同時期／Runtime 文件曾載明 **`250 MB`**（傳統 Serverless Lambda 上限）與 **`500 MB`**（新版 Python Runtime 標準上限）；實際上限依部署當下 Vercel Hobby Python 3.12 Builder 之建置判定與 Build Log 為準。
  - 先前 GitHub Actions Linux Py3.12 隔離 venv 實測 `[ml-cpu,postgres]` 為 `302.95 MiB`（本次 Canary 刻意**移除 `psycopg`**，不連資料庫），且 **18 個 `.joblib` 模型檔不打包進 Function 映像，改於冷啟動自私有儲存有界下載至 `/tmp`（12.57 MiB 壓縮／12.73 MiB 解壓）**。
  - **誠實判定**：即使不把模型打包進 Function，實際 Vercel Python Build Log 的未壓縮體積仍可能落在 `250–350 MB` 區間。**絕不可將推估值當成通過**；若實測遭 Vercel 判定 `LAMBDA_SIZE_EXCEEDED` 或超限，立即 **STOP 並記錄 `failed/blocked`**，評估改採獨立容器（如 Cloud Run）或精簡依賴，**絕不自行升級付費 Pro 方案或開啟付費 Beta**。
- **Hobby 計費與免費額度確認（建立前硬性條件）**：
  - 建立 `airguard-w3-ml-canary` 必須完全位於既有 Hobby 免費額度內（`$0 / 月`、不綁定新付費附加功能、不升級 Pro、不開啟 Vercel Large Functions 付費 Beta）。
  - 若建立專案或私有儲存時系統提示須升級方案、輸入信用卡或產生費用，**立即停止並向 Owner 回報**。

---

## 2. 私有模型交付方案比較（僅限隔離 Canary，不含 Windows Baseline）

> **核心原則**：Canary 僅需 `w3_taichung6_selected18.tar.gz`（18 檔 `.joblib` ＋ `bundle_manifest.json`，約 `12.57 MiB`），**完全不需要也不應傳輸 `windows_baseline_minimal.json`**；嚴禁放進公開 Git、公開 URL、Public Vercel Blob、公開 CI Artifacts／Caches／Logs 或前端 Bundle。

| 方案 | 程式設定值（`AIRGUARD_CANARY_MODEL_SOURCE`） | 運作方式與安全控制 | 費用與權限條件 | 取捨與適用階段 |
|---|---|---|---|---|
| **方案 1：G2 一次性受控私有 GitHub Release Asset** | `github_private_release` | 自既有 Private Repo `sam052003/airguard-w3-private-verify` 認證 API 下載 `w3_taichung6_selected18.tar.gz`（先驗 `repo.private === true`、拒絕公開倉、跨主機重導剝離 Token、有界 `<=50 MiB`） | **`$0`**（免建新雲端儲存）；需一張**短效、單倉唯讀（`contents: read`）Fine-grained PAT**，設 7 天到期並於 G2 實測後立即撤銷 | **建議用於 G2 一次性隔離實驗**：零新增服務、最小變數；**嚴禁當作永久線上模型來源**，且 G1 Release `w3-g1-parity-20261222` 仍須最遲於 **`2026-12-29`** 刪除 |
| **方案 2：Private Vercel Blob Store** | `vercel_private_blob` | 僅允許 `https://<store>.private.blob.vercel-storage.com/*.tar.gz`（程式明文拒絕 `*.public.blob.vercel-storage.com`），搭配唯讀 `AIRGUARD_CANARY_BLOB_READ_TOKEN` | 需新建 Private Vercel Blob Store，須先確認 Hobby 免費額度（Private Blob 可用性與容量／流量上限）、建立授權與權杖輪替策略 | 較適合未來正式上線（G4），但 **G2 不得在未取得 Owner 對 Store／費用／留存明確核准前自行建立** |

---

## 3. 隔離 Canary 程式架構與 Fail-Closed 安全契約（Task B）

本 PR 在公開倉庫新增以下完全獨立於根目錄 Lite 服務的模組（已通過 [`scripts/w6_realml_g2_canary_probe.py`](../scripts/w6_realml_g2_canary_probe.py) 與 [`tests/test_w6_realml_g2_canary.py`](../tests/test_w6_realml_g2_canary.py) 離線驗證）：

- **`src/airguard/canary_model_delivery.py`**：
  - `CanaryModelRuntime`：支援 `github_private_release`、`vercel_private_blob`、`local_dir`（測試用），預設 `disabled`（Fail-Closed）。
  - **載入前強制守門（`verify_canary_bundle_before_load()`）**：呼叫任何 `joblib.load()` 前強制核對 `nvidia_cuda_mib == 0.0`、`AIRGUARD_MODEL_MANIFEST_SHA256`、`AIRGUARD_MODEL_PARENT_MANIFEST_SHA256`、`AIRGUARD_MODEL_SPLIT_MANIFEST_SHA256`、`AIRGUARD_MODEL_VERSION`、42 維特徵順序、`test_excluded == true`、臺中 6 站 × `1/3/6h` ＝ 18 檔磁碟 SHA256 與零多餘 `.joblib`（暖啟動重用 `/tmp` 快取時亦重複檢核全檔 SHA256）。
  - **暫時性下載失敗有界重試與永久失敗隔離**：暫時性網路逾時／上游 5xx／暫時性認證失敗不會永久鎖死暖實例，改採**退避冷卻（15s → 30s → 60s）＋有界次數上限（預設 3 次）**防止請求濫用，每次重試皆完整重跑 SHA256 守門且絕不退回 Synthetic；任何 SHA 不符、缺站、CUDA、公開來源或封包竄改則立即永久 Fail-Closed，絕不重試。
  - **有界下載與安全解壓**：`_safe_fetch()` 強制完整安全參數契約（絕不降級略過 `max_bytes`／`allowed_hosts`）；下載上限 `50 MiB`、解壓單檔 `<=50 MiB`／總量 `<=100 MiB`／封鎖 `..`、symlink 與非 `.joblib` 檔案，零 Token／路徑／原始預測值外洩。
- **`canary/api/index.py` ＋ `canary/pyproject.toml` ＋ `canary/requirements.txt` ＋ `canary/vercel.json`**：
  - 完全獨立於根目錄 `pyproject.toml`（Lite 依賴零污染）與根目錄 `vercel.json`（Production 路由零改動）。
  - 強制存取中介層：未設 `AIRGUARD_CANARY_PROBE_TOKEN`（>= 24 字元）回 `HTTP 503`；未帶或錯帶 `X-AirGuard-Canary-Token` 回 `HTTP 401`；所有回應均帶 `Cache-Control: no-store` 與 `X-Robots-Tag: noindex, nofollow`。
  - `GET /api/v1/canary/health` 與 `POST /api/v1/canary/probe`：僅使用非生產確定性因果輸入實測 18 個真實模型載入與推論，回傳脫敏效能與契約摘要（`uses_non_production_synthetic_input=true`、`hourly_history_fresh_verified=false`、`ml_live_verified=false`、`raw_predictions_omitted_for_sanitization=true`）。
  - 標準 `POST /api/v1/forecast` (`mode=live`) 在未接入 G3 逐時資料庫前，**強制誠實回傳 `HTTP 503`**，嚴禁退回 Synthetic 冒充 Live。

---

## 4. Phase 2 實際隔離 Canary 部署與驗收手順（待本 PR Code Review 通過後執行）

> **執行門檻**：須在本 PR 完成 ChatGPT Code Review、合併至 `main`，且 Owner 確認下列事項後，始得建立獨立 Vercel Canary：
> 1. 確認 Hobby 帳號新建獨立專案 `airguard-w3-ml-canary` 維持 `$0` 免費額度。
> 2. 明確選擇方案 1（短效單倉唯讀 Fine-grained PAT，7 天內到期並撤銷）或方案 2（核准新建 Private Vercel Blob Store）。

### 4.1 可重現之獨立隔離 Staging 打包與上線前匯入驗證（零依賴上層工作區）

為確保獨立 Vercel Canary 專案在部署根目錄下能 100% 匯入 `airguard` 套件（絕不因缺少 `../src` 發生 `ModuleNotFoundError: airguard`），請先於已審查合併之 `main` Commit 執行確定性封裝與乾淨目錄匯入驗證（全程零 `.joblib`、零 `.env`、零私有資產進入封裝目錄）：

```powershell
# 1) 產出完全自包含之隔離 Canary 部署目錄（包含 api/index.py, vercel.json, pyproject.toml, requirements.txt, src/airguard/**）
py scripts/w6_realml_g2_canary_probe.py `
  --mode stage-canary `
  --output-dir experiments/outputs/g2_canary_stage

# 2) 於乾淨子行程驗證自包含匯入（強制確認 airguard 由 staging 目錄匯入，非原開發工作區）
py scripts/w6_realml_g2_canary_probe.py `
  --mode verify-staged-canary `
  --staged-dir experiments/outputs/g2_canary_stage
```

確認 `verify-staged-canary` 回傳 `"passed": true` 與 `"imported_from_staged": true` 後，僅針對該獨立 staging 目錄部署至獨立專案 `airguard-w3-ml-canary`（不更動公開 Repo 結構與既有 Production 專案）。

### 4.2 獨立部署環境變數（僅設於 `airguard-w3-ml-canary` Sensitive Env）

| 環境變數 | 設定值（絕不寫入公開 Repo 或前端） |
|---|---|
| `AIRGUARD_DATA_MODE` | `live` |
| `AIRGUARD_CANARY_MODEL_SOURCE` | `github_private_release`（方案 1）或 `vercel_private_blob`（方案 2） |
| `AIRGUARD_MODEL_VERSION` | `w3-v1-f25afb32-ffca6a0b` |
| `AIRGUARD_MODEL_MANIFEST_SHA256` | `15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa` |
| `AIRGUARD_MODEL_PARENT_MANIFEST_SHA256` | `c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced` |
| `AIRGUARD_MODEL_SPLIT_MANIFEST_SHA256` | `ffca6a0b446d7ea68298eef9f64c5fca0546f568ab92e47b5fdb368bb96c6b92` |
| `AIRGUARD_CANARY_PROBE_TOKEN` | 隨機 32+ 字元高熵密鑰（Vercel Sensitive Env） |
| `AIRGUARD_CANARY_GITHUB_PRIVATE_REPO` | `sam052003/airguard-w3-private-verify`（方案 1） |
| `AIRGUARD_CANARY_GITHUB_RELEASE_TAG` | `w3-g1-parity-20261222`（方案 1，僅供一次性實驗） |
| `AIRGUARD_CANARY_GITHUB_ASSET_NAME` | `w3_taichung6_selected18.tar.gz`（方案 1） |
| `AIRGUARD_CANARY_GITHUB_TOKEN` | 短效單倉唯讀 `contents: read` Fine-grained PAT（Vercel Sensitive Env） |

### 4.3 必收實測證據與驗收命令

```powershell
# 由 Owner／授權流程於 Phase 2 執行遠端脫敏驗證（Token 僅走環境變數）
py scripts/w6_realml_g2_canary_probe.py `
  --mode probe-remote-canary `
  --base-url https://<isolated-canary-preview-url> `
  --json-out experiments/outputs/g2_canary_probe_sanitized.json
```

Phase 2 必收並記錄於 Issue `#48` 的證據欄位（任一失敗即 Fail-Closed，不得標記 G2 Passed）：
- `project_id`、`deployment_id`、`commit_sha`（確認未碰觸 `prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn` 與 `prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`）
- Vercel Build Log 實測 `vercel_real_ml_function_size`（未壓縮 MB 與是否符合當下 Python runtime 限制）
- `cold_download_ms`、`cold_load_ms`、`per_station_infer_ms_avg`、`peak_rss_mib`、`maxDuration=30s` 餘裕
- `nvidia_cuda_mib == 0.0`、`verified_18_models_loaded == true`、`all_18_inferred_ok == true`、`is_synthetic_model == false`
- 負向實測：未授權 `HTTP 401`、Live `/api/v1/forecast` 誠實 `HTTP 503`（無 G3 逐時歷史不冒充即時、不回退 Synthetic）、無密鑰／路徑／原始預測值洩漏。

---

## 5. 停用、回滾與後續獨立授權點（Task C）

1. **一次性 Canary 停用與刪除（G2 實測完成後執行）**：
   - 撤銷方案 1 使用之短效單倉唯讀 Fine-grained PAT（或停用測試 Blob Token）。
   - 於 Vercel Dashboard 刪除或停用 `airguard-w3-ml-canary` 專案與其所有 Env／Deployment（既有 Production 前後端全程未受影響，**無須對 Production 執行回滾**）。
2. **G1 私有 Release 短期清理提醒（最遲 `2026-12-29`）**：
   - 刪除 `sam052003/airguard-w3-private-verify` 之 Release `w3-g1-parity-20261222`（含 `w3_taichung6_selected18.tar.gz`、`windows_baseline_minimal.json` 與 Git Tag）及 Workflow Run `51063903844` 日誌。
3. **後續獨立 Owner 授權點（Issue `#40` 維持 OPEN／HOLD）**：
   - **G3（雲端 PostgreSQL ＋ 逐時 `AQX_P_432` Collector）**：需 Owner 另行核准免費層 DB（如 Neon Free）、三角色最小權限與每小時收集排程，累積臺中六站 24h `>=6` 筆且延遲 `<=2h` 新鮮歷史。
   - **G4（永久私有模型儲存 ＋ 7-Case Live ML Smoke ＋ Production 切流）**：需 Owner 另行核准長期私有模型儲存、通過三套雲端 Smoke 後始得核准正式切流，全程維持 `w3_test_split=sealed_not_evaluated`。
