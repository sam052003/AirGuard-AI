# AirGuard AI｜W6c2b2a 真實 W3 模型相容性解阻與隔離 ML Canary Release Gates

**對應 Issue**：`#36`（W6c2b2a）、`#45`（G1）、`#48`（G2）、`#50`（G3；Parent `#40` 維持 OPEN／HOLD）  
**最後更新**：2026-12-22  
**目前階段**：**G1 已實測 PASS（Private Run `51063903844`）；G2 隔離 Vercel 真實 18 模型 Canary 已實測通過（`prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`、`dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J` READY，18/18 非生產推論 PASS，詳見 Issue `#48` 驗收紀錄；最終最佳化後未壓縮體積仍待獨立判定）；G3 進入 `G3_IMPLEMENTATION_PREPARED`（`cloud_postgres=not_configured`、`hourly_collector_schedule=disabled`，詳見 [G3 操作書](w6-realml-g3-postgres-collector-runbook.md)）；G4 `ml_live_verified=not_run`；W3 Test 持續密封**

> **嚴格授權與誠實邊界**：
> - 本階段**未執行**任何需管理員權限之 OS 變更（未執行 `wsl --install`、未安裝 Docker／Podman）、**未上傳**任何 `.joblib`／原始資料／金鑰至 GitHub 或雲端、**未建立**任何雲端資料庫或付費服務、**未修改**任何 Vercel Production／Preview 設定或 Secrets、**未啟用**任何 Cron／Schedule、**未重訓**模型且**未解封** W3 Test。
> - **離線合成與契約測試 PASS 絕不代表真實 W3 Linux ABI 通過，隔離 venv 302.95 MiB 亦絕不代表 Vercel 實際 500 MB 部署體積已通過**。正式上線須於另立之 **W6c2b2b** 階段取得專案負責人逐項書面授權後執行。

---

## 1. W6c2b2b 正式上線前七項 Owner Approval Gate 總表

