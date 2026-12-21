# Python／前端依賴版本與可重現性規範

## 1. W1–W5 Python 依賴與單一鎖檔策略

W1–W6 共用根目錄單一 pip constraints 鎖檔 [`requirements.lock.txt`](../requirements.lock.txt) 並在 [`pyproject.toml`](../pyproject.toml) 聲明相容版本範圍；為避免 Vercel Serverless 建置超出 500 MB 上限（`xgboost` 於 Linux 會附帶 `~300+ MB` `nvidia-nccl-cu12`），`pyproject.toml` 預設 `[project].dependencies` 僅含輕量核心 API／MOENV 套件，W3 ML 套件置於 `[project.optional-dependencies].ml`。本機完整開發與 GitHub Actions CI（Python 3.11／3.12）統一執行：

```powershell
# Windows PowerShell（優先使用 py；完整 W1-W6 含 ML 測試）
py -m pip install -c requirements.lock.txt -e ".[ml]"
```

```bash
# Linux / GitHub Actions CI（完整 W1-W6 含 ML 測試）
python -m pip install -c requirements.lock.txt -e ".[ml]"
# Linux CPU-only ML 執行期（使用官方 xgboost-cpu==3.2.0 輪子，移除 Linux nvidia-nccl-cu12）
python -m pip install -c requirements.lock.txt -e ".[ml-cpu]"
# 選配 PostgreSQL 持久化 Adapter（W6c2b1；Lite Vercel Runtime 不安裝）
python -m pip install -c requirements.lock.txt -e ".[ml,postgres]"
# 僅安裝輕量 API / MOENV 核心（Vercel Serverless Lite 建置）
python -m pip install -c requirements.lock.txt -e .
```

### Python 執行期套件清單、授權與跨版本相容性（2026-12-01 核實）

| 套件 | 類型 | `pyproject.toml` 範圍 | `requirements.lock.txt` 鎖定版本 | 授權 | 用途與相容性 |
|---|---|---|---|---|---|
| `python-dotenv` | 直接依賴 | `>=1.0.0,<2.0.0` | `1.2.4` | BSD-3-Clause | 載入本機 `.env`（不覆蓋非空系統環境變數）；支援 Python 3.10–3.14 |
| `numpy` | 直接依賴 | `>=2.2.0,<3.0.0` | `2.2.6`（`<3.11`）／`2.4.4`（`>=3.11`） | BSD-3-Clause | W3 特徵矩陣與數值運算；預編譯 wheel 支援 Windows／Linux 與 Python 3.10–3.14 |
| `scipy` | 直接依賴 | `>=1.15.0,<2.0.0` | `1.15.3`（`<3.11`）／`1.17.1`（`>=3.11`） | BSD-3-Clause | `scikit-learn` 與 `xgboost` 底層稀疏矩陣／線性代數依賴 |
| `scikit-learn` | 直接依賴 | `>=1.7.0,<2.0.0` | `1.7.2` | BSD-3-Clause | `Pipeline`、`SimpleImputer`、`StandardScaler`、`Ridge`、`RandomForestRegressor` |
| `joblib` | 直接依賴 | `>=1.5.0,<2.0.0` | `1.5.3` | BSD-3-Clause | 模型封包序列化（限內部受信任產物並強制 SHA256 核對）與樹模型平行執行 |
| `xgboost` | 選配依賴（`[ml]`） | `>=3.1.0,<4.0.0` | `3.2.0` | Apache-2.0 | `XGBRegressor`（`tree_method="hist"`）；支援 Python 3.10–3.14 |
| `xgboost-cpu` | 選配依賴（`[ml-cpu]` Linux） | `>=3.1.0,<4.0.0; platform_system == 'Linux'` | `3.2.0; platform_system == "Linux"` | Apache-2.0 | Linux CPU-only 官方輪子（`5.34 MB`），提供相同 `xgboost` 命名空間且不依賴 `nvidia-nccl-cu12` |
| `fastapi` | 直接依賴（W5） | `>=0.115.0,<1.0.0` | `0.142.2` | MIT | W5 REST API 路由、OpenAPI 規格、CORS 與依賴注入 |
| `uvicorn` | 直接依賴（W5） | `>=0.32.0,<1.0.0` | `0.54.0` | BSD-3-Clause | W5 ASGI 伺服器（`py -m airguard.api`） |
| `httpx` | 直接依賴（W5） | `>=0.27.0,<1.0.0` | `0.28.1` | BSD-3-Clause | FastAPI `TestClient` 離線 API 整合測試支援 |
| `starlette` / `pydantic` / `pydantic-core` | 間接依賴（`fastapi`） | — | `1.7.0` / `2.13.5` / `2.46.5` | BSD-3-Clause / MIT | FastAPI 底層請求處理與嚴格輸入 Schema 驗證（`extra="forbid"`） |
| `threadpoolctl` | 間接依賴（`scikit-learn`） | — | `3.8.0` | BSD-3-Clause | BLAS／OpenMP 執行緒控制 |
| `nvidia-nccl-cu12` | 間接依賴（Linux `xgboost`） | — | `2.32.7; platform_system == "Linux"` | NVIDIA Redistribution | `xgboost==3.2.0` 於 Linux 輪子聲明之執行期相依；Windows 不安裝 |
| `psycopg` / `psycopg-binary` | 選配依賴（`[postgres]`） | `>=3.2.0,<4.0.0` | `3.3.6` | LGPL-3.0-or-later | W6c2b1 PostgreSQL 逐時持久化 Adapter 驅動（模組採延遲匯入，Lite Vercel Runtime 預設不安裝） |

