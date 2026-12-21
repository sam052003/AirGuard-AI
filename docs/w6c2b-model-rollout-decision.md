# AirGuard AI｜W6c2b 真實 W3 模型上線前 Release Candidate 決策與簽核文件

**對應 Issue**：`#34`（W6c2b1｜真實 W3 模型上線前 Release Candidate 準備）  
**最後更新**：2026-12-21  
**目前階段**：**W6c2b1 Release Candidate 離線／CI 驗證完成，待專案負責人核准後始進入 W6c2b2 正式雲端部署**

> **誠實驗證聲明（絕不混用或誇大）**：
> - `real_w3_linux_py312_abi_parity`：**`blocked`**（本機 Windows 開發環境無 Docker／WSL2／Podman；真實 `.joblib` 模型檔嚴格維持 Git-ignored 未上傳至任何外部平台；絕不以合成測試冒充真實 W3 ABI 一致性）。
> - `vercel_real_ml_function_size`：**`not_run`**（為保護既有 Production Lite API 與 Preview 穩定，未將 `[ml-cpu]` 或 `.joblib` 寫入 Production 部署；`scripts/w6c2b_preview_ml_bundle_check.py` 僅量測隔離 Linux Python 3.12 虛擬環境依賴與保守規劃體積）。
> - `postgres_store_ci_verified`：**`passed`（GitHub Actions 暫時性 PostgreSQL 16 容器實測，無建立任何正式雲端資料庫）**。
> - `hourly_collector_offline_verified`：**`passed`（離線單次收集與回補 CLI，`scheduler_enabled=false`，倉庫內零自動 Cron／Schedule）**。
> - `ml_live_verified`：**`not_run`**｜`external_llm_verified`：**`not_run`**｜`w3_test_split`：**`sealed_not_evaluated`**。
> - **本階段零 Production 變更**：未修改 Vercel Production Secrets／環境變數、未註冊任何外部付費服務、未建立正式雲端資料庫、未啟用任何定時排程、亦未公開任何 `.joblib` 模型檔案。

---

## 1. W6c2b1 全部 Gate 實測與阻擋狀態總覽

| Gate 項目 | 狀態 | 證據與限制說明 |
|---|---|---|
| **真實本機 W3 六站模型核驗** | **`passed`（本機核實）** | `models/w3_taichung6/` 54/54 檔與 18/18 最佳模型 SHA256 完整通過（原始 Manifest SHA `c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced`、精選 18 檔 SHA `15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa`、模型版本 `w3-v1-f25afb32-ffca6a0b`、Frozen Split SHA `ffca6a0b446d7ea68298eef9f64c5fca0546f568ab92e47b5fdb368bb96c6b92`、`w3.features.v1` 42 維特徵、`test_excluded=true`） |
| **`real_w3_linux_py312_abi_parity`** | **`blocked`** | 本機 Windows 11 僅安裝 Python `3.14.3`，無 Docker／WSL2／Podman，且禁止將真實 `.joblib` 上傳至公開 GitHub Actions；須由負責人於本機安裝 Docker／WSL2 或核准私有 Linux Python 3.12 環境執行 §2.2 指令解除阻擋 |
| **`linux_py312_cpu_ml_and_postgres_venv_capacity`** | **`passed`（CI Linux 3.12 實測）** | 以 `[ml-cpu]`（`xgboost-cpu==3.2.0`，零 `nvidia-*`）＋ `[postgres]`（`psycopg-binary==3.3.6`）於乾淨 `ubuntu-latest` Python 3.12 venv 實測套件體積、合成 18 模型載入與 Lite 無選配套件啟動隔離（見 §3） |
| **`vercel_real_ml_function_size`** | **`not_run`** | 未實測 Vercel 實際部署打包後 ML Function 大小；現行 Vercel Production 與 Preview 維持 Lite `[project].dependencies` 且兩專案 Preview 皆為 `READY` |
| **`postgres_hourly_store_adapter`** | **`passed`（單元＋CI 真實 PostgreSQL 16 `[ml-cpu,postgres]` 實測）** | `src/airguard/postgres_store.py` 實作 `HourlyObservationStore` Protocol，具備延遲載入 `psycopg`、畸形 DSN 全防呆不阻斷啟動、非本機強制 TLS（`sslmode>=require`）、有限連線與查詢逾時、有界重試、`pg_advisory_xact_lock` 邏輯時槽序列化鎖（防止並行異值漏記衝突稽核）、`ON CONFLICT DO NOTHING` 並行冪等寫入、`auto_migrate=false` 唯讀角色分離、零憑證洩漏 fail-closed HTTP 503，並於目標 `[ml-cpu,postgres]` 環境之真實 PostgreSQL 16 證實與 SQLite 100% 契約一致 |
| **`aqx_p432_single_shot_collector`** | **`passed`（離線 Fixture 實測，排程停用）** | `src/airguard/hourly_collector.py` ＋ `scripts/w6c2b_hourly_collector.py` 重用 W1 `parse_aqi`/`parse_hourly_pm25` 與 `aqi_record_to_hourly_pm25_observation()`；嚴格於 HTTP 回應完成後採樣 `retrieved_at_utc` 確保 `as_of` 因果性；僅收臺中 6 站當小時 `observed_pm25_ug_m3`（絕不取 AQI 或 `pm2.5_avg`），拒收未來／過期／錯單位／非整點，保留重送衝突稽核並支援 `168h` 觀測＋`30d` 稽核有界清理 |
| **`ml_live_verified` / `external_llm_verified` / `w3_test_split`** | **`not_run` / `not_run` / `sealed_not_evaluated`** | 嚴格維持未驗證／密封狀態，直到 W6c2b2 完成雲端正式驗收 |

