# AirGuard AI｜W6 Vercel 部署架構與操作指南（Synthetic Demo First）

**對應 Issue**：`#19`（W6 P0｜Vercel 部署適配）、`#21`（W6a Hotfix｜移除衝突 `vercel.json` 內部 rewrite）、`#23`（W6a Production Synthetic Demo 正式驗收）、`#25`／`#27`（W6b1／W6b2｜Live MOENV 接入與正式驗收）、`#30`／`#32`／`#34`／`#36`／`#38`／`#41`（W6c1–W6c2b2b-P1｜Live-first 前端、真實 W3 模型部署準備、停用 Canary 範本與免本機安裝 CI 準備）  
**最後更新**：2026-12-22  
**部署策略**：採**雙 Vercel 專案隔離部署**與**三階段上線（W6a Synthetic Demo → W6b Live MOENV → W6c Live W3 ML）**，嚴格遵守本機開發相容、Production fail-closed、零密鑰外洩與誠實揭露驗證狀態原則。

---

## 1. 目前驗證狀態總覽（誠實揭露）

> 本文件嚴格區分 `passed` / `degraded` / `failed` / `blocked` / `not_run`：**W6a Production Synthetic Demo**（[Run #48252207893](https://github.com/sam052003/AirGuard-AI/actions/runs/48252207893) 12/12）與 **W6b2 Live MOENV**（[Live Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830) 6/6、[Synthetic-only Run #48261195869](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869) 10/10）皆已正式通過。**W6c1（Issue #30）已完成本機六站模型預檢、因果融合契約與 W6c 驗收分流**（詳見 [docs/w6c-live-ml-readiness.md](w6c-live-ml-readiness.md)），但**尚未**將 W3 模型部署至 Vercel Production，雲端 **`ml_live_verified`** 與外部 LLM 皆仍為 **`not_run`**。

| 驗證項目 | 狀態 | 說明 |
|---|---|---|
| `synthetic_ci`（Python + Postgres 16 + Web + Playwright E2E） | **`passed`（本機與 GitHub Actions 通過）** | Python 150 項離線測試（含 W6c2b1 12 項 ＋ W6c2b2a 14 項 ＋ W6c2b2b-Prep 5 項 ＋ W6c2b2b-P1 4 項）＋ CI 真實 PostgreSQL 16 `[ml-cpu,postgres]` 整合測試 5 項（合計 155 項）、Vitest 30 項、Playwright E2E 6 組 |
| `vercel_backend_build`（`air-guard-ai-pm7m`） | **`passed`（Production READY）** | Python 3.12 / `uv` / `pyproject.toml` 建置成功（自動依賴最佳化完成，無須手動設定 `VERCEL_SUPPORT_LARGE_FUNCTIONS`），`GET /openapi.json` 與 `/docs` 皆 HTTP 200 |
| `vercel_production_get_verified`（`https://air-guard-ai-mu.vercel.app`） | **`passed`（2026-12-09 實測 5/5）** | 透過正式前端同源網域實測 `GET /health`（demo＋live degraded）、`/stations`（臺中 6 站）、`/aqi`、`/history`（24 筆含 1 缺值 `partial`）全數通過 |
| `vercel_production_post_verified`（`https://air-guard-ai-mu.vercel.app`） | **`passed`（2026-12-09 實測 4 POST ＋ 3 負向契約）** | 透過 `scripts/w6a_cloud_smoke.py` 實測 `POST /forecast`（1/3/6h）、`POST /activity/estimate`（1h 100% ＋ 2h 50% 不插值）、`POST /agent/query`（Rule-only + `verify_output=true` + 7 tools）及 422/503 負向契約全數通過 |
| `vercel_production_ui_screenshots` | **`passed`（2026-12-09 實機擷取 4 張）** | 存於 `docs/screenshots/w6a/`，含六站地圖、AQI/預測、24h 缺值圖表、2h 活動估算與展開之去敏 Tool Trace（明標 Synthetic Demo） |
| `github_actions_w6a_cloud_smoke`（Run #48252207893） | **`passed`（2026-12-09 12/12）** | 手動工作流 `.github/workflows/w6a-cloud-smoke.yml` 於預設分支實測 12/12 passed, 0 failed, 0 blocked；已新增 `profile=synthetic_only` 供 W6b 上線後使用 |
| `live_moenv_verified`（Vercel 雲端 W6b2） | **`passed`（2026-12-09 6/6）** | [Live Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830) 6/6 passed ＋ [Synthetic-only Run #48261195869](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869) 10/10 passed（詳見 [docs/w6b-live-moenv-acceptance.md](w6b-live-moenv-acceptance.md)） |
| `ml_live_verified`（Vercel 雲端 W6c2） | **`not_run`** | W6c1–W6c2b2b-P1 已完成 Live-first 前端（首次載入顯示官方 MOENV、手動切換合成示範、誠實提示真實 ML 未部署）、受信任載入器雙重 SHA／18 模型／ABI 防護、停用 ML Canary 範本（`docs/templates/w6c2b2-ml-canary.vercel.json.example`）與免安裝 Linux 合成 Parity CI（詳見 [docs/w6c2b2b-live-first-release-prep.md](w6c2b2b-live-first-release-prep.md)）；Issue #40 HOLD 期間維持 `ml_live_verified=not_run` 與 Live `/forecast` 安全降級 `503 unavailable` |

---

## 2. 雙 Vercel 專案架構

```mermaid
flowchart LR
    U["Browser / User"] -->|"HTTPS 同源請求 /api/v1/*"| FE["Vercel 前端專案：air-guard-ai\nRoot Directory: app\nNext.js 15 App Router"]
    FE -->|"AIRGUARD_API_BASE_URL 合法 HTTPS\nServer-side Rewrite / Proxy"| BE["Vercel 後端專案：air-guard-ai-pm7m\nRoot Directory: . (repo root)\nVercel FastAPI Native Routing (api.index:app)"]
    FE -.->|"未設定或非合法 HTTPS (fail-closed)\n絕不回退 127.0.0.1"| ERR["/api/v1/[...path] Route Handler\nHTTP 503 backend_not_configured\n+ UI Backend Not Configured 橫幅"]
    BE -->|"W6a Synthetic Demo"| DEMO["src/airguard/api/synthetic_demo.py\n固定合成臺中六站 + 8 情境\nRule-only Agent"]
    BE -.->|"W6b Live MOENV (後續)"| MOENV["環境部開放資料 API\nAQX_P_07 / 432 / 13"]
```

### 專案對應表

| 專案名稱 | 角色 | Vercel Project ID | Root Directory | 入口／組態 | 說明 |
|---|---|---|---|---|---|
| **`air-guard-ai`**（既有） | Next.js Web 前端 | `prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn`（URL：`https://air-guard-ai-mu.vercel.app`） | `app` | `app/next.config.ts`、`app/src/lib/backendConfig.ts`、`app/src/app/api/v1/[...path]/route.ts` | **嚴禁刪除、改名或重複建立**；Production 已設定 `AIRGUARD_API_BASE_URL` 指向 `air-guard-ai-pm7m` |
| **`air-guard-ai-pm7m`**（既有後端） | FastAPI Python 後端 | `prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`（URL：`https://air-guard-ai-pm7m.vercel.app`） | `.`（倉庫根目錄） | `api/__init__.py`、`api/index.py`、`vercel.json`（無 `rewrites`、無 `memory`）、`pyproject.toml`（`[tool.vercel] entrypoint = "api.index:app"`） | **嚴禁重建或刪除**；由 FastAPI 原生 ASGI router 接住 `/api/v1/*`，保留全部 7 項端點與 W1–W5 安全邊界；排除 `app/**`、`tests/**`、`models/**` 等非後端資產 |

---

## 3. Fail-Closed API Rewrite 與本機相容設計

- **`app/src/lib/backendConfig.ts`**：集中驗證 `AIRGUARD_API_BASE_URL`：
  - **本機開發／CI（非 Vercel 部署，或 `VERCEL_ENV=development`）**：未設定 `AIRGUARD_API_BASE_URL` 時保留 `http://127.0.0.1:8000`，確保既有 `npm run dev`、GitHub Actions Web CI 與 Playwright E2E 零破壞。
  - **Vercel Preview／Production（`VERCEL=1` 或 `VERCEL_ENV=preview|production`）**：
    - 未設定 `AIRGUARD_API_BASE_URL` → 回報 `reason="backend_not_configured"`，**絕不回退 `127.0.0.1`**。
    - 若值為非 `https://`、指向 `localhost`／`127.0.0.1`／私網 IP／`.local`／`.internal` 或包含帳密／query／fragment → 拒絕並回報 `reason="invalid_production_api_base_url"`。
- **`app/next.config.ts`**：
  - 僅在 `resolveBackendUpstream(process.env)` 通過驗證時產生 `/api/v1/:path*` → `${destination}/api/v1/:path*` rewrite。
  - 若於 Vercel 建置期未設定合法後端，輸出空 rewrite（亦支援選填 `AIRGUARD_STRICT_BACKEND_BUILD=1` 於建置期直接中止），將 `/api/v1/*` 導向 fail-closed Route Handler。
- **`app/src/app/api/v1/[...path]/route.ts`**：
  - 僅允許 W5 核准的 7 個 API 路徑（GET：`health`/`stations`/`aqi`/`history`；POST：`forecast`/`activity/estimate`/`agent/query`），其餘或路徑穿越一律回 `404 unknown_api_endpoint`。
  - POST 轉發採與 W5 FastAPI 一致的 **64 KiB 有界串流限制**：先依合法 `Content-Length` 快速拒絕（不讀取串流），無 `Content-Length` 或 chunked 傳輸則於逐塊讀取超過 64 KiB 時立即取消串流並回傳 `HTTP 413 payload_too_large`，避免先配置整包記憶體。
  - 後端未設定或不合法時回傳 `HTTP 503`、`status="unavailable"`、`reason="backend_not_configured"|"invalid_production_api_base_url"`、`is_synthetic=false`、`Cache-Control: no-store` 與 `X-AirGuard-Trace-Id`，且絕不洩漏環境變數值。
  - 前端 `DashboardClient.tsx` 與 `ModeBanner.tsx` 收到上述錯誤時，會清空所有數值卡片並顯示專屬 **`Backend Not Configured`** 警示橫幅，不顯示假即時或假合成資料。

---

## 4. Python 套件體積、Vercel 限制與冷啟動分析

### 4.1 實測依賴磁碟體積（Windows 本機實測 + Linux 鎖檔核對）

| 類別 | 包含套件 | 本機 Windows 未壓縮體積 | Linux x86_64 備註 |
|---|---|---:|---|
| **API 核心（9 套件）** | `fastapi` (1.66 MB)、`starlette` (0.69 MB)、`pydantic` (3.94 MB)、`pydantic-core` (5.42 MB)、`uvicorn` (0.81 MB)、`httpx` (0.78 MB)、`httpcore` (0.66 MB)、`anyio` (1.38 MB)、`python-dotenv` (0.23 MB) | **15.57 MB** | 約 ~16–20 MB |
| **W3 ML 套件（5 套件）** | `numpy` (50.71 MB)、`scipy` (130.70 MB)、`scikit-learn` (41.37 MB)、`joblib` (1.90 MB)、`xgboost` (138.86 MB) | **363.54 MB** | `requirements.lock.txt` 中 `xgboost==3.2.0` 於 Linux 會附帶 `nvidia-nccl-cu12==2.32.7`（約 300+ MB），合併總體積約 **~680+ MB** |
| **合計** | 全部 W1–W5 鎖定套件 | **379.11 MB** | Vercel Python 3.12 實測建置包 `490.58 MB` 並由平台自動依賴最佳化部署成功（見下節） |

### 4.2 本 PR 已實作的資源、Fluid Compute 相容與冷啟動防護

1. **延遲載入 ML 套件（Lazy Import）— 僅降低執行期冷啟動延遲與 RAM，不等於縮小建置包體積**：
   - `src/airguard/api/service.py` 與 `src/airguard/agent/adapters.py` 改為僅在實際載入受信任模型封包時才匯入 `airguard.ml`。
   - 已透過獨立子行程測試（`test_cold_start_import_does_not_eagerly_import_heavy_ml_packages`）實證：以官方 `api.index:app` 入口於 `synthetic_demo` 模式冷啟動時，`airguard.ml`、`numpy`、`scipy`、`sklearn`、`xgboost` **完全不會載入記憶體**。
   - 若部署環境未安裝 ML 套件，Synthetic Demo 7 項端點與 Live MOENV 端點仍正常運作，Live `/forecast` 安全降級回傳 `503 unavailable`（`reason="ml_runtime_not_installed"`）。
   - **重要釐清**：Lazy Import 改善的是**冷啟動速度與執行期記憶體**，**無法免除**建置期由 `pyproject.toml` 安裝之 ML 套件磁碟／bundle 體積（Linux 仍含 `xgboost` 與 `nvidia-nccl-cu12`，總體積約 ~680+ MB）。
2. **`vercel.json` Fluid Compute 相容設定與檔案裁剪**：
   - `excludeFiles`: `{app/**,docs/**,tests/**,experiments/**,myplan/**,research/**,data/**,models/**,.github/**,*.md}`，排除前端、文件、測試、研究與本機模型封包。
   - `maxDuration: 30`（秒）：位於 Vercel Hobby（上限 300s）與 Pro 安全區間，並留有足夠餘裕給 10 秒工具逾時與 Agent 編排。
   - **刻意不設定 `functions["api/index.py"].memory`**：Vercel 官方文件明確規定 **Fluid Compute 啟用時不支援在 `vercel.json` 設定 `memory`**（否則建置期會產生警告或錯誤）；CPU／記憶體改由 Vercel Dashboard（**Settings → Functions → Function CPU / Memory**）管理，Hobby 方案採預設配置（2 GB / 1 vCPU）。
   - `pyproject.toml` 的 `[tool.vercel].entrypoint` 採官方 `module:variable` 格式（`api.index:app`，搭配 `api/__init__.py` 與 `api/index.py`）；**根目錄 `vercel.json` 刻意不設定 `rewrites`**，由 Vercel FastAPI Backend Framework 原生將所有請求原始路徑直接送入 FastAPI ASGI router。
3. **Vercel Python 建置體積實測與 500 MB 超限修復（2026-12-21 已啟用 `[project.optional-dependencies].ml` 分離）**：
   - 2026-12-08 於 `air-guard-ai-pm7m` 實測 Build Logs 為 `490.58 MB`；但 2026-12-21 於 PR #31（`6e38706`）因 PyPI 依賴微升，未含模型檔即膨脹至 **`511.78 MB`**，觸發 **`LAMBDA_SIZE_EXCEEDED`**（超過 500 MB 上限）。
   - **已套用精準修復**：將 W3 ML 套件（`numpy`、`scipy`、`scikit-learn`、`joblib`、`xgboost`＋Linux `nvidia-nccl-cu12`）移至 `pyproject.toml` `[project.optional-dependencies].ml`，預設 `[project].dependencies` 僅保留核心 FastAPI／MOENV 執行期（`~16–25 MB`，距離 500 MB 上限具備 `>470 MB` 餘裕），並同步更新 CI 安裝指令為 `python -m pip install -c requirements.lock.txt -e ".[ml]"` 及於 `vercel.json` 排除 `scripts/**`。
   - **重要更正（移除無效環境變數）**：現行 Vercel Fluid Compute Python Runtime **不需**也**不應**設定 `VERCEL_SUPPORT_LARGE_FUNCTIONS=1`。
   - **W6c2 模型上線時之 ML 執行期策略**：見 [docs/w6c-live-ml-readiness.md](w6c-live-ml-readiness.md) §2.3（以 CPU-only `xgboost-cpu` 移除 Linux `nvidia-nccl-cu12` 約 300 MB GPU 依賴搭配精選 18 模型 `12.76 MiB`，或採獨立容器部署）。

### 4.3 真實雲端 404 根因紀錄與 Hotfix（Issue #21，2026-12-08）

- **實測現象**：於 PR #20（`23f1a31`）部署 `air-guard-ai-pm7m`（Deployment `dpl_7yLiidvVi1MpKVRCjuZpae9Rk8Qu`）後，實測 `GET /openapi.json` 與 `GET /docs` 均回傳 **HTTP 200**，確認 FastAPI ASGI app 已成功啟動；但 `GET /api/v1/health`、`/api/v1/stations`、`/api/v1/aqi` 與 `/api/index.py` 卻全數回傳 **HTTP 404**（`{"detail":"Not Found"}`）。
- **根因**：Vercel Build Logs 明確發出警告：
  > `WARNING! Internal rewrites in backend framework projects now route requests using the rewritten destination path. This behavior was previously unsupported and may change which application route handles a request.`
  
  先前根目錄 `vercel.json` 寫入 `{"rewrites":[{"source":"/api/v1/(.*)","destination":"/api/index.py"}]}`，導致 Vercel 在將請求送入 FastAPI 前，先把路徑從 `/api/v1/health` 改寫成 `/api/index.py`；而 FastAPI 原生僅註冊 `/api/v1/*`，並無 `/api/index.py` 路由，因此全數 404。相對地，`/openapi.json` 與 `/docs` 未命中該 rewrite，故正常回傳 200。
- **Hotfix 修正**：完全移除根目錄 `vercel.json` 的 `rewrites` 區塊，僅保留有效的 `functions["api/index.py"].maxDuration` 與 `excludeFiles`，讓 Vercel FastAPI Framework Native Routing 直接把原始路徑傳遞給 FastAPI ASGI router；並於 `tests/test_vercel_deployment.py` 加入防回歸測試禁止未來再將 `/api/v1/*` 改寫至 `/api/index.py`。

---

## 5. 環境變數設定清單（僅列鍵名，嚴禁填入密鑰值）

### 5.1 後端專案：`air-guard-ai-pm7m`（Root Directory = `.`）

| 變數鍵名 | W6a Synthetic Demo（首階段） | W6b Live MOENV（第二階段） | 適用環境 | 說明 |
|---|---|---|---|---|
| `AIRGUARD_DATA_MODE` | `synthetic_demo` | `live`（或維持 `synthetic_demo` 並允許手動切 `live`） | Production / Preview | 控制未指定 `mode` 參數時之預設模式 |
| `AIRGUARD_CORS_ORIGINS` | `https://air-guard-ai-mu.vercel.app` | `https://air-guard-ai-mu.vercel.app` | Production / Preview | 逗號分隔白名單（嚴禁 `*`）；同源 Rewrite 為主，此項供直接跨網域檢驗防護 |
| `MOENV_API_KEY` | **不設定** | `<由負責人於 Vercel Secrets 填入>` | Production（選填 Preview） | **僅限後端 Server 環境變數**；未設定時 Live 端點安全降級 `503` |
| `AIRGUARD_ENABLE_LIVE_LLM` | `false`（或不設定） | `false`（若無外部 LLM 驗收則維持 Rule-only） | Production / Preview | 預設維持 `rule_only`，絕不以 Mock LLM 冒稱真實 LLM |
| `AIRGUARD_LLM_API_KEY` | **不設定** | **不設定**（未核准外部 LLM 前不填） | — | 若未來啟用，僅限後端 Server 環境變數 |

### 5.2 前端專案：`air-guard-ai`（Root Directory = `app`，既有專案）

| 變數鍵名 | 設定值格式 | 適用環境 | 說明 |
|---|---|---|---|
| `AIRGUARD_API_BASE_URL` | `https://air-guard-ai-pm7m.vercel.app` | Production（選填 Preview） | **Server-side Rewrite 目標**（必填合法公開 HTTPS 網址，不含尾端斜線；已於 Production 設定完成） |
| `AIRGUARD_STRICT_BACKEND_BUILD` | 選填：`1`（預設未啟用） | Production（選填） | 設為 `1` 時，若缺 `AIRGUARD_API_BASE_URL` 將於 `next build` 直接失敗中止；預設未設時採 runtime fail-closed 回傳 `503 backend_not_configured` |

> **安全紅線**：`MOENV_API_KEY`、`AIRGUARD_LLM_API_KEY` 絕對不可放入任何 `NEXT_PUBLIC_*` 環境變數或 `air-guard-ai` 前端專案中。

---

## 6. 安全、SSO、速率限制與前端依賴盤點

1. **Vercel SSO Protection**：既有 `air-guard-ai` 專案目前啟用 SSO Protection，由專案負責人依展示需求決定維持保護或於驗證完成後調整；本 PR 與代理程式不更動任何 Vercel 存取控制設定。
2. **Serverless 速率限制與 `X-Forwarded-For` 注意事項**：
   - FastAPI 內建 `_SlidingWindowRateLimiter` 為行程內記憶體狀態，在 Vercel Serverless 多實例與冷啟動間**不具全域一致性**，且系統**故意不盲信可遭偽造之 `X-Forwarded-For` 標頭**。
   - 若未來對外公開展示，請於 Vercel Dashboard 啟用 **Vercel Firewall / WAF Rate Limiting** 針對 `/api/v1/agent/query`、`/api/v1/forecast`、`/api/v1/activity/estimate` 進行邊緣層每 IP 限流。
3. **前端 `npm audit` 現行狀況（2026-12-08 實測）**：
   - 執行 `npm.cmd --prefix app audit --json` 結果：**0 critical、1 high、1 moderate（共 2 筆）**。
   - 兩筆皆為 `next@15.5.29` 內建建置期依賴 `postcss <= 8.5.22`（Advisory `GHSA-7rvv-7q5h-h7q8` / `GHSA-w4x2-9236-7494` 相關建置鏈），自動修復需跨越 SemVer 主版本升級至 `next@16.5.1`。
   - 列為公開上線前追蹤項目，不於 W6a 部署適配 PR 進行跨主版本框架升級；已於 `app/package-lock.json` 維持鎖定版次。

---

## 7. 負責人手動部署順序與回滾步驟（PR 合併後執行）

### 7.1 Hotfix 合併後驗證與前端串接順序（W6a Synthetic Demo）

1. **確認 Hotfix PR（Issue #21）審查與合併**：完成 ChatGPT Code Review、所有 GitHub Actions CI 綠燈後，由負責人合併至 `main`，觸發既有後端專案 **`air-guard-ai-pm7m`**（`prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`，Root Directory = `.`）自動重新部署（**切勿重建或刪除既有後端專案**）。
2. **確認 Build Logs 與原生路由**：確認部署 `READY` 且 Build Logs 不再出現 `Internal rewrites in backend framework projects...` 警告。
3. **先獨立驗證後端 7 項端點（全數確認 200 前，切勿先設定前端 `AIRGUARD_API_BASE_URL`）**：
   - `GET https://air-guard-ai-pm7m.vercel.app/openapi.json` → `200`（列有 7 項 `/api/v1/*` 端點）。
   - `GET https://air-guard-ai-pm7m.vercel.app/api/v1/health?mode=synthetic_demo` → `200`、`status: "ok"`、`is_synthetic: true`、`Cache-Control: no-store`。
   - `GET https://air-guard-ai-pm7m.vercel.app/api/v1/stations?county=臺中市&mode=synthetic_demo` → `200`、回傳臺中 6 站。
   - `GET https://air-guard-ai-pm7m.vercel.app/api/v1/aqi?station_id=32&population_group=general&mode=synthetic_demo` → `200`。
   - `GET https://air-guard-ai-pm7m.vercel.app/api/v1/history?station_id=32&hours=24&mode=synthetic_demo` → `200`（`partial`，缺值為 `null` 不補 0）。
   - `POST https://air-guard-ai-pm7m.vercel.app/api/v1/forecast`、`POST /api/v1/activity/estimate`、`POST /api/v1/agent/query`（`mode: "synthetic_demo"`）→ 皆 `200`，無任何密鑰或本機路徑外洩。
   - 額外確認 `GET https://air-guard-ai-pm7m.vercel.app/api/v1/health?mode=live` → `200`、`status: "degraded"`、`moenv_ready: false`、`model_bundle_ready: false`。
   - 確認 `air-guard-ai-pm7m` 之 Deployment Protection 設定不會阻擋前端 `air-guard-ai` 的 Server-side Rewrite（若後端開啟 Vercel Authentication 且未配置 bypass，前端同源 rewrite 呼叫 `/api/v1/*` 將遭 401 攔截）。
4. **確認後端真實 200 後，再連接既有前端專案 `air-guard-ai`**：
   - 開啟既有專案 `air-guard-ai`（`prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn`，確認 Root Directory 維持 `app`）。
   - 於 Settings → Environment Variables 設定 `AIRGUARD_API_BASE_URL=https://air-guard-ai-pm7m.vercel.app`（Production 與 Preview）。
   - 觸發一次 Redeploy（讓 `next.config.ts` 讀入正式 HTTPS 上游）。
5. **瀏覽器端到端人工驗收**：
   - 開啟前端網址，確認頂部顯示「**合成示範資料，非即時監測**」與 `Rule-only` 徽章。
   - 依序操作：臺中六站切換、官方 AQI vs W3 1/3/6h 分卡、24h 缺值斷點圖表、活動時長 `2h`（50% 覆蓋不補 0）、Rule-only Agent 查詢與 Tool Trace 展開。
   - 測試失效情境：`api_unavailable`、`missing_model`（未來暴露 `0%`）、`stale_aqi`、以及 `>6h` `out_of_horizon`。
   - 切換至「正式模式（Live）」，確認誠實降級為 `unavailable`（未設定金鑰），絕不顯示合成數值冒充即時。
6. **紀錄證據**：完成後將實測結果回填至本文件第 1 節驗證狀態表（更新 `vercel_backend_api_v1_verified`、`vercel_preview_verified`、`vercel_production_verified`）。

### 7.2 W6b Live MOENV（Production Secret 設定、Redeploy 與獨立驗收）

- 僅於既有後端專案 `air-guard-ai-pm7m`（`prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`）維持 `AIRGUARD_DATA_MODE=synthetic_demo` 不變，新增 Production-only Sensitive/Secret 環境變數 **`MOENV_API_KEY`**（**絕不**設定於前端 `air-guard-ai`、`NEXT_PUBLIC_*` 或 GitHub Actions Secrets），並執行後端 **Redeploy**。
- Redeploy 完成後，手動觸發 GitHub Actions **`W6b Live MOENV Smoke`**（`.github/workflows/w6b-live-moenv-smoke.yml`）驗證 `AQX_P_07`/`432`/`13` 與無模型 `/forecast`／`/activity/estimate` 503 安全降級，並觸發 **`W6a Cloud Smoke`（`profile=synthetic_only`）** 確認 Synthetic Demo 10/10 零退化。完整操作與回滾步驟詳見 [docs/w6b-live-moenv-acceptance.md](w6b-live-moenv-acceptance.md)。

### 7.3 回滾方式

- **後端異常回滾**：於 `air-guard-ai-pm7m` 使用 Vercel **Instant Rollback** 切回前一個正常 Deployment。
- **前端緊急切斷**：於 `air-guard-ai` 移除 `AIRGUARD_API_BASE_URL` 並 Redeploy，前端會立即進入 fail-closed 狀態（`/api/v1/*` 回傳 `503 backend_not_configured`，介面顯示 `Backend Not Configured` 警示），確保不會誤連 `127.0.0.1` 或展示任何不實數值。
