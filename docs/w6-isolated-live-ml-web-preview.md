# AirGuard AI｜隔離 Live ML Web Preview 部署與操作手冊（`$0` Hobby 安全架構）

**目的**：在不更動正式 Production（`air-guard-ai`、`air-guard-ai-pm7m`）的前提下，建立**強制受 Vercel Authentication 保護**之獨立 Web Preview（例如 `airguard-w3-ml-preview`），透過 Next.js 伺服器端 Route Handler 安全連線既有隔離 Canary 後端（`airguard-w3-ml-canary`），讓使用者與審查者能直接操作真實 18 模型 `+1h/+3h/+6h` PM2.5 預測、活動時段比較與 Rule-only Agent。

---

## 1. 安全架構與零外洩邊界

```
Browser (Owner / Reviewer — MUST pass Vercel Authentication `ssoProtection: "all"` on Preview!)
   │  同源 HTTPS（ZERO Canary Token / Bypass Secret in HTML / JS Bundle / NEXT_PUBLIC_*）
   ▼
Protected Next.js Preview (`airguard-w3-ml-preview`, Root: `app/`, ssoProtection="all", X-Robots-Tag: noindex)
   │  app/next.config.ts 停用靜態 rewrite -> 全部 /api/v1/* 經 app/src/app/api/v1/[...path]/route.ts
   │  fetch() 前強制驗證程式碼鎖定主機白名單（validateApprovedCanaryUpstreamUrl，不可由環境變數覆寫）：
   │    - 僅允許 https://airguard-w3-ml-canary.vercel.app
   │      與 https://airguard-w3-ml-canary-<hash>-cwa-weather-project.vercel.app（預設 443、根路徑、無帳密）
   │    - 禁止任意外部 HTTPS、Production API、localhost、私人 IP 與 URL 重導
   │  Server-side 注入（僅限 Node.js Runtime Sensitive Env）：
   │    - X-AirGuard-Canary-Token     <- AIRGUARD_UPSTREAM_CANARY_TOKEN
   │    - x-vercel-protection-bypass  <- AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET
   │  強制 redirect: "manual"（攔截 3xx SSO 重導與 401/403，絕不外洩 Location／Token）
   ▼
Isolated Canary Backend (`airguard-w3-ml-canary`, `prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`)
   ├─ 18 真實 W3 模型（Private Blob `store_6rjozj7KUJf091XU`, SHA256 鎖定, CPU-only）
   ├─ Neon Free PostgreSQL（`airguard_api_reader` Pooled TLS 唯讀）
   └─ MOENV OpenData Live API（`AQX_P_07` / `AQX_P_432` / `AQX_P_13`）
```

### 嚴格安全承諾
1. **Production 零更動**：不修改 `air-guard-ai`（`prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn`）或 `air-guard-ai-pm7m`（`prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`）的任何環境變數、路由或流量。
2. **程式碼鎖定上游白名單（防 Token 外洩至惡意／錯誤主機）**：只要設定了 `AIRGUARD_UPSTREAM_CANARY_TOKEN` 或 `AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET`，`route.ts` 在發出 `fetch()` 前必先驗證 `protocol=https:`、預設埠 443、根路徑（`""` 或 `"/"`）、無帳密／查詢字串／Fragment，且 hostname 嚴格符合程式碼鎖定之 `airguard-w3-ml-canary` 白名單（**不提供任何環境變數覆寫白名單**）；任何不符項目直接回傳 `HTTP 503`（`disallowed_canary_upstream_host`）且不呼叫 `fetch()`。
3. **Web Preview 本身必須先啟用 Vercel Authentication（`All Deployments`）**：
   - **重要威脅模型**：`X-Robots-Tag: noindex, nofollow` 與上游 Canary Token **皆非 Web Preview 的存取控制**！若 `airguard-w3-ml-preview` 未啟用 Vercel Authentication（或誤留預設的 `all_except_custom_domains`／公開主網域），任何匿名網際網路使用者都可直接呼叫 Preview 的 `/api/v1/*`，等同借用伺服器端已注入的 Canary 權杖。
   - **強制先後順序**：必須先建立專案並將 Deployment Protection 設為 **`All Deployments`（`ssoProtection.deploymentType = "all"`）**，且不綁定公開自訂域名，**實測匿名請求 `/` 與 `/api/v1/health?mode=live` 確實回傳 `HTTP 401` 或 `302` SSO 登入頁後**，才可寫入 `AIRGUARD_UPSTREAM_CANARY_TOKEN` 與 `AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET`！