---

## 2. 真實 W3 18 模型 Linux Python 3.12 ABI 驗證狀態與解阻路徑（Task 1）

### 2.1 目前本機基線證據（Windows Python `3.14.3`）

- 原始 54 檔封包：`models/w3_taichung6/bundle_manifest.json`（SHA256：`c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced`，磁碟 `73.75 MiB`）
- 匯出 18 檔最小封包：`selected_manifest_sha256 = 15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa`（磁碟 `12.73 MiB = 13.35 MB`，估算解壓 `41.00 MiB = 42.99 MB`）
- 涵蓋 6 座臺中測站（`28` 豐原、`29` 沙鹿、`30` 大里、`31` 忠明、`32` 西屯、`88` 臺灣大道）× `1/3/6h` ＝ 18 組（10 XGBoost ＋ 5 Ridge ＋ 3 Random Forest），冷啟動載入 `685.95 ms`、單站平均推論 `32.64 ms`、Peak RSS `356.34 MiB`（各站詳細基準見 [docs/w6c2-model-runtime-and-storage.md](w6c2-model-runtime-and-storage.md) §2.1）。

### 2.2 為何維持 `blocked` 與兩種合法解阻方案

本機 Windows 11 經核查無 `docker`、`podman` 或 WSL2 Linux 發行版，且依據 `AGENTS.md` 安全紅線不得將私有 `.joblib` 上傳至公開倉庫或未授權雲端。負責人可在進入 W6c2b2 前擇一執行：

1. **方案 1（推薦、零外部傳輸）**：於本機啟用 Docker Desktop 或 WSL2（Ubuntu + Python 3.12），掛載唯讀工作區執行既有 `scripts/w6c2_model_linux_parity.py --mode verify-parity --require-linux-py312`（完整命令見 [docs/w6c2-model-runtime-and-storage.md](w6c2-model-runtime-and-storage.md) §2.2）。
2. **方案 2（私有 Linux Runner / 私有容器）**：經負責人核准將精選 18 檔上傳至私有受控儲存（Private GitHub Release Asset 或 Private Vercel Blob），於私有 Linux Python 3.12 環境拉取並核對 SHA256 後執行同一指令；若跨次版本（3.14 → 3.12）反序列化失敗或誤差超過 `1e-4 μg/m³`，須以既有 Frozen Split Manifest（`ffca6a0b...`）與隨機種子 `42` 在 Linux Python 3.12 重新訓練匯出並重新簽署 SHA256（嚴格維持 Test 密封）。

---

## 3. CPU-only ML 部署容量區分與託管選型比較（Task 2 & Task 5）

### 3.1 三組體積指標嚴格區分（絕不以估計值冒充 Vercel 實測）

