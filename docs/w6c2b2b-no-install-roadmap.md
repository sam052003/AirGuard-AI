# AirGuard AI｜W6c2b2b-Prep 免安裝 Linux 路線圖與 Owner 授權上線清單

**對應 Issue**：`#38`（W6c2b2b-Prep｜免安裝 WSL2／Docker：GitHub Actions Linux Parity 安全路徑與 Canary／資料管線 Dry-Run）  
**最後更新**：2026-12-22  
**目前階段**：**W6c2b2b No-install Technical Prep（免本機安裝 WSL2／Docker／Podman；於 GitHub Actions Ubuntu Linux Python 3.12 完成公開合成 Parity、CPU-only、Canary Dry-Run 與暫時性 PostgreSQL 16 契約驗證；不代表真實 W3 模型正式上線）**

> **使用者正式決策（2026-12-22）與嚴格誠實邊界**：
> - **專案負責人明確選擇不在本機 Windows 額外下載或安裝 WSL2、Docker 或 Podman**。本機開發維持既有 Windows Python 環境；Linux Python 3.12 的程式介面、CPU-only 輪子、脫敏例外處理與 PostgreSQL 16 契約驗證改由既有 **GitHub Actions `ubuntu-latest` + Python 3.12** 以**公開合成資料**執行。
> - **WSL2／Docker 非必要本機先決條件**；然而，**在未取得負責人明確且獨立之私有模型傳輸授權前，真實 18 檔 W3 `.joblib` 模型絕不可上傳至 GitHub-hosted Runner、Artifacts、Caches、Logs、Vercel 或第三方服務**。
> - 本階段狀態更新（2026-12-22）：**G1 真實 18 檔 Linux Python 3.12 ABI Parity 已於獨立私有倉庫實測通過（Run `51063903844`，`max_abs_diff_ug_m3=0.0`、`nvidia_cuda_mib=0.0`）；G2 隔離 Vercel Canary（`prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`、`dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J` READY）已完成 18/18 真實模型非生產推論實測（Build Log 最佳化前 `244.11 MB`、Lambda Artifact `47.10 MiB`、`peak_rss_mib=228.86`、`nvidia_cuda_mib=0.0`，詳見 Issue `#48` 驗收紀錄；最終最佳化後未壓縮體積仍待獨立判定）；G3 進入 `G3_IMPLEMENTATION_PREPARED`（Issue `#50` Phase 1）**；G3／G4 雲端實體 Gate 仍維持未通過之誠實狀態：
>   - `real_w3_linux_py312_abi_parity=passed`（Private Run `51063903844`）
>   - `g2_isolated_vercel_canary=accepted`（`dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J` READY，18/18 非生產推論 PASS；`vercel_real_ml_function_size=244.11MB_pre_opt_47.10MiB_artifact_post_opt_uncompressed_pending`）
>   - `cloud_postgres=not_configured`
>   - `hourly_collector_schedule=disabled`
>   - `ml_live_verified=not_run`
>   - `external_llm_verified=not_run`
>   - `w3_test_split=sealed_not_evaluated`

---

## 1. 三層驗證邊界清楚分離（杜絕合成冒充真實）