4. **瀏覽器零密鑰**：`resolveUpstreamAuthConfig()` 明文不讀取任何 `NEXT_PUBLIC_*` 變數；所有 Canary 權杖與 Bypass Secret 僅存於 Vercel Sensitive Env 並於伺服器端注入。
5. **Fail-Closed 保護**：
   - 上游非核准主機 → `HTTP 503`（`disallowed_canary_upstream_host`），不發送 `fetch()`。
   - 上游 3xx 重導 → `HTTP 503`（`upstream_auth_redirect_blocked`），不跟隨、不輸出 `Location`。
   - 上游 401/403 → `HTTP 503`（`upstream_auth_failed`），不透傳原始 SSO HTML。
   - 權杖格式錯誤 → `HTTP 503`（`invalid_upstream_auth_config`），不發出上游請求。
   - 回應一律附帶 `Cache-Control: no-store` 與 `X-Robots-Tag: noindex, nofollow`。

---

## 2. `AIRGUARD_CANARY_PROBE_TOKEN` 安全交付與受控輪替方案

在既有隔離 Canary（`airguard-w3-ml-canary` / `prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`）上，`AIRGUARD_CANARY_PROBE_TOKEN` 的型別為 Vercel **`sensitive`（唯寫，不可由 API、CLI 或 Dashboard 讀回明文）**。請依 Owner 本機保存狀態擇一處置，**嚴禁未經授權覆寫既有 Canary Secret 或直接重部署**：

- **情境 A（Owner 本機密碼管理器仍留有原 `AIRGUARD_CANARY_PROBE_TOKEN` 明文）**：
  - 直接將同一密鑰填入 `airguard-w3-ml-preview` 的 Sensitive Env `AIRGUARD_UPSTREAM_CANARY_TOKEN`。
  - **優點**：零改動 `airguard-w3-ml-canary`、無需重部署 Canary，既有 `dpl_597v61FMteJaxnR4os4KmB5W2nFp` 與其部署綁定 HMAC 驗收憑證完全不受影響。
- **情境 B（原 `AIRGUARD_CANARY_PROBE_TOKEN` 明文無法取回）**：
  - 須經 **Owner 明確核准受控輪替**（絕不可於未核准時覆寫）：
    1. 先完成 `airguard-w3-ml-preview` 建置與匿名 `HTTP 401/302` 保護驗證。
    2. 由 Owner 於本機安全產生新隨機密鑰（≥ 32 字元，絕不貼進聊天、Log 或 Git），同步寫入 `airguard-w3-ml-canary`（`AIRGUARD_CANARY_PROBE_TOKEN`, Sensitive）與 `airguard-w3-ml-preview`（`AIRGUARD_UPSTREAM_CANARY_TOKEN`, Sensitive）。
    3. 重新封裝並部署 `airguard-w3-ml-canary`（同步生效新版 `rate_limit_per_min=60`），並針對新產生的 `VERCEL_DEPLOYMENT_ID` 重跑 `scripts/w6c_live_ml_smoke.py` 7/7 與部署綁定 HMAC 驗章。
- **Vercel Deployment Protection Bypass Secret**：`airguard-w3-ml-canary` 已啟用 1 組 Protection Bypass（`protectionBypassCount=1`），Owner 可於 Vercel Dashboard（`airguard-w3-ml-canary` → Settings → Deployment Protection → Protection Bypass for Automation）取得或管理該 Secret，並填入 `airguard-w3-ml-preview` 的 Sensitive Env `AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET`。

---

## 3. Canary Rate Limit 生效條件提醒（重要）