| 指標層級 | 狀態 | 數值（Linux x86_64 Python 3.12） | 誠實邊界 |
|---|---|---|---|
| **A. 隔離 Linux venv 實測套件體積** | **CI 實測** | `ubuntu-latest` Python 3.12 乾淨 venv 安裝 `[ml-cpu,postgres]`（核心 API ＋ `scipy`/`numpy`/`scikit-learn`/`xgboost-cpu==3.2.0`/`joblib` ＋ `psycopg-binary==3.3.6` ＋ `src/airguard + api/`，**`nvidia-* = 0.00 MiB`**）合計 **`302.95 MiB`**；合成 18 模型冷載 `41.01 ms`、單站平均推論 `13.45 ms`、Peak RSS `155.73 MiB`（見 CI `w6c2b-linux-py312-preview-ml-bundle-check.json` artifact） | 來自乾淨 `ubuntu-latest` Python 3.12 venv 實測，**不等於 Vercel Serverless Function 打包後體積** |
| **B. 真實 W3 精選 18 模型體積** | **本機實測** | 磁碟壓縮 **`12.73 MiB`（`13.35 MB`）**／估算解壓 **`41.00 MiB`（`42.99 MB`）**；合併指標 A 保守規劃總計 **`315.68 MiB`**（磁碟）／**`343.95 MiB`（`360.66 MB` 解壓估算）**，距 Vercel Standard **`500 MB`** 上限餘裕 **`139.34 MB`**（`vercel_large_functions_5gb_beta_assumed=false`） | 規劃加總仍須經 W6c2b2 實際 Vercel Preview 打包確認 |
| **C. 實際 Vercel 部署 ML Function 體積** | **`not_run`** | **待 W6c2b2 核准後於隔離 Preview 實測** | W6c2b1 不修改 Production 依賴、不假設 5 GB Large Functions Beta 已開啟 |

> **Lite 啟動隔離驗證**：`scripts/w6c2b_preview_ml_bundle_check.py` 透過子行程遮蔽 `xgboost` 與 `psycopg`，實證現行 Lite FastAPI 在未安裝 ML 與 Postgres 套件下仍可正常啟動並回傳 `GET /api/v1/health` HTTP 200。

### 3.2 推論託管架構比較：既有 Vercel 後端 vs 獨立 Linux 推論服務

| 評估維度 | 方案 A：既有 Vercel Python 3.12 後端（`air-guard-ai-pm7m` ＋ `[ml-cpu]` ＋ 私有模型 Asset） | 方案 B：獨立無狀態 Linux Python 3.12 容器推論服務（如 Google Cloud Run / Fly.io） |
|---|---|---|
| **打包容量上限** | 2026-12 Vercel Standard Python 未壓縮上限為 **500 MB**（Large Functions 5 GB 屬可選 Public Beta，不預設啟用）。使用 `xgboost-cpu==3.2.0` 移去 ~300 MB CUDA 輪子後，規劃餘裕約 `150 MB`，但仍須於隔離 Preview 實測確認 | **無 500 MB Serverless 限制**，可直接鎖定 Python 3.12 Linux 基礎映像與精選 18 模型 |
| **冷啟動與記憶體** | Fluid Compute 受專案預設記憶體（Hobby 2 GB）與冷啟動載入模型影響（需實測由私有儲存快取至 `/tmp` 或隨包載入之冷啟動耗時；注意 `/tmp` 僅作模型唯讀快取，**不可作資料持久庫**） | 可指定 512 MiB–1 GiB 記憶體，冷啟動可預測，但需管理跨平台網路呼叫與金鑰驗證 |
| **費用估算（月）** | **`$0 / 月`**（維持既有雙 Vercel Hobby 專案 ＋ 私有 GitHub Release Asset） | 免費額度內 `$0 / 月`，但須**綁定外部雲端帳單與信用卡**，超出額度按 vCPU-s／請求計費 |
| **維運複雜度與安全** | 維持雙專案結構，僅需新增 `AIRGUARD_MODEL_MANIFEST_SHA256`、`AIRGUARD_MODEL_VERSION` 與私有資產 Token；單鍵 Instant Rollback | 增加第三個雲端平台、容器映像建置管線與服務間 mTLS／Token 驗證 |
| **建議決策** | **首選試點方案**：先於 W6c2b2 通過 Linux 3.12 ABI Parity 後，在受控 Preview 實測 `[ml-cpu]` Function 體積與冷啟動；若體積或冷啟動超標，再退回方案 B | **備援方案**：當 Vercel 500 MB／冷啟動實測不達標時啟用 |

---

## 4. 逐時 PM2.5 持久資料庫與收集排程選型比較（Task 3 & Task 4）

