# AirGuard AI｜隔離 Live ML Web Preview 部署與操作手冊（`$0` Hobby 安全架構）

**目的**：在不更動正式 Production（`air-guard-ai`、`air-guard-ai-pm7m`）的前提下，建立受 Vercel Deployment Protection 保護之獨立 Web Preview（例如 `airguard-w3-ml-preview`），透過 Next.js 伺服器端 Route Handler 安全連線既有隔離 Canary 後端（`airguard-w3-ml-canary`），讓使用者與審查者能直接操作真實 18 模型 `+1h/+3h/+6h` PM2.5 預測、活動時段比較與 Rule-only Agent。

---

## 1. 安全架構與零外洩邊界

```
Browser (Owner / Reviewer via Vercel SSO)
   │  同源 HTTPS（ZERO Canary Token / Bypass Secret in HTML / JS Bundle / NEXT_PUBLIC_*）
   ▼
Protected Next.js Preview (`airguard-w3-ml-preview`, Root: `app/`, ssoProtection="all", X-Robots-Tag: noindex)
   │  app/next.config.ts 停用靜態 rewrite -> 全部 /api/v1/* 經 app/src/app/api/v1/[...path]/route.ts
   │  Server-side 注入（僅限 Node.js Runtime Sensitive Env）：
   │    - X-AirGuard-Canary-Token  <- AIRGUARD_UPSTREAM_CANARY_TOKEN
   │    - x-vercel-protection-bypass <- AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET
   │  強制 redirect: "manual"（攔截 3xx SSO 重導與 401/403，絕不外洩 Location／Token）
   ▼
Isolated Canary Backend (`airguard-w3-ml-canary`, `prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`)
   ├─ 18 真實 W3 模型（Private Blob `store_6rjozj7KUJf091XU`, SHA256 鎖定, CPU-only）
   ├─ Neon Free PostgreSQL（`airguard_api_reader` Pooled TLS 唯讀）
   └─ MOENV OpenData Live API（`AQX_P_07` / `AQX_P_432` / `AQX_P_13`）
```

### 嚴格安全承諾
1. **Production 零更動**：不修改 `air-guard-ai`（`prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn`）或 `air-guard-ai-pm7m`（`prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`）的任何環境變數、路由或流量。
2. **瀏覽器零密鑰**：`resolveUpstreamAuthConfig()` 明文不讀取任何 `NEXT_PUBLIC_*` 變數；所有 Canary 權杖與 Bypass Secret 僅存於 Vercel Sensitive Env 並於伺服器端注入。
3. **Fail-Closed 保護**：
   - 上游 3xx 重導 -> 回傳 `HTTP 503`（`upstream_auth_redirect_blocked`），不跟隨、不輸出 `Location`。
   - 上游 401/403 -> 回傳 `HTTP 503`（`upstream_auth_failed`），不透傳原始 SSO HTML。
   - 權杖格式錯誤 -> 回傳 `HTTP 503`（`invalid_upstream_auth_config`），不發出上游請求。
   - 回應一律附帶 `Cache-Control: no-store` 與 `X-Robots-Tag: noindex, nofollow`。
4. **誠實 UI 隔離標示**：收到後端 `X-AirGuard-Canary: g4-isolated` 時，頁首顯示「**隔離 Live ML Canary Preview（非正式 Production）**」與真實 `Live ML Runtime` 狀態徽章。

---

## 2. Owner 最小雲端授權步驟（`$0` Hobby 額度內）

> 以下步驟均屬雲端資源建立／Sensitive Env 寫入，**須由 Owner 明確核准或於本機安全執行，嚴禁將 Token 貼入聊天或 Git**。

1. **建立獨立 Vercel Next.js 專案**（Team `cwa-weather-project`，Hobby `$0`）：
   - Project Name：`airguard-w3-ml-preview`
   - Git Repository：`sam052003/AirGuard-AI`
   - Root Directory：`app`
   - Framework Preset：`Next.js`
   - **Deployment Protection**：啟用 `Vercel Authentication`（`ssoProtection: "all"`），確保未授權匿名網際網路無法存取。
2. **設定僅限伺服器端的 Environment Variables（於 `airguard-w3-ml-preview`）**：
   | 變數名稱 | 型別 | 設定值（嚴禁使用 `NEXT_PUBLIC_*`） |
   |---|---|---|
   | `AIRGUARD_API_BASE_URL` | Plain | `https://airguard-w3-ml-canary-hu3ylu10l-cwa-weather-project.vercel.app`（或 Canary 最新 READY 部署網址） |
   | `AIRGUARD_PROXY_MODE` | Plain | `route_handler` |
   | `AIRGUARD_UPSTREAM_CANARY_TOKEN` | **Sensitive** | 與 `airguard-w3-ml-canary` 上 `AIRGUARD_CANARY_PROBE_TOKEN` 相配之 >= 24 字元密鑰 |
   | `AIRGUARD_UPSTREAM_VERCEL_BYPASS_SECRET` | **Sensitive** | `airguard-w3-ml-canary` 專案 Settings → Deployment Protection → Protection Bypass for Automation 取得之 Bypass Secret |
3. **驗證與停用**：
   - Owner 以 Vercel SSO 登入開啟 Preview URL，確認頁首顯示 `隔離 Live ML Canary Preview（非正式 Production）`、`W3 模型封包：已載入驗證`、`雲端逐時持久化：已設定`、`Live ML Runtime：就緒`，並實測六站 +1/+3/+6h 預測與 Agent 查詢。
   - 檢視瀏覽器 DevTools Network / Sources，確認 `/api/v1/*` 皆走同源、無 `X-AirGuard-Canary-Token` 或 `x-vercel-protection-bypass` 出現於瀏覽器請求或 JS Bundle。
   - 驗收結束或正式切流後，直接於 Vercel Dashboard 刪除 `airguard-w3-ml-preview` 並撤銷對應 Bypass Secret 即可（對 Production 零影響）。
