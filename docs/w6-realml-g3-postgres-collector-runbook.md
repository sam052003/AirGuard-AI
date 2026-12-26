# AirGuard AI｜W6-RealML-G3 Neon Free PostgreSQL 與每小時 AQX_P_432 Collector 部署操作書

**對應 Issue**：`#50`（W6-RealML-G3｜Neon Free PostgreSQL 六站逐時資料收集與 Live ML Readiness；Parent `#40` 維持 OPEN／HOLD）  
**最後更新**：2026-12-25  
**目前階段**：**`G3_PHASE2_FIRST_LIVE_COLLECT_PASSED_WARMUP`（Neon Free `frosty-brook-48819243` / `br-wispy-mud-blqmvv4e` / `neondb` 已完成首次手動真實 `AQX_P_432` 六站寫入 [Run `51778009920`](https://github.com/sam052003/AirGuard-AI/actions/runs/51778009920)，`ingestion_status=passed`、`ml_readiness_status=blocked_warmup`；每小時 `:20 UTC` 排程僅於 Owner 審查並合併獨立排程 PR 至 `main` 後始生效）**

> **嚴格誠實與安全界線**：
> - **G1（真實 18 模型 Linux Py3.12 ABI Parity）**：`passed`（Private Run `51063903844`；短期 Release `w3-g1-parity-20261222` 清理期限 `2026-12-29`）。
> - **G2（隔離 Vercel ML Canary 18/18 載入與非生產推論）**：`accepted`（`prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`、`dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J` READY；Issue `#48` 驗收紀錄）。
> - **G3（雲端 PostgreSQL ＋ 每小時 `AQX_P_432` Collector）**：
>   - `cloud_postgres=configured_neon_free_first_live_collect_passed`（Neon `frosty-brook-48819243` / `br-wispy-mud-blqmvv4e` / `neondb`；Run `51778009920`，UTC `2026-12-25 11:29:28–11:30:23`：`6/6` 站 `28,29,30,31,32,88` 插入成功、`freshness_lag_hours=0.501h`、`ingestion_status=passed`、`ml_readiness_status=blocked_warmup`、`verify-42-features=blocked_warmup`、`forward_fill_used=false`、`missing_filled_with_zero=false`）。
>   - `hourly_collector_schedule=pending_owner_merge_for_20_utc`（排程於合併至 `main` 前不會觸發；合併後累積 6–8 小時始達 `ml_history_ready=true` 與 `all_stations_42_features_ready=true`）。
>   - **單靠 PostgreSQL 連通與首次收集絕不代表 Live ML Ready**，須同時驗證臺中六站 `28,29,30,31,32,88` 達標新鮮度 `<=2.0h`、24h 有效筆數 `>=6` 且通過真實 42 維因果特徵組裝（`--mode verify-42-features`）。
> - **G4（7-Case Live ML Smoke ＋ Production 切流）**：`not_run`（`ml_live_verified=not_run`、`external_llm_verified=not_run`、`w3_test_split=sealed_not_evaluated`）。
> - 本文件僅列出 Secret **變數名稱**，**嚴禁**在公開 Git、PR、Issue、CI Logs 或 Artifacts 中寫入真實 DSN、密碼、API Key、Token 或私有 `.joblib`／原始預測向量。

---

## 1. 免費方案配額、費用保護與排程選型（2026-12-22 核對）

### 1.1 Neon Free PostgreSQL 額度與停損規則

| 項目 | Neon Free 額度（$0／月） | AirGuard 六站逐時實估用量 | 費用保護規則 |
|---|---|---|---|
| **運算（Compute）** | `100 CU-hours / 月`（idle 自動 scale-to-zero） | 每小時收集 1 次（~5s）＋ 低頻查詢 ≈ `< 5 CU-hours / 月` | 建立專案時選擇 **Strict Free**，**不綁定付費附加功能**；達 80% 額度即停用排程，不自動升級付費 |
| **儲存空間（Storage）** | `1 GB` | 6 站 × 168h 觀測（~1,008 列）＋ 30 天稽核（~4,320 列）≈ **`< 10 MB`** | 強制每次收集攜帶 `--prune-retention-hours 168 --prune-audit-retention-days 30`，防止無界成長 |
| **公開網路傳輸（Egress）** | `5 GB / 月` | 每次查詢 169 列 JSON／SQL ≈ `< 50 MB / 月` | 若配額告警觸發，立即停用排程並 fail-closed |
| **資料區域（Region）** | 建議 **`aws-us-east-1`**（與 Vercel `iad1` 同區） | 降低 Vercel FastAPI 連線延遲並減少 Serverless 執行時數 | 建立前由 Owner 核對 Neon Billing、ToS 與資料處理條款 |

> 若建立 Neon 專案、新增角色或設定連線池時出現**要求升級付費或綁定信用卡**的提示，立即 **STOP 並回報 Owner**，不得自行開通付費方案。

### 1.2 排程器選型與 2026-12-26 實測診斷（外部免費排程補強與四向交叉驗收契約）

- **Vercel Legacy Cron Jobs（Hobby）**：每個排程僅支援**每日一次**，無法滿足每小時收集 `AQX_P_432` 與 `<=2.0h` 新鮮度門檻（新版 Vercel Schedules 屬另計配額服務，須另行核准）。
- **GitHub Actions 原生 `on: schedule` 實測結論（`1/12 = 8.3%` 觸發率，不足以單獨支撐 2h 新鮮度要求）**：
  - 舊 Workflow ID `464857999`（`w6-realml-g3-hourly-collector.yml`，`cron: "23 * * * *"`）跨 11 個整點視窗（`2026-12-25 19:23–2026-12-26 05:23 UTC`）僅於 `2026-12-25T23:27:33Z` 觸發 1 次（Run [#51864197924](https://github.com/sam052003/AirGuard-AI/actions/runs/51864197924)，`event=schedule`，`success`，6/6 站 `ready_full_lags`，證實 YAML／權限／Secrets／Neon Direct TLS 皆正確），其餘 10 個整點皆遭 GitHub 免費排程佇列靜默略過。
  - PR #65 合併（`8411b6a2c09ac785c8ac6e7dc711c3c5c5c8b280`）後建立全新 Workflow ID `468824619`（`.github/workflows/w6-realml-g3-hourly-collector-cron.yml`，`state=active`，`cron: "27 * * * *"`；舊 Workflow 已從有效清單移除），於首次排程視窗 `2026-12-26T06:27 UTC` 後 `+9m`（`06:36Z`）、`+25.5m`（`06:52Z`）、`+31m`（`06:58Z`）及 `+40.7m`（`07:07Z`）皆為 **`0` 次觸發**（同時 GitHub Status 顯示 `All Systems Operational`）。
  - 相對地，手動 `workflow_dispatch`（Run `51834537598`、`51904000511`）每次皆於 1–2 秒內啟動並 100% 成功。
- **補強方案：`$0` 免費外部排程器（錯峰 `:35 UTC`）＋ 保留單一 GitHub 原生 `:27 UTC` 排程、concurrency 與資料庫冪等機制**：
  - 提供可直接部署套件 [`infra/cloudflare-g3-cron/`](../infra/cloudflare-g3-cron/README.md)（含 `wrangler.toml`、`src/worker.js`、零相依離線測試 `test/worker.test.mjs` 與操作說明）及原始範本 [`docs/templates/w6-realml-g3-cloudflare-cron-worker.js.example`](templates/w6-realml-g3-cloudflare-cron-worker.js.example)（Cloudflare Workers Free Tier，`$0`／月、每日 100,000 次請求額度、每小時 1 次僅約 720 次／月），並附四向交叉驗收腳本 [`scripts/w6_realml_g3_schedule_crosscheck.py`](../scripts/w6_realml_g3_schedule_crosscheck.py)。
  - **錯峰排程**：Cloudflare Worker 建議設為 **`:35 UTC`（`35 * * * *`）**，與 GitHub 原生 `:27 UTC` 錯開 8 分鐘避免同一分鐘資源競爭；因 MOENV 多於 `:05–:15` 發布，`:35 UTC` 完成入庫時牆鐘延遲約 `~0.6h`，仍完全符合 `<= 2.0h` 新鮮度門檻。若同小時兩者先後執行，既有 `concurrency.group` 與 PostgreSQL 主鍵冪等去重可確保零重複汙染。
  - **誠實可靠性聲明**：**Cloudflare 免費排程同樣不提供絕對即時執行保證（非完全 deterministic SLA）**，亦可能出現排程抖動或上游逾時；因此不得宣稱為保證不漏跑之 SLA，仍一律依實際入庫與新鮮度驗證結果判定。
  - **最小權限 PAT 紀律**：外部排程所需 Fine-grained PAT 須嚴格限定於單一倉庫 `sam052003/AirGuard-AI`、僅授與最小必要權限 `Actions: Read and write`（其餘全部 `No access`），僅存放於 Cloudflare Worker 加密 Secret，**嚴禁出現於 Logs、Git、README、Issue 或 PR 討論中**。
- **非可信自述欄位與強制四向交叉驗收標準（解鎖 G3 自動排程門檻）**：
  - `workflow_dispatch.inputs.trigger_source`（含 `external_cron`）明確定義為**「非可信的自述稽核欄位（untrusted self-asserted input）」**，任何具寫入權限者手動呼叫均可填入相同值，**絕不可僅憑 `trigger_source=external_cron` 就判定 Cloudflare 排程成功**。
  - 正式驗收至少須同時交叉核對以下四項獨立證據，且達成**連續至少 3 個小時**的成功紀錄，始可視為通過：
    1. **Cloudflare Worker 真實 Scheduled Event 執行紀錄**（觸發時間、`cron: "35 * * * *"`、GitHub API 回應 `HTTP 204`）；
    2. **GitHub Workflow Run 紀錄**（`run_id`、觸發時間、`github.actor` 執行身分、`event=workflow_dispatch` 且時間與 Cloudflare Scheduled Event 吻合）；
    3. **Neon 六站（`28,29,30,31,32,88`）入庫實測證據**（最新有效觀測時間、新增／去重筆數、零衝突、新鮮度 `<= 2.0h` 及 42 維特徵 `ready_*`）；
    4. **連續至少 3 個小時（`>= 3` 個相鄰整點）**皆完整通過上述 1–3 項交叉核對。

---

## 2. TLS、Direct vs Pooler 連線分離與三組最小權限角色

### 2.1 Direct TLS 與 Pooled TLS 連線分離設計

| 用途與角色 | 建議 Neon 連線端點 | `sslmode` 與逾時 | `AIRGUARD_POSTGRES_AUTO_MIGRATE` | 設計理由 |
|---|---|---|---|---|
| **`airguard_migrator`**（Schema 遷移） | **Direct TLS**（非 `-pooler`） | `sslmode=require`（或 `verify-full`），`connect_timeout=5` | `true`（僅手動遷移期） | DDL 遷移須直連主端點，絕不掛載於線上 API 或排程 |
| **`airguard_collector`**（每小時寫入＋清理） | **Direct TLS**（非 `-pooler`） | `sslmode=require`，`connect_timeout=5`，`statement_timeout=5000ms` | **`false`** | 每小時僅短連一次；直連可完全規避交易式 Pooler（PgBouncer）對 `pg_advisory_xact_lock` 與連線狀態的潛在差異，並由 `upsert_observations()` 在單一交易內保持鎖與提交原子性 |
| **`airguard_api_reader`**（Vercel API 唯讀查詢） | **Pooled TLS**（`-pooler`） | `sslmode=require`，`connect_timeout=5`，`statement_timeout=5000ms` | **`false`** | Vercel Serverless 多併發唯讀查詢適合連線池；純 `SELECT` 不需 advisory lock |

> `src/airguard/postgres_store.py` 內建 `validate_and_harden_postgres_dsn()`（非本機強制 `sslmode>=require`，拒絕 `disable/allow/prefer`）與 `classify_postgres_endpoint()`（唯讀識別 `neon_direct_tls`／`neon_pooled_tls`，絕不輸出密碼）；任何畸形 DSN、TLS 不合規或連線失敗一律轉為無密碼之 `HourlyStoreUnavailableError`，API 端誠實回傳 `HTTP 503`（不影響 Synthetic Demo `HTTP 200`）。

### 2.2 三組最小權限角色與 Secret 命名清單（僅記錄名稱，嚴禁寫入實值）

完整 SQL 草稿沿用既有 [`docs/sql/w6c2b_postgres_least_privilege.sql`](sql/w6c2b_postgres_least_privilege.sql)（已在 GitHub Actions 真實 PostgreSQL 16 容器通過三角色隔離測試）：

| Secret 名稱 | 存放位置（Scope） | 對應角色與允許權限 | 明確禁止 |
|---|---|---|---|
| `AIRGUARD_MIGRATOR_DATABASE_URL` | 僅 Owner 本機安全執行期（不進 GitHub Actions／Vercel） | `airguard_migrator`：`USAGE, CREATE ON SCHEMA public` | 禁止掛載於線上 Vercel API 或定期排程 |
| `AIRGUARD_COLLECTOR_DATABASE_URL` | GitHub Actions Repository Secret（僅 Collector Workflow 使用） | `airguard_collector`：`SELECT, INSERT, DELETE` on `hourly_pm25_observations` & `hourly_ingest_audit`；`SELECT` on migrations；sequence `USAGE, SELECT` | 禁止 `CREATE/ALTER/DROP` DDL；使用 Direct TLS |
| `AIRGUARD_DATABASE_URL` | 未來僅設於隔離 Canary／經核准之 API 後端 Sensitive Env | `airguard_api_reader`：僅 `SELECT` on `hourly_pm25_observations` & `hourly_store_schema_migrations` | 禁止 `INSERT/UPDATE/DELETE`、禁止讀取 `hourly_ingest_audit`、禁止 DDL |
| `MOENV_API_KEY` | GitHub Actions Repository Secret（Collector 用）＋既有後端 | 環境部開放資料 API 唯讀查詢 | 禁止寫入程式碼、前端、日誌或公開 Artifacts |

---

## 3. W3 42 維因果特徵組裝路徑稽核（`w3.features.v1`）

**核心結論**：經完整稽核 [`src/airguard/features.py`](../src/airguard/features.py)、[`src/airguard/hourly_store.py`](../src/airguard/hourly_store.py)、[`src/airguard/postgres_store.py`](../src/airguard/postgres_store.py)、[`src/airguard/agent/adapters.py`](../src/airguard/agent/adapters.py)、[`src/airguard/api/service.py`](../src/airguard/api/service.py) 與 [`src/airguard/agent/planners.py`](../src/airguard/agent/planners.py)，**W3 全部 42 維特徵皆僅依賴單一測站的逐時 PM2.5 觀測序列與預測起點時間，不依賴 CWA 氣象或道路級額外欄位**。

### 3.1 42 維特徵欄位與 W1 資料來源對照表

| 特徵群組 | 維度 | 欄位清單 | 資料來源與時槽需求 | 6–24h 新鮮歷史狀態 | 169h（7 天）完整歷史狀態 |
|---|---:|---|---|---|---|
| **短／中時距滯後值** | 6 | `lag_0h`, `lag_1h`, `lag_3h`, `lag_6h`, `lag_12h`, `lag_24h` | `AQX_P_432` 逐時收集（可由 `AQX_P_13` 日更回補補強） | `lag_0h..lag_6h` 可達（缺槽維持 `NaN`） | 全數可達（實際缺測維持 `NaN`） |
| **長時距滯後值** | 2 | `lag_48h`, `lag_168h` | 需涵蓋 `[origin-168h, origin]` 共 **169 個整點時槽** | **缺失 → 維持 `NaN`（絕不 forward-fill 或補 0）** | 累計滿 48h／168h（或以 `AQX_P_13` 離線回補）後完整填充 |
| **滯後缺值旗標** | 8 | `lag_{0,1,3,6,12,24,48,168}h_is_missing` | 與上述 8 個滯後值一對一對應（`0.0`／`1.0`） | 缺失槽明確標為 `1.0` | 實際缺測明確標為 `1.0` |
| **滾動統計窗** | 20 | `roll_{3,6,12,24}h_{mean,std,min,max,valid_count}` | 僅使用 `origin-23h .. origin` 內之因果有效觀測 | 隨實際有效筆數計算（單筆時 `std=NaN`） | 完整計算（缺槽不補 0） |
| **週期時間特徵** | 6 | `hour_{sin,cos}`, `dow_{sin,cos}`, `month_{sin,cos}` | 僅由 `origin_at_utc` 轉 `Asia/Taipei` 決定性計算 | 6/6 有限值 | 6/6 有限值 |
| **合計** | **42** | **`w3.features.v1`** | **僅 W1 官方測站逐時 PM2.5（零 W3 Test、零未來資料）** | **`ready_with_missing_long_lags`**（訓練期 Imputer 處理 NaN，API 明示長時距缺漏限制） | **`ready_full_lags`** |

### 3.2 本次稽核修正之關鍵對接缺口

1. **修正 48h／168h 回看截斷問題**：既有 `AirGuardAPIService.run_forecast()`／`estimate_activity()` 原僅向工具請求 `hours=48`（`RuleOnlyPlanner` 僅請求 `24`），且 `HourlyObservationStore.get_fused_history()` 上限原為 `168` 槽（`origin-167h .. origin`），會導致即使 PostgreSQL 存滿 7 天資料仍永遠截斷 `lag_48h` 與 `lag_168h`。現已升級為：
   - `HourlyObservationStore.get_fused_history()`（SQLite 與 PostgreSQL 同步）支援最高 **`W3_FULL_LAG_LOOKBACK_SLOTS = 169`** 槽（涵蓋 `[origin-168h, origin]` 含兩端點）。
   - `run_forecast()`、`estimate_activity()` 與 `RuleOnlyPlanner` 統一請求 `hours=168`（維持公開 API `1..168` 契約不變），`LiveW1W3ToolProvider.fetch_pm25_history()` 遇 `hours>=168` 且使用 `hourly_store` 時自動取滿 169 槽。
   - 若推論時 `lag_48h` 或 `lag_168h` 仍缺漏，`run_forecast()` 會在 `limitations` 透明揭露，絕不 forward-fill 或補 0。
2. **UTC 整點對齊之 168h 留存清理不變條件（保障 `lag_168h` 絕不提前刪除）**：
   - `collect_aqx_p432_payload_once()`、`backfill_aqx_p13_payload_once()` 與 `w6c2_hourly_ingest.py` 統一透過 `compute_observation_prune_cutoff_utc()` 將觀測清理界線對齊 UTC 整點：**`floor_utc_hour(retrieved_at_utc) - timedelta(hours=prune_retention_hours)`**。
   - 因此即使收集器於非整點（如 `12:20 UTC` 或 `12:59 UTC`）執行 `--prune-retention-hours 168`，清理界線仍為 `origin - 168h`（即 7 天前 `12:00 UTC`），完整保留 `[origin-168h, origin]` 全部 169 個時槽（`lag_168h` 必留存），並嚴格刪除 `origin - 169h` 及更舊觀測以防止儲存無界成長；30 天稽核留存（`--prune-audit-retention-days 30`）維持獨立計算。
   - **明確區分部分就緒與完整 169 槽就緒**：`ready_with_missing_long_lags` 屬於 6–168h 期間的寬容部分特徵就緒（缺失之 `lag_48h`/`lag_168h` 維持 `NaN` 與缺值旗標，絕不 forward-fill 或補 0），唯有連續累積滿 7 天且留存不提前刪除 `lag_168h` 時，始能穩定維持 `ready_full_lags`（`all_stations_full_169h_lags_ready=true`）。
3. **新增獨立 42 維特徵就緒驗證契約（`--mode verify-42-features`）**：
   - 呼叫 `assess_six_station_42_feature_readiness()`，直接自 SQLite／PostgreSQL 讀取 169 槽並呼叫真實 `extract_origin_features()`，輸出四級可觀察狀態：
     - **`failed`**（exit `1`）：任一站缺資料、最新觀測過期（牆鐘或整點年齡 `> 2.0h`）或契約異常。
     - **`blocked_warmup`**（exit `2`；帶 `--allow-warmup-exit-zero` 回 `0` 但明示 `all_stations_42_features_ready=false`）：6/6 站皆新鮮（`<= 2.0h`）但至少一站 24h 有效歷史 `< 6` 筆。
     - **`ready_with_missing_long_lags`**（exit `0`）：6/6 站均通過新鮮度 `<= 2.0h`、`valid_history_24h >= 6` 與 42 維因果組裝，但至少一站缺 `lag_48h`／`lag_168h`（以 `NaN + is_missing=1.0` 誠實呈現）。
     - **`ready_full_lags`**（exit `0`）：6/6 站均滿足新鮮度、歷史筆數與全部 8 個滯後值（含 `lag_48h`、`lag_168h`）。
   - 所有輸出強制標註 `forward_fill_used=false`、`missing_filled_with_zero=false`、`w3_test_split="sealed_not_evaluated"`、`ml_live_verified=false`、`db_connectivity_only_does_not_imply_live_ml_ready=true`。

---

## 4. Phase 2 實際雲端啟用：Owner 最少操作清單（目前全項 HOLD）

> **進入前提**：本 PR 完成 ChatGPT Code Review 並合併至 `main`，且 Owner 明確書面核准以下各步驟。

### Step 1｜建立 Neon Free 專案（Owner 核准後手動操作）
1. 登入 Neon Console，確認使用 **Free Plan（$0／月）**、不綁付費附加元件、選擇 **`aws-us-east-1`**（對應 Vercel `iad1`）。
2. 建立專案（例如 `airguard-ai-g3-hourly`）與預設分支 `main`、資料庫 `airguard`。
3. 僅在 Owner 本機受控環境暫存管理連線，切勿貼入聊天室、PR 或公開檔案。

### Step 2｜初始化 Schema 並建立三組最小權限角色
1. 於 Neon SQL Editor 參考 [`docs/sql/w6c2b_postgres_least_privilege.sql`](sql/w6c2b_postgres_least_privilege.sql) 建立 `airguard_migrator`、`airguard_collector`、`airguard_api_reader`（使用三組獨立高熵密碼）並執行 `REVOKE CREATE ON SCHEMA public FROM PUBLIC` 與 `GRANT USAGE, CREATE ON SCHEMA public TO airguard_migrator`。
2. 以 `airguard_migrator`（Direct TLS、`sslmode=require`）執行一次性冪等建表：
   ```powershell
   $env:AIRGUARD_MIGRATOR_DATABASE_URL = "<OWNER_LOCAL_MIGRATOR_DIRECT_TLS_DSN>"
   py -c "import os; from airguard.postgres_store import PostgresHourlyObservationStore; s = PostgresHourlyObservationStore(os.environ['AIRGUARD_MIGRATOR_DATABASE_URL'], auto_migrate=True); print(s.ensure_schema()); s.close()"
   ```
3. 回到 SQL Editor 套用 [`docs/sql/w6c2b_postgres_least_privilege.sql`](sql/w6c2b_postgres_least_privilege.sql) 第 3、4 節之 `GRANT`/`REVOKE` 授權（確認 `airguard_collector` 無 DDL、`airguard_api_reader` 無法寫入或讀取 `hourly_ingest_audit`）。
4. 執行雙連線並行異值寫入檢核（驗證 `airguard_collector` Direct TLS 連線下 `pg_advisory_xact_lock` 與衝突降級為 `invalid` 正常運作）。

### Step 3｜安全設定 `airguard_collector` 高熵密碼與手動單次真實收集測試（確認初期呈現 `blocked_warmup`）
1. 在本機安裝隔離依賴檔 [`requirements-g3-setup.txt`](../requirements-g3-setup.txt)（含 `PyNaCl==1.6.2` 與 `psycopg[binary]==3.3.6`，**嚴禁加入 Lite Production**）：
   ```powershell
   py -m pip install -r requirements-g3-setup.txt
   ```
   並於 Neon Console 確認 Compute Endpoint ID 與 Direct Host（路徑：**Project `frosty-brook-48819243` → Branches → `br-wispy-mud-blqmvv4e` → Overview／Compute**；已核准端點 ID 為 `ep-icy-credit-blhqoaeb`、正式 Direct Host 為 `ep-icy-credit-blhqoaeb.c-17.us-east-1.aws.neon.tech`；僅核對公開端點元資料，**切勿**將含密碼之連線字串貼入聊天或公開文件）。
2. 使用經公開審查的安全遮罩工具 [`scripts/w6_realml_g3_neon_collector_setup.py`](../scripts/w6_realml_g3_neon_collector_setup.py)（不接受 `--dsn`/`--password` 參數、強制驗證 `neon.project_id`／`neon.branch_id`／Endpoint ID 與精確 Direct Host、僅改 `airguard_collector` 密碼、僅使用官方 PyNaCl `SealedBox` 加密上傳至硬鎖定倉庫 `sam052003/AirGuard-AI`）：
   ```powershell
   # 先執行唯讀檢查（不改密碼、不上傳 Secret）
   py scripts/w6_realml_g3_neon_collector_setup.py --dry-run-audit-only

   # 確認無誤後執行正式設定（遮罩貼入 neondb_owner Direct TLS DSN，自動加密上傳 AIRGUARD_COLLECTOR_DATABASE_URL）
   py scripts/w6_realml_g3_neon_collector_setup.py
   ```
   - **失敗恢復協議與不確定 PUT 對帳**：若密碼輪替後發生驗證或 GitHub Secret 上傳失敗，工具預設自動執行安全回滾（`ALTER ROLE airguard_collector WITH PASSWORD NULL`），輸出脫敏恢復狀態（`remote_secret_confirmed=false`、`rollback_succeeded=true`）。若屬網路逾時等不確定狀態（遠端 GitHub Secret 可能已寫入但本機未收到回應），回滾後請先於 GitHub Repository Secrets 核對／停用可能過期的 `AIRGUARD_COLLECTOR_DATABASE_URL`，確認網路與權限無誤後再冪等重跑；若日後已存在正式運行中之 Collector 密碼，請審慎確認後才輪替。
   - 完成後確認 GitHub Repository Secrets 已具備：
     - `MOENV_API_KEY`
     - `AIRGUARD_COLLECTOR_DATABASE_URL`（`airguard_collector` 的 **Direct TLS** 連線字串，`sslmode=require`）
2. 確認 GitHub Actions 額外預算仍維持 **`$0`**。
3. 手動專用工作流 [`.github/workflows/w6-realml-g3-hourly-collector.yml`](../.github/workflows/w6-realml-g3-hourly-collector.yml) 僅保留 `workflow_dispatch`（**零 `schedule:`**，內建 Neon Direct TLS 預檢、最小權限 `AIRGUARD_POSTGRES_AUTO_MIGRATE=false` 與脫敏 Job Summary），待本 PR 審查合併且 Owner 確認後始可手動執行。
4. 手動觸發一次 `workflow_dispatch`（勾選 `allow_cold_start_warmup=true`）：
   - 預期結果：`ingestion_status="passed"`（6/6 寫入）、`ml_readiness_status="blocked_warmup"`、`verify-42-features` 回 `overall_status="blocked_warmup"`（`all_stations_42_features_ready=false`）——確認初期不足 6 筆時**絕不冒充 Live ML Ready**。

### Step 4｜經 Owner 另行核准後啟用每小時排程並驗證 6h+ 暖機
1. 確認單次寫入、三角色隔離與費用配額皆正常後，再由 Owner 獨立核准解除 `schedule:`（改採離峰單一每小時 `cron: "23 * * * *"`）。
   - **2026-12-25 排程未觸發診斷與最低額度修復**：PR #57 於 `11:43Z` 首次由手動工作流加入 `cron: "20 * * * *"` 後，`12:20Z`–`15:20Z` 共 4 個時槽均未見 `event=schedule` 觸發（GitHub Actions 新註冊排程未同步／`:20` 整十分鐘佇列高峰略過）。本修復將排程改為非整十離峰 **`23 * * * *`** 以強制 GitHub Actions 重新註冊排程，並修正 `verify-42-features` 步驟條件為 `if: (success() || failure()) && steps.collect.outcome == 'success'`，確保暖機期間即使 `verify-readiness` 誠實回傳 `exit 2 (blocked_warmup)` 仍持續產出 42 維特徵驗證報告。
   - **配額影響評估（維持嚴格 1 次／小時，不加倍 Cron）**：
     - **GitHub Actions**：維持 `720 次／月`（`+0` 次／月；公開倉庫免費 Runner `$0`；即便以每次 `~0.7 分鐘` 計僅 `~504 分鐘／月`）。若加倍為每小時 2 次將倍增至 `1,440 次／月`（`~1,008 分鐘／月`）卻不會增加任何新的小時觀測槽。
     - **Neon Free（`0.5 GB` 儲存／`100 CU-hours／月` 算力）**：每次喚醒執行 `~10s`＋5 分鐘自動休眠約 `~5.2 分鐘／小時`，於 `0.25 CU` 下月耗約 `~15.6 CU-hours／月`（`+0` 增幅，遠低於 `100 CU-hours／月` 上限）；加倍為每小時 2 次將使月算力倍增至 `~31.2 CU-hours／月` 且毫無必要，故嚴格維持單一每小時排程。
2. 累計至少 6–8 小時後，執行不勾選 `allow_cold_start_warmup` 的手動或排程檢核，確認臺中六站 `28,29,30,31,32,88` 皆達成：
   - `ingestion_status="passed"`、`ml_readiness_status="passed"`（`ml_history_ready=true`）
   - `verify-42-features` 達成 `all_stations_42_features_ready=true`（初期為 `ready_with_missing_long_lags`，累計滿 7 天或補入歷史後進入 `ready_full_lags`）。
3. 只有 G3 資料庫＋排程＋六站 42 維特徵就緒皆在雲端實測通過，且與隔離 Canary 聯測無誤後，才向 Owner 提出 **G4（7-Case Live ML Smoke ＋ 永久私有模型儲存 ＋ Production 切流）** 之獨立授權申請。

---

## 5. 異常停止、回滾與 G1 短期 Release 清理提醒

1. **排程／配額異常立即 Fail-Closed**：
   - 若 Neon CU-hours／Storage／Egress 或 GitHub Actions 免費額度達 80% 告警，或 MOENV 連續異常，立即至 GitHub Actions **Disable** Collector Workflow；既有 Lite Production（`air-guard-ai`、`air-guard-ai-pm7m`）完全不受影響。
2. **短期 G1 私有 Release 清理順序提醒（最遲 `2026-12-29`）**：
   - 目前 G2 隔離 Canary（`airguard-w3-ml-canary`）使用短期 Private Release `w3-g1-parity-20261222`。
   - 依安全順序：**先停用／撤銷 Canary PAT 與刪除或凍結一次性 Canary，再刪除 `sam052003/airguard-w3-private-verify` 的 Release `w3-g1-parity-20261222`**，避免誤讓運行中的 Canary 冷啟動失敗；嚴禁將該短期 Release 當作長期 Production 模型來源。