### 4.1 資料庫容量需求、有界 Retention 規劃、最小權限分工與候選方案比較（W6c2b1 未建立任何正式雲端資料庫）

- **有界 Retention 政策（正式排程啟用前必填）**：
  - 單次離線執行（`scripts/w6c2b_hourly_collector.py`）預設 `--prune-retention-hours=None`、`--prune-audit-retention-days=None` 以利開發回放。
  - **正式每小時排程必須顯式加上有界清理參數**：`--prune-retention-hours 168 --prune-audit-retention-days 30`（程式內強制保護下限：觀測留存不可低於 `168h`、稽核日誌不可低於 `7 天`，避免誤刪最近 7 天推論歷史或稽核證據）。
  - **有界穩態體積估算**（啟用 `168h` 觀測 ＋ `30d` 稽核清理）：臺中 6 站 × 168h × 2 來源 ≈ `2,016` 筆觀測 ＋ 30 天每小時 6 站寫入／回補 ≈ `~10,000–21,600` 筆 `hourly_ingest_audit` 稽核列，含索引穩態 **`< 10 MB`**（低於 Neon 1 GB 之 1%）。
  - **無清理之無界成長警戒**：若未啟用清理，一年將累積 `~52,560` 筆 `AQX_P_432` ＋ `~52,560` 筆 `AQX_P_13` 觀測與 `~105,000+` 筆稽核列（約 `40–60 MB／年`），因此 W6c2b2 啟用排程時**強制要求**同時啟用雙表有界 Retention。

- **PostgreSQL 最小權限角色與 Schema Migration 分工（W6c2b2 正式上線前必做）**：
  - 目前 CI 暫時性 PostgreSQL 16 使用單一測試帳號並預設 `auto_migrate=True`；正式環境上線前必須拆分三組最小權限資料庫角色：
    1. **Migration Admin 角色（僅部署／維護期手動使用）**：具 `CREATE TABLE`／`CREATE INDEX` 權限，於受控部署步驟單獨執行 `ensure_schema()` 套用 `hourly_store_schema_migrations`，不掛載於線上 API 或常駐排程。
    2. **Collector Writer 角色（每小時收集排程專用）**：僅授與 `hourly_pm25_observations` 與 `hourly_ingest_audit` 之 `SELECT, INSERT, DELETE` 權限（無 `CREATE`/`DROP`/`ALTER` DDL 權限），執行期設定 `AIRGUARD_POSTGRES_AUTO_MIGRATE=false`。
    3. **API Runtime Read-Only 角色（Vercel 後端 `AIRGUARD_DATABASE_URL` 專用）**：僅授與 `hourly_pm25_observations` 之 `SELECT` 唯讀權限，設定 `AIRGUARD_POSTGRES_AUTO_MIGRATE=false`；即使後端行程遭入侵亦無法竄改或刪除歷史觀測與稽核表。
  - 並須於 W6c2b2 實測所選託管庫（如 Neon Pooled vs Direct Connection）對 transaction-scoped `pg_advisory_xact_lock` 與 `statement_timeout` 之連線池相容性（Neon Transaction Pooler 須於單一 transaction 內完成鎖定與提交，與現行 `with conn.transaction():` 設計相符，仍須實機核對）。

| 評估維度 | 方案 A：Neon Free PostgreSQL（推薦） | 方案 B：Supabase Free PostgreSQL | 方案 C：自建／付費 Managed Postgres |
|---|---|---|---|
| **免費儲存與運算配額** | **1 GB 儲存、100 CU-hours／月**（單一 0.25 CU 實例可支撐連續運作或頻繁喚醒） | **500 MB 儲存**，免費層專案**閒置 7 天會自動暫停（Pause）** | 依雲端供應商約 `$7–$15 / 月` 起 |
| **閒置休眠與連線行為** | 閒置 5 分鐘自動 Scale-to-Zero，冷喚醒約 `0.5–1.5s`；`PostgresHourlyObservationStore` 已內建 `connect_timeout=5s`、`statement_timeout=5000ms` 與有界重試，逾時安全降級 HTTP 503 | 若每小時收集器停擺逾 7 天即自動暫停需手動喚醒；附帶專案不需要之 Auth／Realtime 元件 | 無休眠冷啟動，但產生固定月費 |
| **TLS 與憑證安全** | 原生支援 `sslmode=require`；本專案僅於後端 Server 環境變數設定 `AIRGUARD_DATABASE_URL`（前端零存取） | 支援 `sslmode=require`（Transaction Pooler 須注意 prepared statements） | 支援 TLS |
| **成本** | **`$0 / 月`**（不需綁卡） | **`$0 / 月`** | 付費（非本課程專題必要） |