- PR #69 將 `canary/api/index.py` 的預設速率上限由 `30 req/min` 調升為 `60 req/min`（並支援 `AIRGUARD_CANARY_RATE_LIMIT_PER_MIN` 受 `[10, 180]` 限制），以容納多站切換＋Agent 查詢。
- **此程式碼變更不會自動更新既有雲端部署 `dpl_597v61FMteJaxnR4os4KmB5W2nFp`**（因為 `airguard-w3-ml-canary` 是由 `scripts/w6_realml_g2_canary_probe.py --mode stage-canary` 產出隔離封裝手動部署，非 GitHub 自動切流）。
- 在 Owner 正式合併 PR #69 並明確核准重新封裝／部署 `airguard-w3-ml-canary` 之前，既有雲端 Canary `dpl_597v61FMteJaxnR4os4KmB5W2nFp` **仍維持舊版 `30 req/min` 限制**；此外一旦重新部署 Canary，會產生新的 `VERCEL_DEPLOYMENT_ID`，屆時必須重跑 `w6c_live_ml_smoke.py` 7/7 與部署綁定 HMAC 驗章。

---

## 4. Owner 最小雲端授權步驟（`$0` Hobby 額度內）

> 以下步驟均屬雲端資源建立／Sensitive Env 寫入，**須由 Owner 明確核准或於本機安全執行，嚴禁將 Token 貼入聊天或 Git**。

1. **審查並合併 PR #69**。
2. **建立受保護獨立 Vercel Next.js 專案**（Team `cwa-weather-project`，Hobby `$0`）：
   - Project Name：`airguard-w3-ml-preview`
   - Git Repository：`sam052003/AirGuard-AI`
   - Root Directory：`app`
   - Framework Preset：`Next.js`
   - **Deployment Protection（必須先於任何 Secret 設定）**：將 Vercel Authentication 設為 **`All Deployments`（`ssoProtection.deploymentType = "all"`）**，且不綁定公開自訂域名。
3. **驗證 Preview 保護已生效（寫入密鑰前強制閘門）**：
   - 使用無痕／未登入 HTTP 請求檢查 `https://airguard-w3-ml-preview...vercel.app/` 與 `/api/v1/health?mode=live`，確認皆回傳 **`HTTP 401` 或 `302` SSO 登入頁**；若未阻擋，**立即停止、絕不寫入上游 Canary 密鑰**。
4. **設定僅限伺服器端的 Environment Variables（於 `airguard-w3-ml-preview`）**：
   | 變數名稱 | 型別 | 設定值（嚴禁使用 `NEXT_PUBLIC_*`） |
   |---|---|---|
   | `AIRGUARD_API_BASE_URL` | Plain | `https://airguard-w3-ml-canary-hu3ylu10l-cwa-weather-project.vercel.app`（須符合程式碼鎖定白名單） |
   | `AIRGUARD_PROXY_MODE` | Plain | `route_handler` |
   | `AIRGUARD_UPSTREAM_CANARY_TOKEN` | **Sensitive** | 依第 2 節情境 A（既有原值）或情境 B（Owner 核准受控輪替新值）配置 |
   | `AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET` | **Sensitive** | `airguard-w3-ml-canary` 的 Protection Bypass for Automation Secret |
5. **觸發 Preview 部署並端到端驗收與停用**：
   - Owner 以 Vercel SSO 登入開啟 Preview URL，確認頁首顯示 `隔離 Live ML Canary Preview（非正式 Production）`、`W3 模型封包：已載入驗證`、`雲端逐時持久化：已設定`、`Live ML Runtime：就緒`，實測臺中六站 `+1/+3/+6h` 預測、活動時段比較與 Agent 查詢。
   - 檢視瀏覽器 DevTools Network／Sources，確認 `/api/v1/*` 皆走同源、無 `X-AirGuard-Canary-Token` 或 `x-vercel-protection-bypass` 出現於瀏覽器請求或 JS Bundle。
   - 驗收結束或正式切流後，直接於 Vercel Dashboard 刪除 `airguard-w3-ml-preview` 並撤銷對應 Bypass Secret（對 Production 零影響）。
