# AirGuard AI｜W6-RealML-G3 Cloudflare Workers Free 外部排程部署指南

本目錄提供可直接部署至 **Cloudflare Workers Free（`$0`／月）** 的 G3 每小時排程觸發器，對應 [`docs/w6-realml-g3-postgres-collector-runbook.md`](../../docs/w6-realml-g3-postgres-collector-runbook.md) 第 1.2 節與 Issue `#50`、`#40`。

> **重要誠實與安全聲明**：
> - **未經 Owner 明確授權不得自行部署**；部署全程維持 Cloudflare Free Tier（`$0`），每小時 1 次僅耗用 24 次／日（佔免費額度 100,000 次／日的 `0.024%`）與 1/5 個免費 Cron Trigger。
> - **Cloudflare 免費排程同屬 best-effort**（無自動重試、無絕對即時執行保證，**非完全 deterministic SLA**），僅作為與 GitHub 原生 `:27 UTC` 錯峰（`:35 UTC`）之免費獨立輔助排程器。
> - **`workflow_dispatch.inputs.trigger_source=external_cron` 為非可信自述欄位**，絕不可單憑此欄位判定排程成功；須通過四向交叉核對（見第 3 節）。
> - **嚴禁**在聊天室、Git、PR、Issue、Logs 或 README 中貼入或輸出任何 PAT、API Key 或資料庫 DSN。

---

## 1. 離線驗證（不需登入、不建立任何雲端資源）

於專案根目錄執行：

```powershell
# 1) 執行零相依 Node.js 離線單元測試（覆蓋 happy path、缺 Token、非 204、Timeout、HTTP 405 與零密鑰外洩）
node --test infra/cloudflare-g3-cron/test/worker.test.mjs

# 2) （選用）檢查 Wrangler 打包乾跑（不登入、不部署）
npx wrangler deploy --dry-run --config infra/cloudflare-g3-cron/wrangler.toml
```

---

## 2. Owner 最少安全部署步驟（僅 4 步，全程遮罩／OAuth，零 Token 進聊天室）

### Step 1｜建立最小權限 GitHub Fine-grained PAT（僅限本倉庫 Actions）
1. 登入 GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**。
2. **Repository access**：選擇 **Only select repositories** → 僅勾選 **`sam052003/AirGuard-AI`**。
3. **Permissions（Repository permissions）**：
   - **Actions**：**`Read and write`**（唯一允許寫入項目，供呼叫 `workflow_dispatch` API）。
   - 其餘所有項目（Contents、Metadata 除系統必選唯讀外、Secrets、Variables、Pull requests、Workflows 等）一律維持 **`No access`**。
4. 設定短期有效期限（建議 30–90 天），產生後暫存於本機安全密碼管理器（**絕不貼入聊天室或檔案**）。

### Step 2｜使用瀏覽器 OAuth 登入 Cloudflare Free 帳號
```powershell
npx wrangler login
```
確認帳號為 **Workers Free（`$0`）** 方案，不綁定或升級付費 Workers Paid。

### Step 3｜以遮罩互動介面寫入加密 Secret（零明文參數）
```powershell
Set-Location infra/cloudflare-g3-cron
npx wrangler secret put GITHUB_WORKFLOW_DISPATCH_TOKEN
```
依終端遮罩提示貼入 Step 1 的 Fine-grained PAT（輸入不會回顯，亦不寫入檔案或 Git）。

### Step 4｜部署 Worker（固定錯峰 `:35 UTC`，無公開 HTTP 端點）
```powershell
npx wrangler deploy
```
部署完成後於 **Cloudflare Dashboard → Workers & Pages → `airguard-g3-hourly-cron-trigger`**：
- 於 **Settings → Triggers → Cron Triggers** 確認僅有單一 **`35 * * * *`**（UTC）。
- 確認 **Domains & Routes** 無公開 `workers.dev` 網域（`workers_dev = false`）。
- 確認 **Logs / Observability** 已啟用，便於保留每小時 `g3_cloudflare_cron_dispatched` 脫敏稽核日誌。

---

## 3. 部署後四向交叉驗收（解鎖 G3 自動排程門檻）

必須連續觀察 **至少 3 個相鄰整點**（例如 `08:35`、`09:35`、`10:35 UTC`），並同時交叉核對：
1. **Cloudflare Worker 真實 Scheduled Event 執行紀錄**（`scheduled_time_utc`、`cron: "35 * * * *"`、`http_status: 204`）；
2. **GitHub Workflow Run 紀錄**（`run_id`、`created_at`、`github.actor`、`event=workflow_dispatch` 且時間與 Cloudflare 事件吻合）；
3. **Neon 六站（`28,29,30,31,32,88`）實際入庫與新鮮度**（最新有效觀測、新增／去重筆數、零衝突、新鮮度 `<= 2.0h`、`ready_full_lags`／`ready_with_missing_long_lags`）；
4. 使用離線／唯讀交叉核對腳本 [`scripts/w6_realml_g3_schedule_crosscheck.py`](../../scripts/w6_realml_g3_schedule_crosscheck.py) 彙整並產出脫敏驗收報告。