### 4.2 每小時 `AQX_P_432` 收集排程方案比較（**W6c2b1 全數維持停用**）

| 評估維度 | 方案 A：GitHub Actions `on.schedule`（每小時一次，推薦） | 方案 B：Vercel Schedules（2026-12 Public Beta） | 方案 C：傳統 Vercel Cron Jobs |
|---|---|---|---|
| **頻率與免費配額** | 每小時一次 ≈ **`720 次／月`**；每次執行 `scripts/w6c2b_hourly_collector.py --mode collect-once --live` 約 20–40 秒，公開倉庫免費／私有倉庫遠低於 2,000 分鐘上限 | Hobby 方案支援最快 15 分鐘間隔、最多 15 分鐘 jitter、每團隊 5,000 次／月（720 次／月約佔 14.4%）；**目前仍屬 Public Beta** | **Hobby 方案僅支援每日一次**，**無法滿足 W3 `<= 2.0h` 逐時新鮮度門檻**（每小時需升級 Pro `$20/月`） |
| **新鮮度與 Jitter 數學分析** | 環境部 `AQX_P_432` 通常於每小時 `:05–:15` 發布；排程於 `:20` 觸發即使加上尖峰 15 分鐘 jitter（`:35`），寫入後牆鐘延遲為 `0.58h`、下次寫入前最長 `1.58h <= 2.0h`。若漏跑 1 輪達 `2.58h > 2.0h`，W3 `/forecast` 自動 fail-closed 回傳 `503 stale_observations` | 同樣有最多 15 分鐘 jitter，延遲分析相同；需額外暴露受控 HTTP 觸發端點 | 不適用（日更延遲可達 24h） |
| **安全暴露面** | **零公開寫入 HTTP 端點**：由受控 CI Runner 直接呼叫 `MOENV_API_KEY` → `PostgresHourlyObservationStore`（TLS 連線） | 需新增受控內部 HTTP Ingest Route（見 §4.3 防護規格） | 同左 |
| **W6c2b1 狀態** | **未提交 `on.schedule`（已由自動化測試防呆驗證）** | **未提交 `schedules`（`vercel.json` 已測試防呆）** | **未提交 `crons`** |

### 4.3 若未來採 HTTP 觸發收集之安全規格（W6c2b1 刻意不實作公開寫入路由）

若負責人於 W6c2b2 選擇 Vercel Schedules 而非 GitHub Actions 直連寫入，任何 HTTP 收集端點**嚴禁開放未認證公開寫入**，必須強制實作：
1. **伺服器對伺服器簽章認證**：`Authorization: Bearer <INGEST_TOKEN>` 或 HMAC-SHA256 請求簽章（常數時間比對）。
2. **防重放與冪等**：驗證 `X-AirGuard-Timestamp`（±120 秒內）、單次 Nonce 與 `Idempotency-Key`。
3. **伺服器端自行拉取官方來源**：HTTP 端點**不接受呼叫端直接傳入任意 PM2.5 數值**，而是觸發伺服器本身呼叫官方 `MOENVClient` 驗證後寫入，徹底封閉資料投毒面。
4. **獨立嚴格 Rate Limit**：限制每 10 分鐘最多 2 次寫入觸發。

---

## 5. 系統安全界線與緊急回滾方案

### 5.1 不可動搖之安全紅線（已由自動化負向矩陣覆蓋）

1. **官方 AQI ≠ 模型 PM2.5 ≠ 暴露指數**：`AQX_P_432` 收集器僅取當小時 `observed_pm25_ug_m3`；缺值／異常維持 `None`，絕不拿 `official_aqi`、`pm2.5_avg` 或 `0` 填補。
2. **時間與新鮮度不可鬆綁**：牆鐘延遲 `<= 2.0h`、整點年齡 `0..2h`、近 24h 有效觀測 `>= 6` 筆、嚴格排除未來發布／未來可得資料與 `as_of` 回放洩漏。
3. **模型信任根與資料分離**：非合成模型強制鎖定 64 位 `AIRGUARD_MODEL_MANIFEST_SHA256` 與 `AIRGUARD_MODEL_VERSION`；資料庫無法連線或 DSN 無效時，Live 端點 fail-closed 回傳 HTTP 503 且絕不洩漏密碼，Synthetic Demo 與 `/api/v1/health` 不受影響。
4. **保留既有雲端驗收不退化**：維持 `AIRGUARD_DATA_MODE=synthetic_demo` 預設值，保護 W6a `synthetic_only`（10/10）與 W6b `moenv_only`（6/6）。