| Gate 編號 | Gate 名稱 | 目前狀態 | 證據來源與實測摘要 | 風險與解阻條件 |
|---|---|---|---|---|
| **Gate 1** | **真實 W3 18 檔 Linux x86_64 Python 3.12 ABI Parity** | **`passed`（2026-12-22 實測通過，Issue `#45`）** | 依 [私有驗證操作書](real-w3-private-validation-runbook.md) 與工作流範本 [`docs/templates/real-w3-private-verify.workflow.yml.example`](templates/real-w3-private-verify.workflow.yml.example)，經 Owner 書面核准於獨立私有倉庫完成實測（[Private Run `51063903844`](https://github.com/sam052003/airguard-w3-private-verify/actions/runs/51063903844)，公開倉鎖定已審查 `main` SHA `9a737257440cb63f5206b7e05829a820c17d5aca`）：`Linux x86_64 Python 3.12.16`、`xgboost-cpu==3.2.0`（`nvidia_cuda_mib=0.0`）、真實 18/18 檔（6 站 × 1/3/6h、42 特徵、`is_synthetic_bundle=false`、原生 Windows Py3.14.3 基線），`max_abs_diff_ug_m3=0.0`、`max_rel_diff=0.0`、冷載 `462.56 ms`、單站平均推論 `45.071 ms`、Peak RSS `217.43 MiB`（**註：此為 GitHub Runner 度量，非 Vercel Canary 實測**） | G1 跨平台 ABI 已解阻；短期 G1 Private Release `w3-g1-parity-20261222` 最遲須於 `2026-12-29` 手動刪除，不得當作永久正式模型來源 |
| **Gate 2** | **私有模型資產交付方案與 Owner SHA 鎖定** | **`accepted`（G2 一次性隔離 Canary 已實測，永久正式儲存待 G4 另核）** | 已於獨立 Canary `airguard-w3-ml-canary`（`prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`，Commit `83f7d23298b79d034dbc774735ace2af0726cc04`）透過 `github_private_release` 完成載入前雙重 SHA＋18 檔 SHA＋42 特徵＋0 CUDA 守門實測（`cold_download_ms=885.59`、`cold_load_ms=2260.52`）；詳見 [G2 Canary 操作書](w6-realml-g2-canary-runbook.md) 與 [Issue `#48` 驗收紀錄](https://github.com/sam052003/AirGuard-AI/issues/48#issuecomment-7954554115) | 短期 G1 Release `w3-g1-parity-20261222` 須先撤銷 Canary PAT 再最遲於 `2026-12-29` 刪除，絕不可作為永久正式模型來源；G4 長期儲存（如 Private Vercel Blob）須待 Owner 另行核准 |
| **Gate 3** | **隔離 ML Canary 實際 Function 打包體積、冷啟動與 RAM** | **`accepted`（G2 Phase 2 實測通過；Issue `#48` 關閉由 Owner 獨立確認）** | 獨立 Vercel Canary `airguard-w3-ml-canary` 部署 `dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J`（https://airguard-w3-ml-canary-96u5u77eo-cwa-weather-project.vercel.app）`READY`（Python 3.12，`iad1`，`memorySize: 2048 MB`，`timeout: 30s`，SSO Protection `all`）：Build Log 最佳化前未壓縮 **`244.11 MB`**、部署後 Lambda Artifact **`49,392,308 bytes`（`47.10 MiB`）**（註：最終最佳化後未壓縮體積仍待獨立判定）；18/18 非生產推論 `PASS`（`per_station_infer_ms_avg=11.789 ms`、`peak_rss_mib=228.86 MiB`、`nvidia_cuda_mib=0.0`）、未授權 `401`、Live `/forecast` 無 G3 資料誠實 `503`；既有 Production 前後端零異動 | G2 成功**不等同** G3／G4 完成；Live `/forecast` 在接通 G3 逐時資料庫與 42 維新鮮歷史前維持誠實 `503` |
| **Gate 4** | **雲端 PostgreSQL 選型、最小權限角色、TLS 與連線池** | **`not_configured`（G3 Phase 1 準備完成；CI 契約 `passed`）** | `docs/sql/w6c2b_postgres_least_privilege.sql`、[`docs/w6-realml-g3-postgres-collector-runbook.md`](w6-realml-g3-postgres-collector-runbook.md) 與 GitHub Actions 暫時性 PostgreSQL 16 `[ml-cpu,postgres]` 實測通過：三角色隔離（`migrator`／`collector`／`api_reader`）、並行 `pg_advisory_xact_lock`、SQLite 100% 一致、169 槽回看與 42 維特徵就緒檢核皆已驗證；**尚未建立實體 Neon 雲端資料庫** | 須負責人核准建立 Neon Free（`$0/月`，100 CU-hours／1 GB／5 GB），依操作書採 `collector` Direct TLS 與 `api_reader` Pooled TLS 分離，並於真實 Neon 完成三角色與並行異值實測 |
| **Gate 5** | **每小時 `AQX_P_432` 收集排程、42 維特徵就緒與有界 Retention** | **`disabled`（G3 Phase 1 準備完成；離線契約 `passed`）** | `docs/templates/w6c2b2-hourly-collector.workflow.yml.example`（停用模板，非 `.github/workflows/`）與 `scripts/w6c2b_hourly_collector.py` 已補齊 `--mode verify-readiness` 與 `--mode verify-42-features`（驗證 6 站 169 槽組裝 42 維因果特徵、無 forward-fill／無補 0、區分 `blocked_warmup`／`ready_with_missing_long_lags`／`ready_full_lags`、`168h`/`30d` 有界清理） | 未啟用排程前無連續 6–24h 真實逐時歷史；須負責人核准先執行單次手動寫入驗證 `blocked_warmup`，再獨立核准啟用 `:20 UTC` 排程（維持 GitHub Actions `$0` 預算） |
| **Gate 6** | **雲端 7-Case Live ML Smoke ＋ W6a／W6b 回歸** | **`not_run`** | 既有手動工作流 `w6c-live-ml-smoke.yml`（鎖定模型版本、測站 `canonical_series_sha256` 與有限非負離線 Validation MAE）、`w6b-live-moenv-smoke.yml`（`moenv_only`）與 `w6a-cloud-smoke.yml`（`synthetic_only`）已就緒 | 僅於隔離 Canary 與正式環境依序通過三套手動雲端 Smoke 後，始可將 `ml_live_verified` 更新為 `passed` |
| **Gate 7** | **Production 切流與可實測 RTO 回滾演練（兼 W3 Test 密封）** | **`not_run`（Test `sealed_not_evaluated`）** | 回滾程序與實際 RTO 拆解見 §5（預估 **5–15 分鐘**，不假設 60 秒瞬間完成）；W3 Test 全程未觸碰、未解封 | 須負責人核准切流視窗與異常判定門檻，保留 W3 Test 密封至最終期末報告獨立評分 |

---

## 2. 真實 W3 18 模型本機 Linux Python 3.12 Parity 探測結果與解阻步驟（Task 1）

### 2.1 本機環境唯讀探測結果（2026-12-22）

於本機 Windows 11（Python `3.14.3`）執行唯讀偵測，結果如下（無修改系統設定、無提權）：
- `docker`：**未安裝**（`binary_not_found`）
- `podman`：**未安裝**（`binary_not_found`）
- `wsl --list --verbose`（UTF-16LE）：回傳退出碼 `1`（「未安裝 Windows 子系統 Linux 版」，`no_wsl_distro_installed`）
- 本機模型資產核對：`models/w3_taichung6/bundle_manifest.json` 存在且完整（原始 54 檔 SHA `c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced`、精選 18 檔 SHA `15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa`、`w3-v1-f25afb32-ffca6a0b`、`w3.features.v1` 42 維特徵、Frozen Split SHA `ffca6a0b446d7ea68298eef9f64c5fca0546f568ab92e47b5fdb368bb96c6b92`、`test_excluded=true`）。
- **結論**：`real_w3_linux_py312_abi_parity` 誠實維持 **`blocked`**。

### 2.2 免安裝本機 WSL2／Docker 策略與受控 Linux 驗證指令

> **2026-12-22 更新（Issue #38 W6c2b2b-Prep）**：專案負責人明確選擇**不在本機 Windows 安裝 WSL2、Docker 或 Podman**。WSL2／Docker **不是**必要本機先決條件：程式介面、CPU-only 輪子、來源 SHA 交叉核對與例外脫敏已改由 GitHub Actions `ubuntu-latest` Python 3.12 使用公開合成 Fixture 持續驗證（`--mode ci-synthetic-parity --require-linux-py312`）；詳見 [docs/w6c2b2b-no-install-roadmap.md](w6c2b2b-no-install-roadmap.md)。然而，在未取得負責人獨立私有模型傳輸授權前，真實 18 檔 `.joblib` 不可上傳至 GitHub-hosted Runner，故真實 ABI Gate 維持 `blocked`。以下僅保留供未來經授權之受控 Linux 環境（或負責人日後自願使用容器）參考的指令：

本 PR 新增可重現且自動過濾絕對路徑與密鑰之一鍵包裝工具 [`scripts/w6c2b2a_real_w3_local_parity.py`](../scripts/w6c2b2a_real_w3_local_parity.py)、[`scripts/w6c2b2a_real_w3_local_parity.ps1`](../scripts/w6c2b2a_real_w3_local_parity.ps1) 與 [`scripts/w6c2b2a_real_w3_local_parity.sh`](../scripts/w6c2b2a_real_w3_local_parity.sh)：

```powershell
# 【步驟 0 — 須由負責人以系統管理員身分自行擇一安裝，代理程式絕不自動執行】
# 選項 A（Microsoft 官方 WSL2）：wsl --install -d Ubuntu-24.04（安裝後重新開機並設定 Linux 帳號）
# 選項 B（Docker Desktop）：安裝並啟動 Docker Desktop（Linux containers 模式）

# 【步驟 1 — 執行本機 Windows → Linux 統一包裝（先於 Windows 核對雙重 SHA 匯出基線，再依 probe available_backends 唯讀掛載 Linux 3.12 驗證並輸出脫敏報告，絕不上傳 .joblib）】
.\scripts\w6c2b2a_real_w3_local_parity.ps1

# 若僅安裝 WSL2（或 Docker Daemon 未啟動），.ps1 會完成步驟 1（Windows 基線匯出）後印出手動兩步驟 WSL2 驗證指令：
# bash scripts/w6c2b2a_real_w3_local_parity.sh \
#   models/w3_taichung6_selected18 \
#   experiments/outputs/w6c2b2a_win_baseline_local_only.json \
#   c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced \
#   15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa \
#   w3-v1-f25afb32-ffca6a0b > experiments/outputs/w6c2b2a_linux_py312_parity_sanitized.json
```

- **嚴格跨平台驗證規則**：`verify-linux` 模式強制要求外部提供 `runtime.system == "Windows"` 之基線 JSON（缺基線回 `blocked`、傳入 Linux 自產基線必 `failed`，杜絕 Linux 自我比對）；同時強制核對雙重外部 SHA256（source ＋ selected）、模型版號、臺中 6 站（`28, 29, 30, 31, 32, 88`）× `1/3/6h` ＝ 18 組、`abs_tol <= 1e-4 μg/m³`、`rel_tol <= 1e-4` 與實測 Linux `nvidia-* == 0.00 MiB`；所有路徑（Docker／WSL2／原生 Linux）皆統一經由 `sanitize_parity_report()` 剔除未脫敏逐筆預測值與絕對路徑。
- 失敗處理：若跨次版本（3.14 → 3.12）反序列化或數值誤差超限，**禁止直接視為等價或擅自重訓**；須記錄失敗證據後由負責人獨立核准以既有 Frozen Split Manifest（`ffca6a0b...`）與固定種子 `42` 在 Linux Python 3.12 重產並重新簽署 SHA256（嚴格維持 Test 密封）。

---

## 3. CPU-only ML Build Manifest 與隔離 Canary 託管比較（Task 2）

### 3.1 Reproducible Build Manifest（預設 `dry_run_no_deploy`）

[`scripts/w6c2b2a_canary_build_manifest.py`](../scripts/w6c2b2a_canary_build_manifest.py) 已整合進 GitHub Actions `cpu-ml-packaging-probe (linux-py3.12)`，於每次 CI 輸出不可偽造之三層證據：
1. **`lite_production_protection`**：解析根目錄 `pyproject.toml`，強制確認預設 `[project].dependencies` 不含 `numpy`/`scipy`/`scikit-learn`/`joblib`/`xgboost`/`psycopg`/`nvidia-*`，避免合併後破壞既有 Lite Production。
2. **`requirements_lock_audit`**：依目標平台與 Python 版本求值 `requirements.lock.txt` 環境標記，除了版本吻合外亦**強制核對全部 `[ml-cpu,postgres]` 必要套件存在**（含 Linux `xgboost-cpu`、`psycopg`、`psycopg-binary`；拒絕空清單、缺任一必要套件或出現 `nvidia-*`／非 CPU 版 `xgboost`）；`record_fingerprint_prefix` 明確標註僅為本機非認證診斷指紋（`record_fingerprint_is_cryptographic_attestation=false`），非密碼學來源簽章證明。
3. **三組體積嚴格分離**：
   - **`measured_isolated_venv`（Linux x86_64 Python 3.12 實測）**：`[ml-cpu,postgres]` ＋ `src/airguard + api/` ＝ **`302.95 MiB`**（`nvidia_cuda_mib = 0.00`）；合成 18 模型冷載 `~41–57 ms`、單站平均推論 `~13–15 ms`、Peak RSS `~156 MiB`；遮蔽 `xgboost` 與 `psycopg` 後 Lite 啟動檢查 HTTP 200 PASS。
   - **`estimated_projection`（保守推估）**：加上已知真實 W3 精選 18 檔（磁碟 `12.73 MiB = 13.35 MB`／估算解壓 `41.00 MiB = 42.99 MB`）＝ **`315.68 MiB`（磁碟）／`343.95 MiB`（`360.66 MB` 解壓估算）**，距 Vercel Standard `500 MB` 上限規劃餘裕 **`139.34 MB`**。
   - **`vercel_deployed_canary_evidence`（實際 Vercel 部署實測）**：維持 **`status = "not_run"`**、`is_vercel_deployed_bundle_measurement = false`、`deployment_id = null`、`build_log_uncompressed_mb = null`。

### 3.2 三種 ML 推論託管架構比較（不預設啟用 Beta 或付費資源）

| 評估維度 | 方案 A：既有架構隔離 Vercel Canary（Standard Python 500 MB） | 方案 B：Vercel Large Functions（5 GB Public Beta，須負責人另行核准） | 方案 C：獨立 Linux Python 3.12 推論容器（Cloud Run / Fly.io） |
|---|---|---|---|
| **容量上限** | **500 MB uncompressed**（2026-12 官方標準上限；`[ml-cpu,postgres]` 保守推估 `360.66 MB`，仍須實際建置驗證） | **5 GB**（屬 Public Beta，**不預設開啟**，須確認方案資格與 Beta SLA 風險） | **無 500 MB Serverless 限制**，可直接固定 Linux x86_64 Python 3.12 映像 |
| **月費與超額風險** | **`$0 / 月`**（Hobby 免費額度內，受限於請求次數與 Fluid Compute 執行時數） | 依 Vercel 帳號方案與 Beta 計費條款，可能需 Pro 方案（`$20 / 月` 起） | 免費額度外按 vCPU-s／RAM／流量計費，**須綁定信用卡帳單** |
| **冷啟動與記憶體** | Hobby 預設 2 GB RAM；須於隔離 Canary 實測由私有儲存載入 18 檔（Windows RSS `~356 MiB`）至 `/tmp` 唯讀快取之冷啟動延遲 | 同左，但大型映像冷啟動風險較高 | 可固定 1 GiB RAM 與預熱配置，冷啟動最可控 |
| **金鑰與資料保護** | 同 Vercel 團隊 Secrets 管理，僅後端讀取；模型僅自私有 Asset 拉取並驗 SHA256 | 同左 | 須額外管理跨平台服務驗證 Token／mTLS 與第二套 Secrets |
| **建議順序** | **首選 W6c2b2b Canary 實測方案**：無需綁卡或開 Beta；若實際打包超 500 MB 或冷啟動不達標，立即 fail-closed 退回方案 C | 僅在負責人明確同意 Beta 條款與費用時考慮 | **備援方案**：當方案 A 實測超過 500 MB 或冷啟動超標時啟用 |

### 3.3 隔離 Canary 實測必收證據欄位（W6c2b2b 授權後方可執行）

在獲得負責人獨立書面授權（新 Issue／PR）前，禁止建立新 Vercel 專案或修改既有 `air-guard-ai-pm7m` 設定。核准後建立隔離 Canary Preview 時，必須回收並記錄以下欄位，任一超標即 fail-closed：
- `canary_project_name` 與 `deployment_id`（不得覆蓋既有 `air-guard-ai-pm7m` Production）
- `build_log_uncompressed_mb`（必須 `< 500.0 MB`，且 Build Logs 確認無 `nvidia-nccl-cu12`）
- `measured_cold_start_ms`（目標 `< 10,000 ms`）、`measured_peak_rss_mib`（目標 `< 1,500 MiB`）、`measured_timeout_margin_sec`（對照 `maxDuration=30s` 留足餘裕）
- `health.readiness` 驗證：`manifest_pinned=true`、`model_trust_status="verified_pinned"`、`hourly_store_backend="postgres"`，且零路徑／零密鑰洩漏。

---

## 4. 雲端 PostgreSQL 最小權限與停用收集排程模板（Task 3）

### 4.1 最小權限角色分離（已於 CI 真實 PostgreSQL 16 實測 5/5）

SQL 授權草稿位於 [`docs/sql/w6c2b_postgres_least_privilege.sql`](../docs/sql/w6c2b_postgres_least_privilege.sql)，並已於 GitHub Actions `postgres-store-tests (linux-py3.12)`（目標 `[ml-cpu,postgres]` 環境，真實 PostgreSQL 16 容器）透過 `test_least_privilege_three_role_separation_on_real_postgres` 實測驗證：

| 資料庫角色 | 執行時機與用途 | 允許權限 | 明確禁止與實測結果 |
|---|---|---|---|
| **`airguard_migrator`** | 僅受控部署／維護期手動執行 `ensure_schema()` | `USAGE, CREATE ON SCHEMA public`（建表／索引／寫入 `hourly_store_schema_migrations`） | 不掛載於線上 Vercel API 或每小時排程 |
| **`airguard_collector`** | 每小時單次 `AQX_P_432` 收集器（`AIRGUARD_POSTGRES_AUTO_MIGRATE=false`） | `SELECT, INSERT, DELETE` on `hourly_pm25_observations` & `hourly_ingest_audit`；`SELECT` on migrations；`USAGE, SELECT` on sequences；`pg_advisory_xact_lock` | **實測拒絕 `CREATE TABLE` DDL**（觸發安全 `HourlyStoreUnavailableError` 且零密碼洩漏） |
| **`airguard_api_reader`** | Vercel FastAPI 後端唯讀查詢（`AIRGUARD_POSTGRES_AUTO_MIGRATE=false`） | 僅 `SELECT` on `hourly_pm25_observations` & `hourly_store_schema_migrations` | **實測拒絕 `INSERT`、`DELETE`、讀取 `hourly_ingest_audit` 與任何 DDL**（零密碼洩漏） |

- **連線與留存政策**：
  - 非本機一律強制 `sslmode=require`、`connect_timeout=5s`、`statement_timeout=5000ms`、有界重試（預設 2 次）。
  - 雙表有界留存（防止無界成長）：`--prune-retention-hours 168`（觀測下限 168h）＋ `--prune-audit-retention-days 30`（稽核下限 7 天，建議 30 天），穩態體積 `< 10 MB`（對照 Neon Free 1 GB／100 CU-hrs/mo，`$0/月`）。
  - **連線池相容檢核（W6c2b2b 上線前必測）**：`upsert_observations()` 全程在單一 `with conn.transaction():` 內取得並於提交時自動釋放 `pg_advisory_xact_lock`，相容 Transaction Pooling，但 W6c2b2b 接上真實 Neon／Supabase 後仍須以兩筆並行異值測試驗證實際 Pooler 行為（或由 Collector 使用 Direct TLS 連線、API Reader 使用 Pooled TLS 連線）。

### 4.2 停用收集排程模板（未啟用）

模板位於 [`docs/templates/w6c2b2-hourly-collector.workflow.yml.example`](../docs/templates/w6c2b2-hourly-collector.workflow.yml.example)（刻意不放入 `.github/workflows/`，自動化測試確保倉庫內零啟用中 `schedule:` 與零 `vercel.json` `crons`/`schedules`）：
- 每小時 `:20 UTC` 執行單次 `collect-once --live`（約 `720 次／月`），在環境部 `:05–:15` 發布＋15 分鐘排程抖動下，牆鐘延遲為 `0.58h–1.58h <= 2.0h`。
- 內建六站精確驗證（`scripts/w6c2b_hourly_collector.py --mode verify-readiness`）：嚴格分離 **`ingestion_status`（`ingestion_success`）** 與 **`ml_readiness_status`（`ml_history_ready`）**，要求臺中 6 站（`28,29,30,31,32,88`）各自滿足 `valid_count >= 6`、有限 `freshness_lag_hours <= 2.0h`、`wall_clock_fresh=true`、`origin_slot_fresh=true` 與 `eligible_for_w3_ml=true`。缺任一站或任一站過期必回報失敗（exit 1）；初期 6 小時暖機階段（6/6 寫入成功且最新 `<=2h`，但 `valid_count < 6`）標記為 `blocked_warmup`（`ml_history_ready=false`，絕不冒充 ML 已就緒）。

---

## 5. W6c2b2b 階段性上線程序與真實 RTO 回滾計畫

### 5.1 嚴格順序（不得跳步）

1. **階段 1 — 負責人完成 Gate 1–2 授權**：本機通過真實 18 檔 Linux Python 3.12 Parity（`abs_tol/rel_tol <= 1e-4`），並核准私有模型資產位置與 SHA256 鎖定值。
2. **階段 2 — 隔離 ML Canary 實測（Gate 3）**：在獨立 Canary Preview 部署 `[ml-cpu,postgres]` ＋ 私有 18 檔，實測並記錄未壓縮 Function 體積 `< 500 MB`、冷啟動與 Peak RSS；既有 Lite Production 零改動。
3. **階段 3 — 導入最小權限雲端 PostgreSQL 與歷史累積（Gate 4–5）**：由 `airguard_migrator` 建表、套用最小權限角色、啟用每小時 `airguard_collector`（含 `168h`／`30d` 清理），累計 `>= 6–24 小時` 確認臺中 6 站 `eligible_for_w3_ml=true`。
4. **階段 4 — 人工執行三套雲端 Smoke（Gate 6）**：對隔離 Canary 手動執行 `w6c-live-ml-smoke.yml`（7-case 鎖定模型版號、測站 `canonical_series_sha256` 與有限非負 Validation MAE），再執行 `w6b-live-moenv-smoke.yml`（`moenv_only`）與 `w6a-cloud-smoke.yml`（`synthetic_only`）確認零回歸。
5. **階段 5 — 負責人書面核准 Production 切流（Gate 7）**：確認全部證據與異常監控就緒後，始核准切換既有 Production 並更新 `ml_live_verified=passed`。

### 5.2 誠實回滾步驟與實際 RTO 估算（預估 5–15 分鐘，不假設 60 秒完成）

若 W6c2b2b 上線後出現模型異常、Function OOM／超時、資料庫連線異常或配額風險，依序執行：

| 回滾步驟 | 具體操作 | 預估耗時（RTO 拆解） |
|---|---|---:|
| **1. 停用每小時收集排程** | 於 GitHub Actions 停用（Disable）Collector workflow，停止對雲端資料庫寫入 | 1–2 分鐘 |
| **2. 切斷模型與 DB 變數並回復 Lite Deployment** | 於 `air-guard-ai-pm7m` 移除 `AIRGUARD_MODEL_BUNDLE_DIR`、`AIRGUARD_MODEL_MANIFEST_SHA256`、`AIRGUARD_DATABASE_URL`，並對已驗證之 W6b2 Lite Deployment 執行 Vercel Instant Rollback（或觸發 Lite Redeploy） | 2–5 分鐘（含環境變數生效／邊緣快取收斂） |
| **3. 執行回滾後雲端 Smoke 確認** | 手動觸發 `w6a-cloud-smoke.yml`（`synthetic_only` 10/10）與 `w6b-live-moenv-smoke.yml`（`moenv_only` 6/6），確認 Synthetic Demo 與 Live MOENV 恢復正常且 Live `/forecast` 誠實回傳 `HTTP 503` | 3–6 分鐘 |
| **4. 總計實際端到端 RTO** | 視人員響應、Vercel 部署佇列與 GitHub Actions Runner 排隊時間而定 | **約 6–15 分鐘（不含告警發現時間）** |
