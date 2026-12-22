# AirGuard AI｜期末專題交付檢核清單（Submission Checklist）

> **文件定位**：本清單為團隊自我盤點之**展示與交付輔助工具**，**不冒稱**為授課教師之官方評分表或強制規範。凡尚未取得課程正式公告確認之格式需求，一律標記為 **`待確認`**。

---

## 1. 已完成之技術與文件交付核對

| 檢核項目 | 狀態 | 對應位置與可查驗依據 |
|---|---|---|
| **GitHub Repository 公開與首屏更新** | ✅ 已完成 | [`README.md`](../../README.md)（首屏 Live Demo 網址、2026-12-22 實機 Live 截圖、3 層功能狀態表、7 步操作流程、統一最新測試數與歷史快照分離） |
| **正式線上系統（Vercel 雙專案 Live-first）** | ✅ 已完成 | https://air-guard-ai-mu.vercel.app/ （前端 `air-guard-ai` ＋ 後端 `air-guard-ai-pm7m`；2026-12-22 唯讀驗證 `health`/`stations`/`aqi`/`history` 全數 `HTTP 200`、`is_synthetic=false`） |
| **正式 Live Production 實機截圖（5 張）** | ✅ 已完成 | [`docs/screenshots/w6-final-live/`](../screenshots/w6-final-live/)（桌面 Live 首屏地圖、官方 AQI＋24h 趨勢＋ML 降級、活動 0%＋Rule-only Agent Tool Trace、手機 `390×844` Live、手動 Synthetic Demo 對照） |
| **證據化期末專題最終報告（Markdown）** | ✅ 已完成 | [`docs/final/AirGuard_AI_Final_Report.md`](AirGuard_AI_Final_Report.md)（涵蓋背景、範圍、資料、雙架構 Mermaid、W2/W3/W4 實測指標、Live 實拍、限制與未來 Gate，所有數值皆對應原報告） |
| **現場展示腳本（5–8 分鐘）** | ✅ 已完成 | [`docs/final/demo-script.md`](demo-script.md) |
| **W1–W6 原始驗證報告與凍結切分 Manifest** | ✅ 已完成 | [`docs/w1-data-integration.md`](../w1-data-integration.md) ～ [`docs/w6c2b2b-live-first-release-prep.md`](../w6c2b2b-live-first-release-prep.md)、[`experiments/w2_frozen_split_manifest_taichung6.json`](../../experiments/w2_frozen_split_manifest_taichung6.json) |
| **自動化 CI 與測試證據** | ✅ 已完成 | Python 150 離線 ＋ 5 PostgreSQL 16 ＝ 155 項、Linux Py3.12 CPU-only（`0.00 MiB` CUDA）合成 Parity、Vitest 30/30、Playwright E2E 6/6、前後端 Vercel Preview `READY` |
| **歷史 Proposal Word／PPT 保留** | ✅ 已完成 | [`docs/proposal/`](../proposal/) 完整保留原始版、v3 版與 Deep Research 補強版（未覆蓋原檔） |
| **安全與機密零洩漏檢查** | ✅ 已完成 | 無 `.env`、API Key、`.joblib` 模型檔、原始 `data/raw/` 或私人路徑提交至倉庫或公開報告 |

---

## 2. 誠實邊界聲明核對（簡報與報告一致）

- [x] `real_w3_linux_py312_abi_parity=blocked`（未安裝本機 WSL2／Docker／Podman，未上傳私有 `.joblib`）
- [x] `private_model_delivery=not_run`、`vercel_real_ml_function_size=not_run`、`ml_live_verified=not_run`
- [x] `cloud_postgres=not_configured`、`hourly_collector_schedule=disabled`（明確區分 `AQX_P_13` 官方歷史 API 與雲端持久化收集器）
- [x] `external_llm_verified=not_run`（現行 Rule-only Planner，不以 Mock LLM 冒充真實 LLM）
- [x] `w3_test_split=sealed_not_evaluated`（W3 Test 維持密封未評分）
- [x] Issue #40 維持 **OPEN / HOLD**（未於本階段擅自授權雲端資源或關閉）

---

## 3. 尚未確認之課程繳交要求（請專案負責人依課程公告核對）

| 項目 | 目前狀態 | 備註 |
|---|---|---|
| **是否須將最終報告轉檔為 PDF 或 DOCX 上傳教學平臺** | ⏳ **`待確認`** | 目前已完成版本化 Markdown 主檔 [`AirGuard_AI_Final_Report.md`](AirGuard_AI_Final_Report.md)；確認課程規定後再決定是否匯出 PDF／DOCX |
| **是否須製作期末定稿簡報（PPTX / Google Slides）** | ⏳ **`待確認`** | 既有期中 Proposal 簡報留存於 `docs/proposal/`；可依 [`demo-script.md`](demo-script.md) 與 5 張新截圖整理期末簡報 |
| **是否須錄製備用系統操作影片（Demo Video）** | ⏳ **`待確認`** | 若課程要求離線影片檔，可依 `demo-script.md` 7 步驟錄製 |
| **是否有規定頁數上限、特定引用格式或組員貢獻表** | ⏳ **`待確認`** | 目前維持第二組三人名單而不虛構分工；待課程公告確認後再補列 |
| **W6b2 Artifacts 到期保存（2026-12-23）** | ⚠️ **`提醒保存`** | [Run #48260623830](https://github.com/sam052003/AirGuard-AI/actions/runs/48260623830) 與 [Run #48261195869](https://github.com/sam052003/AirGuard-AI/actions/runs/48261195869) 兩個 GitHub Actions Artifacts 預計 2026-12-23 到期，請負責人提前下載本機留存 |