### 5.2 60 秒緊急回滾至 W6b2 步驟

若 W6c2b2 上線後發生異常（模型錯誤、冷啟動超時、DB 連線異常或配額告急）：
1. **停用收集排程**：關閉 GitHub Actions Schedule 或移除排程觸發。
2. **切斷模型與資料庫變數**：於 `air-guard-ai-pm7m` 移除 `AIRGUARD_MODEL_BUNDLE_DIR`、`AIRGUARD_MODEL_MANIFEST_SHA256`、`AIRGUARD_DATABASE_URL`，並執行 Vercel **Instant Rollback** 至已驗證之 W6b2 Lite Deployment。
3. **驗證回滾**：手動觸發 `.github/workflows/w6a-cloud-smoke.yml`（`profile=synthetic_only`）與 `.github/workflows/w6b-live-moenv-smoke.yml`（`profile=moenv_only`），確認 Synthetic Demo 10/10 與 Live MOENV GET 正常，且 Live `/forecast` 誠實回傳 `503 unavailable`。

---

## 6. W6c2b2 正式上線前負責人簽核清單（7 項缺一不可）

在專案負責人逐項核准並親自完成前，**禁止**將任何真實 W3 模型、雲端資料庫或每小時排程部署至 Production：

- [ ] **簽核 1 — 真實 W3 18 檔 Linux Python 3.12 ABI Parity 實測通過**：於 Linux Python 3.12 容器跑完 `scripts/w6c2_model_linux_parity.py --mode verify-parity --require-linux-py312`，18/18 數值誤差在容差內（`linux_py312_verified=true`），或經核准以原 Frozen Split 重產並重新簽署 SHA256。
- [ ] **簽核 2 — 核准私有模型資產存放方式與交付權杖**：選定私有 GitHub Release Asset 或 Private Vercel Blob 存放精選 18 檔（嚴禁公開 URL 或提交進 Git），並核定 `AIRGUARD_MODEL_MANIFEST_SHA256` 與 `AIRGUARD_MODEL_VERSION`。
- [ ] **簽核 3 — 核准推論託管平台並於隔離 Preview 實測實際打包體積與冷啟動**：確認採既有 Vercel 後端（`[ml-cpu]` 實測 `< 500 MB`、冷啟動與 RAM 可控）或改採獨立 Linux 容器服務。
- [ ] **簽核 4 — 核准雲端耐久 PostgreSQL 專案、最小權限角色與有界 Retention**：由負責人建立外部免費層資料庫（建議 Neon Free），依 §4.1 拆分 Migration Admin／Collector Writer／API Read-Only 三組角色（後端設 `AIRGUARD_POSTGRES_AUTO_MIGRATE=false` 與強制 `sslmode=require`），並於排程啟用 `--prune-retention-hours 168 --prune-audit-retention-days 30`。
- [ ] **簽核 5 — 核准每小時 `AQX_P_432` 收集排程並累計連續新鮮度 SLI**：啟用受控排程（建議 GitHub Actions Schedule），至少連續收集 `>= 6–24 小時` 確認臺中 6 站 `eligible_for_w3_ml=true`。
- [ ] **簽核 6 — 通過三套正式雲端 Smoke 驗收**：依序手動執行 `w6c-live-ml-smoke.yml`（鎖定 `--expected-model-version` 與目標站 `--expected-station-series-sha256`）、`w6b-live-moenv-smoke.yml`（`moenv_only`）與 `w6a-cloud-smoke.yml`（`synthetic_only`）全數綠燈後，始可更新 `ml_live_verified=passed`。
- [ ] **簽核 7 — 確認 W3 Test 繼續密封**：W6c2b 上線驗收全程不觸碰、不解封、不評分 W3 Test split（最終 Test 評分保留至期末報告階段經負責人獨立核准執行）。