| 驗證層級 | 執行環境 | 使用資料與模型 | 證明範圍 | 明確**不能**證明之事項 |
|---|---|---|---|---|
| **(a) 本機 Windows 真實基線** | 開發者本機 Windows 11（Python `3.14.3`） | Git-ignored `models/w3_taichung6/`（54 檔與精選 18 檔，`w3-v1-f25afb32-ffca6a0b`） | 6 站 × 1/3/6h 精選 18 檔匯出、雙重 SHA256 核對、Windows 端確定性推論基線（**僅存本機，絕不上傳**） | 不能證明 Linux x86_64 Python 3.12 反序列化 ABI 與數值誤差 |
| **(b) GitHub Actions Ubuntu Python 3.12 公開合成 CI** | GitHub-hosted `ubuntu-latest`（Python `3.12`、`[ml-cpu,postgres]`） | 僅使用倉庫公開 `data/fixtures/aqx_p_13_ml_synthetic.json` 於臨時目錄現訓現驗（`actual_real_w3_model_bytes_present=false`） | 無 Mock 呼叫真實 `run_verify_parity()` 契約、`parent_bundle_manifest_sha256` 與 `selected_file_sha256s` 交叉核對、0.00 MiB `nvidia-*` CPU-only 隔離、允許值清單診斷脫敏、Canary 三層體積清單、暫時性 PostgreSQL 16 三角色隔離與 6 站就緒門檻 | **`is_synthetic_bundle=true`、`provenance_mode=simulated_synthetic_fixture`、`real_w3_linux_py312_abi_parity=not_applicable_synthetic_fixture`、`real_w3_gate_status=blocked`**；**絕不**等同真實 18 檔 Linux ABI 或 Vercel 500 MB 實測 |
| **(c) 未來 Owner 授權之真實 18 檔雲端／受控 Linux 驗證** | 經負責人書面核准之私有受控 Linux Python 3.12（Private Runner 或隔離雲端 Canary） | 透過私有受控 Asset 交付並鎖定雙重 SHA256 之真實 18 檔 `.joblib` | 真實 18 檔 Windows → Linux Py3.12 `abs_tol/rel_tol <= 1e-4` 數值一致性、實際 Vercel Function 未壓縮體積 `< 500 MB`、冷啟動／Peak RSS、雲端 PostgreSQL 持久化與 7-Case Live ML Smoke | 須另立獨立授權 Issue／PR 執行；本階段**未授權**任何私有模型傳輸或雲端建置 |

---

## 2. 七項 Gate 分解：本階段可離線完成 vs 必須由 Owner 授權才能上線

延續 [docs/w6c2b2a-release-gates.md](w6c2b2a-release-gates.md) 的七項 Gate，明確區分「W6c2b2b-Prep 離線準備完成項」與「需另行取得負責人書面授權之真實上線項」：

