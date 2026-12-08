# AirGuard AI Web Dashboard（W5–W6a）

本目錄包含 AirGuard AI 的 **Next.js（App Router）+ TypeScript + Tailwind CSS** 響應式前端介面，透過同源 Server-side Rewrite（`/api/v1/*` → `AIRGUARD_API_BASE_URL`）串接 `src/airguard/api/` FastAPI 後端，**絕不在前端程式碼或 `NEXT_PUBLIC_*` 環境變數暴露 `MOENV_API_KEY` 或 `AIRGUARD_LLM_API_KEY`**。

- **本機開發／CI**：未設定 `AIRGUARD_API_BASE_URL` 時預設連至 `http://127.0.0.1:8000`。
- **Vercel Preview／Production 部署（Fail-Closed）**：未設定 `AIRGUARD_API_BASE_URL` 或設定為非公開 HTTPS（如 `http://127.0.0.1:8000`）時，**絕不回退 `127.0.0.1`**，改由 `src/app/api/v1/[...path]/route.ts` 回傳 `503 backend_not_configured`／`invalid_production_api_base_url` 並在介面顯示 `Backend Not Configured` 警示橫幅。完整雙專案部署步驟見 [docs/w6-vercel-deployment.md](../docs/w6-vercel-deployment.md)。

## 功能一覽

- **誠實模式標示**：明確區分 **離線合成示範（`Synthetic Demo`，含「合成示範資料，非即時監測」橫幅與 8 種失效／邊界情境切換）** 與 **正式模式（`Live Mode`）**，以及目前 Agent 為 **`Rule-only`** 確定性規則編排（未接外部 LLM）。
- **臺中六站互動地圖與清單（`AQX_P_07`）**：使用 Leaflet + OpenStreetMap 底圖顯示具合法 TWD97 座標之官方測站，並提供搜尋與清單選站；座標缺失時不捏造圖釘。
- **語意嚴格分離**：
  - **官方 AQI 卡（`AQX_P_432`）**：獨立顯示官方 AQI、當小時 PM2.5 觀測、PM2.5 移動平均、發布／擷取時間（`Asia/Taipei`）、新鮮度徽章及環境部官方活動指引（`moenv-aqi-rules-2025.1`）；過期（`>3h`）或快取時明確降級並停止即時建議。
  - **W3 離散 1／3／6h PM2.5 預測卡與走勢圖**：僅呈現模型驗證之 `1h`、`3h`、`6h` 離散時點與 Validation MAE 參考，明示「非官方未來 AQI」、「虛線僅作視覺連接，不代表 2／4／5h 預測」，歷史缺值保留空白斷點不補 0。
- **活動時段保守比較（FR-06）與測站濃度×時間估算（FR-08）**：單位 `μg·h/m³`，顯示資料覆蓋率、分段明細表與「非個人真實吸入劑量」聲明；時長超過離散預測覆蓋（如 `2h`）時明確回報 `partial` 與未覆蓋缺口（不補 0）。
- **W4 Domain Agent 查詢介面**：呈現 `status`、`planner_mode`、`verify_output` 檢查結果、限制說明、官方來源引用卡與可展開之去敏 Tool Trace。

## 本機開發與測試指令（Windows PowerShell）

> Windows PowerShell 執行原則若停用 `.ps1`，請使用 `npm.cmd` 與 `npx.cmd`。

```powershell
# 1. 安裝鎖定依賴（需 Node.js >= 20）
npm.cmd --prefix app ci

# 2. 靜態檢查、型別檢查與 Vitest 元件測試
npm.cmd --prefix app run lint
npm.cmd --prefix app run typecheck
npm.cmd --prefix app test

# 3. 正式建置
npm.cmd --prefix app run build

# 4. Playwright E2E（會自動啟動 FastAPI 合成示範後端與 Next.js 伺服器）
npx.cmd --prefix app playwright install chromium
npm.cmd --prefix app run test:e2e
```

## 本機同時啟動前後端（離線合成示範）

請開啟兩個 PowerShell 視窗：

```powershell
# 視窗 1：啟動 FastAPI（預設 --mode synthetic_demo，不需 API Key）
py -m airguard.api --mode synthetic_demo --host 127.0.0.1 --port 8000

# 視窗 2：啟動 Next.js Web（瀏覽器開啟 http://127.0.0.1:3000）
npm.cmd --prefix app run dev
```

若本機已設定 `.env`（`MOENV_API_KEY`）與受信任模型封包（`models/w3_taichung6/`），可改用 `--mode live` 啟動後端並在介面切換至「正式模式（Live）」。