> **未引入重型非必要套件**：核心執行期依賴刻意不引入 PyTorch、TensorFlow、LightGBM、SHAP（屬 P1）或 `pandas`，避免 CI 體積膨脹與多餘授權風險。

## 2. W5 Next.js 前端依賴與單一鎖檔策略

`app/` 使用 npm 並提交唯一鎖檔 [`app/package-lock.json`](../app/package-lock.json)；本機與 GitHub Actions Web CI（Node.js 22）統一執行 `npm ci`。

| 套件 | 類型 | `app/package.json` 版本 | 授權 | 用途 |
|---|---|---|---|---|
| `next` | 執行期 | `15.5.29` | MIT | App Router 前端框架與 `/api/v1/*` Server-side Rewrite（已升級至 2026-11 安全修補版） |
| `react` / `react-dom` | 執行期 | `19.3.1` | MIT | UI 元件與客戶端互動狀態（2026 最新 React 19 修補版） |
| `leaflet` | 執行期 | `^1.9.4` | BSD-2-Clause | 臺中官方測站地圖與 OpenStreetMap 圖磚顯示 |
| `lucide-react` | 執行期 | `^0.469.0` | ISC | 一致性向量圖示 |
| `tailwindcss` / `postcss` / `autoprefixer` | 開發依賴 | `^3.4.17` / `^8.5.3` / `^10.4.20` | MIT | 響應式版面樣式系統 |
| `typescript` / `eslint` / `eslint-config-next` | 開發依賴 | `^5.7.3` / `^9.21.0` / `15.5.29` | Apache-2.0 / MIT | 靜態型別與程式碼品質檢查 |
| `vitest` / `@vitejs/plugin-react` / `@testing-library/react` / `jsdom` | 開發依賴 | `^5.1.2` / `^5.0.0` / `^16.2.0` / `^26.0.0` | MIT | 前端元件與非同步競態單元測試（11 項；升級至 Vitest 5.1.2 移除 `tinypool`/`@vitest/mocker` 風險） |
| `@playwright/test` | 開發依賴 | `^1.51.1` | Apache-2.0 | 桌面／手機真實瀏覽器 E2E、失效與延遲競態驗證（4 組） |

> **`npm audit` 核實紀錄（2026-12-01）**：升級 `next@15.5.29`、`eslint-config-next@15.5.29`、`react@19.3.1`、`vitest@5.1.2` 後，已清除原本全部 3 項 Critical（Next.js 執行期、`tinypool`）與 `sharp` High 風險。目前 `npm audit` 剩餘 2 項（1 high / 1 moderate），皆為 `next@15.5.29` 內建編譯期子依賴 `postcss <= 8.5.22`（`npm` 建議升至重大版本 `next@16.4.6`），僅於靜態 CSS 建置期執行，不處理任何不可信外部 CSS；列為 W6 公開部署前升版追蹤項。

## 3. 專案治理規範

1. **Python**：遵循 `requires-python >=3.10`；CI 以 Python 3.11、3.12 執行 unit tests 與合成 CLI 冒煙測試。開發者應在 PR 說明本機 Python 版本（目前實測本機為 Windows Python `3.14.3`、Node.js `24.22.1`）。
2. **新增 Python 依賴**：先列用途、授權、安全與版本需求；在 `pyproject.toml` 明確聲明版本範圍，並同步更新單一 `requirements.lock.txt` 與 CI 安裝步驟；**不要同時混用多份來源不一致的 lockfile**。
3. **Next.js**：`app/` 僅維護單一 `app/package-lock.json`（不混用 yarn／pnpm 鎖檔）；CI 使用 `npm ci`、`npm run lint`、`npm run typecheck`、`npm test`、`npm run build` 與 `npm run test:e2e`。
4. **模型可重現性**：紀錄 Python／ML 套件版本、訓練程式 Git SHA、資料 SHA256、Frozen Split Manifest SHA256、random seed、特徵規格版本、切分與模型封包雜湊。模型檔保存於 Git ignored `models/` 或 `experiments/outputs/`，載入前強制驗證 `bundle_manifest.json` 檔案雜湊且僅限受信任內部產物。
5. 不在 CI 安裝未使用的大型套件，不在 PR 寫「已鎖定」但沒有提交或測試實際鎖檔；依賴變更須經 ChatGPT GitHub PR Review 檢視並由專案負責人確認後合併（依 [AGENTS.md](../AGENTS.md) 單人負責人協作流程，不要求第二位真人 Approve）。