| Gate | 本階段（W6c2b2b-Prep）已完成之離線／CI 準備 | 仍處於 `blocked`／`not_run`（必須由 Owner 另行授權） |
|---|---|---|
| **Gate 1｜真實 W3 18 檔 Linux Py3.12 ABI Parity** | 公開合成 CI（`ci-synthetic-parity`）、私有驗證範本 [`docs/templates/real-w3-private-verify.workflow.yml.example`](templates/real-w3-private-verify.workflow.yml.example) 與操作書 [`docs/real-w3-private-validation-runbook.md`](real-w3-private-validation-runbook.md) 均已完備，且 2026-12-22 於獨立私有倉庫完成真實 18 檔實測（Run `51063903844`，`max_abs_diff_ug_m3=0.0`、`max_rel_diff=0.0`、冷載 `462.56 ms`、Peak RSS `217.43 MiB`、`nvidia_cuda_mib=0.0`） | **`real_w3_linux_py312_abi_parity=passed`（Issue `#45` 已實測通過）**；短期 Private Release `w3-g1-parity-20261222` 仍須於 `2026-12-29` 前手動刪除 |
| **Gate 2｜私有模型資產交付與雙重 SHA 鎖定** | 已實作隔離 Canary 交付與載入前守門模組 [`src/airguard/canary_model_delivery.py`](../src/airguard/canary_model_delivery.py) 並於 G2 Canary 實測通過雙重 SHA＋18 檔 SHA＋42 特徵＋0 CUDA 守門（`dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J`） | 短期 G1 Release `w3-g1-parity-20261222` 須先撤銷 Canary PAT 再最遲於 `2026-12-29` 刪除；**永久正式模型儲存須待 G4 另行核准** |
| **Gate 3｜隔離 ML Canary 實際 Function 容量與效能** | 獨立隔離 Canary `airguard-w3-ml-canary`（`prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`）部署 `dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J` READY：Build Log 最佳化前 `244.11 MB`、Artifact `47.10 MiB`、`cold_download_ms=885.59`、`cold_load_ms=2260.52`、`per_station_infer_ms_avg=11.789`、`peak_rss_mib=228.86`、`nvidia_cuda_mib=0.0`、18/18 非生產推論 PASS、未授權 `401`、Live `/forecast` 誠實 `503`（Issue `#48` 驗收紀錄） | G2 Phase 2 實測已通過（最終最佳化後未壓縮體積仍待獨立判定，Issue `#48` 關閉由 Owner 獨立決定）；**不等同 G3／G4 完成** |
| **Gate 4｜雲端 PostgreSQL 最小權限、TLS 與連線池** | 延續 `docs/sql/w6c2b_postgres_least_privilege.sql`、新增 [G3 Neon 操作書](w6-realml-g3-postgres-collector-runbook.md) 與 `postgres-store-tests (linux-py3.12)` 暫時性 PG16 實測三角色權限隔離、並行 `pg_advisory_xact_lock`、SQLite 一致、169 槽回看與 42 維特徵就緒驗證 | **`cloud_postgres=not_configured`（Issue `#50` Phase 1 `G3_IMPLEMENTATION_PREPARED`）**：尚未建立實體 Neon Free 資料庫、尚未設定正式三角色與 TLS 連線池實測 |
| **Gate 5｜每小時 `AQX_P_432` 收集排程、42 維特徵就緒與有界 Retention** | 延續停用模板 `docs/templates/w6c2b2-hourly-collector.workflow.yml.example`（零啟用中 `schedule:`），於暫時性 PG16 實測 Ingest → SLI → 六站 Readiness ＋ `--mode verify-42-features`（區分 `blocked_warmup`、`ready_with_missing_long_lags`、`ready_full_lags`）與 `168h`/`30d` 清理 | **`hourly_collector_schedule=disabled`（Issue `#50` Phase 1）**：尚未啟用排程，雲端尚未開始累積連續 6–24h 真實逐時歷史 |
| **Gate 6｜雲端 7-Case Live ML Smoke ＋ W6a／W6b 回歸** | 既有手動 `w6c-live-ml-smoke.yml`、`w6b-live-moenv-smoke.yml`（`moenv_only`）與 `w6a-cloud-smoke.yml`（`synthetic_only`）維持離線契約與零 Secrets 測試 | **`ml_live_verified=not_run`**：僅於真實模型上線隔離 Canary 並全數通過三套手動雲端 Smoke 後始可更新 |
| **Gate 7｜Production 切流、回滾演練與 W3 Test 密封** | 維持既有 6–15 分鐘誠實 RTO 回滾拆解與 Production Lite 零改動保護；W3 Test 全程未解封 | **`w3_test_split=sealed_not_evaluated`**：待上述 Gate 1–6 全數驗證且負責人書面核准切流視窗 |

---

## 3. Canary 三層容量分離契約（`three_tier_size_summary`）

`scripts/w6c2b2a_canary_build_manifest.py`（預設且僅支援 `dry_run_no_deploy`）於每次 `cpu-ml-packaging-probe (linux-py3.12)` CI 輸出以下三層獨立欄位，防止將隔離環境 venv 體積誤認為 Vercel 部署體積：

1. **Tier 1 — `tier_1_linux_venv_plus_app_measured`（`status="measured"`, `is_vercel_deployed_measurement=false`）**：隔離 Linux x86_64 Python 3.12 `[ml-cpu,postgres]` site-packages ＋ 程式碼實測體積（約 `302.95 MiB`，且強制驗證 `nvidia_cuda_mib == 0.00`）。
2. **Tier 2 — `tier_2_real_18_models_estimated`（`status="estimated"`, `is_vercel_deployed_measurement=false`）**：加上已知真實 18 檔參考大小（磁碟 `12.73 MiB`／估算解壓 `41.00 MiB`）之保守推估總量（約 `360.66 MB` vs Standard `500 MB` 上限）。
3. **Tier 3 — `tier_3_vercel_deployed_uncompressed_function`（`status="not_run"`, `is_vercel_deployed_measurement=false`, `build_log_uncompressed_mb=null`）**：唯有負責人核准建立隔離 Canary 後，方得填入真實 Vercel Build Log 未壓縮體積與 `deployment_id`。

