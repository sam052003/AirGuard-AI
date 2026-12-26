# AirGuard AI｜W6-RealML-G3 Cloudflare Workers Free 外部排程部署指南

本目錄提供可直接部署至 **Cloudflare Workers Free（`$0`／月）** 的 G3 每小時排程觸發器，對應 [`docs/w6-realml-g3-postgres-collector-runbook.md`](../../docs/w6-realml-g3-postgres-collector-runbook.md) 第 1.2 節與 Issue `#50`、`#40`。

> **重要誠實與安全聲明**：
> - **未經 Owner 明確授權不得自行部署**；部署全程維持 Cloudflare Free Tier（`$0`），每小時 1 次僅耗用 24 次／日（佔免費額度 100,000 次／日的 `0.024%`）與 1/5 個免費 Cron Trigger。
> - **Wrangler 4.x 重要行為警示**：在 Wrangler 4.x（實測 `4.177.0`）中，標準 `wrangler secret put <KEY>` **並非「僅寫入 Secret」**，而是會**建立新版本並立即部署至線上**。因此首次部署必須改用 **`wrangler versions upload` → `wrangler versions secret put`** 建立未上線版本，待 Owner 確認 Secret 綁定與設定無誤後，再顯式執行部署與啟用 Cron，避免在未確認前提前啟用排程。
> - **Cloudflare 免費排程同屬 best-effort**（無自動重試、無絕對即時執行保證，**非完全 deterministic SLA**），僅作為與 GitHub 原生 `:27 UTC` 錯峰（`:35 UTC`）之免費獨立輔助排程器。
> - **`workflow_dispatch.inputs.trigger_source=external_cron` 為非可信自述欄位**，絕不可單憑此欄位判定排程成功；須通過四向交叉核對（見第 4 節）。
> - **嚴禁**在聊天室、Git、PR、Issue、Logs 或 README 中貼入、寫入或輸出任何 PAT、API Key 或資料庫 DSN。

---

## 1. 離線驗證（不需登入、不建立任何雲端資源）

於專案根目錄執行：

```powershell
# 1) 執行零相依 Node.js 離線單元測試（覆蓋 happy path、缺 Token、非 204、Timeout、HTTP 405 與零密鑰外洩）
node --test infra/cloudflare-g3-cron/test/worker.test.mjs

# 2) 驗證 Wrangler 4.x 打包乾跑（不登入、不建立雲端版本、不部署）
npx wrangler deploy --dry-run --config infra/cloudflare-g3-cron/wrangler.toml
```

---

## 2. 部署前 Owner 明確核准清單（Pre-Deploy Gate）

執行任何雲端指令前，Owner 必須逐項核准：
- [ ] PR #67 已完成審查並合併至 `main`，且上述離線測試與 `--dry-run` 全數通過。
- [ ] Cloudflare 目標帳號為 **Workers Free（`$0`）**，未綁定或啟用任何付費 Workers Paid／加值方案。
- [ ] 已建立最小權限 GitHub Fine-grained PAT（僅限單倉 `sam052003/AirGuard-AI`、僅限 `Actions: Read and write`），且未寫入 Git、Logs、環境檔或聊天紀錄。
- [ ] 確認 `wrangler.toml` 僅含單一錯峰排程 `35 * * * *`、`workers_dev = false`、`preview_urls = false`、`[observability] enabled = true`。

---

## 3. 安全首次部署步驟（Wrangler 4.x 版本隔離流程，避免提前啟用 Cron）

### Step 1｜建立最小權限 GitHub Fine-grained PAT（僅限本倉庫 Actions）
1. 登入 GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**。
2. **Repository access**：選擇 **Only select repositories** → 僅勾選 **`sam052003/AirGuard-AI`**。
3. **Permissions（Repository permissions）**：
   - **Actions**：**`Read and write`**（唯一允許寫入項目，供呼叫 `workflow_dispatch` API）。
   - 其餘所有項目（Contents、Secrets、Variables、Pull requests、Workflows 等；系統必選唯讀 Metadata 除外）一律維持 **`No access`**。
4. 設定短期有效期限（建議 30–90 天），暫存於本機安全密碼管理器（**絕不貼入聊天室、程式碼、命令列參數或檔案**）。

### Step 2｜使用瀏覽器 OAuth 登入 Cloudflare Free 帳號
```powershell
npx wrangler login
```
確認登入帳號為 **Workers Free（`$0`）** 方案，不升級付費。

### Step 3｜先上傳未部署版本（不啟用流量、不啟用 Cron Trigger）
```powershell
Set-Location infra/cloudflare-g3-cron
npx wrangler versions upload --message "g3-cron-initial-staged-without-secret"
```
此步驟僅於 Cloudflare 建立隔離的未上線版本（Version），**不會**對外提供流量，也**不會**註冊或啟用 `35 * * * *` Cron Trigger。