---

## 4. Isolated ML Canary & Cloud Rollout — Owner Approval Checklist（僅供規劃，未執行任何雲端動作）

以下為未來另立獨立核准 Issue 時，須逐項取得負責人明確勾選與書面核准之清單（本階段**禁止**執行任何建立、上傳、部署或設定 Secrets 動作）：

- [ ] **1. 私有模型存放與最小權限授權（Gate 1–2）**
  - 核准私有資產存放位置：Private GitHub Release Asset 或 Private Vercel Blob（**嚴禁**公開 URL、Git Repo 或公開 Actions Artifact）。
  - 僅建立最小權限唯讀 Token，限定存取單一私有 Asset，並於受控 Linux Python 3.12 執行真實 18 檔跨平台比對（輸入本機 Windows 基線 JSON、鎖定 source SHA `c27baa80...` 與 selected SHA `15fd4070...`、版號 `w3-v1-f25afb32-ffca6a0b`、容差 `abs_tol/rel_tol <= 1e-4`）。
- [ ] **2. 隔離 ML Canary 部署授權（Gate 3）**
  - 核准建立不影響既有 `air-guard-ai-pm7m` Production 的獨立隔離 Canary Preview（`[ml-cpu,postgres]`，不預設 5 GB Beta 或付費方案）。
  - 驗收門檻：Vercel Build Log 未壓縮體積 `< 500.0 MB`、零 `nvidia-*` 輪子、冷啟動 `< 10,000 ms`、Peak RSS `< 1,500 MiB`、距 `maxDuration=30s` 留足安全餘裕；任一超標即 fail-closed 轉評估獨立 Linux 容器（方案 C）。
- [ ] **3. 雲端 PostgreSQL 建置與最小權限授權（Gate 4）**
  - 核准雲端免費層資料庫（建議 Neon Free：1 GB／100 CU-hrs/月、`$0/月`，設配額告警）。
  - 依 `docs/sql/w6c2b_postgres_least_privilege.sql` 建立 `airguard_migrator`、`airguard_collector`、`airguard_api_reader` 三組獨立密碼角色；設定 `AIRGUARD_POSTGRES_AUTO_MIGRATE=false` 與強制 `sslmode=require`；實測連線池對 `pg_advisory_xact_lock` 之相容性。
- [ ] **4. 逐時 `AQX_P_432` 收集排程授權（Gate 5）**
  - 核准將 `docs/templates/w6c2b2-hourly-collector.workflow.yml.example` 移入 `.github/workflows/` 並啟用 `:20 UTC` 排程（約 720 次／月），保留 `--prune-retention-hours 168 --prune-audit-retention-days 30`。
  - 確認 6 小時暖機後臺中六站（`28, 29, 30, 31, 32, 88`）全部達成 `ml_history_ready=true`（每站 24h `>=6` 筆、牆鐘延遲 `<=2.0h`）。
- [ ] **5. 雲端三套 Smoke 驗收與 Production 切流／回滾授權（Gate 6–7）**
  - 依序手動執行並通過 `w6c-live-ml-smoke.yml`（7-case 鎖定模型版號、測站 `canonical_series_sha256` 與有限非負離線 Validation MAE）、`w6b-live-moenv-smoke.yml`（`moenv_only` 6/6）與 `w6a-cloud-smoke.yml`（`synthetic_only` 10/10）。
  - 確認異常切回既有 W6b2 Lite Deployment 之 **6–15 分鐘誠實 RTO** 回滾步驟（停用 Collector → 移除 ML/DB 變數並 Rollback Lite → 跑完 W6a／W6b 回歸確認 Live `/forecast` 安全回傳 HTTP 503），且維持 `w3_test_split=sealed_not_evaluated`。