### Step 4｜以遮罩互動提示將 PAT 綁定至「新的未部署版本」（不立即上線）
```powershell
npx wrangler versions secret put GITHUB_WORKFLOW_DISPATCH_TOKEN --message "attach-github-dispatch-pat"
```
- 依終端遮罩提示貼入 Step 1 的 Fine-grained PAT（輸入不回顯，不落盤、不進 Git／Logs）。
- 指令完成後會產生新的**未部署** Version ID（以下記為 `<VERSION_ID_WITH_SECRET>`），此時仍**尚未啟用 Cron**。
- **切勿於首次部署誤用 `npx wrangler secret put`**：在 Wrangler 4.x 中，`wrangler secret put` 會直接建立新版本並**立即部署上線**；該指令僅應於日後已上線 Worker 進行受控密鑰輪替時使用，且操作者必須知悉其會立即生效。

### Step 5｜上線前確認 Secret 綁定與 Trigger 變更差異（Owner 最終 Go/No-Go 核准）
```powershell
# 1) 檢視該未部署版本的綁定清單，確認出現 GITHUB_WORKFLOW_DISPATCH_TOKEN（僅顯示名稱，絕不顯示實值）
npx wrangler versions view <VERSION_ID_WITH_SECRET>

# 2) 乾跑檢視即將套用的 Cron Trigger 差異（不實際套用）
npx wrangler triggers deploy --dry-run --show-diff
```
Owner 須明確核對：
- `<VERSION_ID_WITH_SECRET>` 已綁定 `GITHUB_WORKFLOW_DISPATCH_TOKEN`。
- Trigger 差異僅包含單一 **`35 * * * *`**（UTC），且無 `workers.dev` 或自訂公開路由。
- 核准後再進入 Step 6 啟用。

### Step 6｜正式發布版本並啟用 `:35 UTC` Cron Trigger（核准後執行）
```powershell
# 1) 將含加密 Secret 之核准版本發布至 100%
npx wrangler versions deploy <VERSION_ID_WITH_SECRET>@100% --yes

# 2) 套用 Cron Trigger（35 * * * *）
npx wrangler triggers deploy --show-diff
```
> 若操作者選擇改用 GA 單步指令 `npx wrangler deploy`（替代實驗性 `triggers deploy`），僅可在 Step 5 完成核准後執行，且發布後必須立即執行下方「部署後驗證」確認 Secret 綁定未被移除。

### Step 7｜部署後立即安全驗證（Owner 確認清單）
```powershell
# 確認已上線 Worker 存在加密 Secret 名稱 GITHUB_WORKFLOW_DISPATCH_TOKEN（絕不輸出實值）
npx wrangler secret list
```
並於 **Cloudflare Dashboard → Workers & Pages → `airguard-g3-hourly-cron-trigger`** 核對：
- **Settings → Variables and Secrets**：存在 `GITHUB_WORKFLOW_DISPATCH_TOKEN`（Encrypted Secret，不顯示明文）。
- **Settings → Triggers → Cron Triggers**：僅有單一 **`35 * * * *`**（UTC）。
- **Settings → Domains & Routes**：無公開 `workers.dev` 網域（`workers_dev = false`）。
- **Observability / Logs**：已啟用，可保留每小時 `g3_cloudflare_cron_dispatched` 脫敏日誌。

---

## 4. Cron Trigger 生效延遲與連續 3 小時四向交叉驗收

- **生效延遲說明（Cloudflare 官方行為）**：新增或變更 Cron Trigger 後，Cloudflare 全球排程網路通常需要 **最長約 15 分鐘** 傳播生效；傳播期間若正好跨越 `:35 UTC` 而未觸發屬正常網路傳播延遲，不應急於重複調整排程或放寬驗收條件。
- **正式驗收門檻（連續至少 3 個相鄰整點）**：須待 Cron 生效後，連續觀察 **至少 3 個相鄰 UTC 整點**（例如 `08:35`、`09:35`、`10:35 UTC`），並以 [`scripts/w6_realml_g3_schedule_crosscheck.py`](../../scripts/w6_realml_g3_schedule_crosscheck.py) 同時交叉核對：
  1. **Cloudflare Worker 真實 Scheduled Event 執行紀錄**（`scheduled_time_utc`、`cron: "35 * * * *"`、`http_status: 204`）；
  2. **GitHub Workflow Run 紀錄**（`run_id`、`created_at`、`github.actor`、`event=workflow_dispatch` 且時間與 Cloudflare 事件吻合）；
  3. **Neon 六站（`28,29,30,31,32,88`）實際入庫與新鮮度**（最新有效觀測、新增／去重筆數、零衝突、新鮮度 `<= 2.0h`、`ready_full_lags`／`ready_with_missing_long_lags`）；
  4. 上述三層一一對應且達成**連續至少 3 小時**成功證據（絕不單憑非可信 `trigger_source=external_cron` 判定通過）。
