# AirGuard AI｜API Contract v0.3（W5 FastAPI HTTP API 已實作；外部部署狀態依實際驗證標記）

**重要**：此處為 FastAPI 後端（`src/airguard/api/`）、Next.js 前端（`app/`）、W4 Agent 與自動化契約測試共用的正式 HTTP 與資料契約。若變更契約，必須於同一 PR 同步更新 `docs/schemas/`、後端 Pydantic 模型、前端 TypeScript 型別與測試。JSON Schema 參考 [query](schemas/query.schema.json)、[report](schemas/report.schema.json) 與 [w5-api](schemas/w5-api.schema.json)。

## 契約變更記錄
- **v0.3（2026-12-21，W5＋W6a／W6b1／W6c2a 強化）**：實作 7 項 FastAPI HTTP `/api/v1/*` 端點（`health`、`stations`、`aqi`、`history`、`forecast`、`activity/estimate`、`agent/query`），新增 `docs/schemas/w5-api.schema.json`，定義 `live`／`synthetic_demo` 明確分流（預設保留 `AIRGUARD_DATA_MODE=synthetic_demo`）、Server Time Policy（分離 `server_time_utc`、`origin_at_utc` UTC 整點時槽與 `latest_valid_observed_at_utc`，並防止整點對齊掩蓋資料過期）、`AQX_P_432` 分欄解析 `official_aqi`／`observed_pm25_ug_m3`／`pm25_moving_avg_ug_m3`、`AQX_P_13` 揭露 `accessible_range` 與日更新延遲、未來活動嚴禁以當下／歷史觀測替代未來預測（`future_window_requires_verified_forecast` 與 `verified_future_coverage_ratio`）、歷史區間真分頁與 `historical_range_not_supported` 明確揭露、**W6c2a Live 模型載入強制核對負責人外部核准之 `AIRGUARD_MODEL_MANIFEST_SHA256`（未鎖定／格式錯誤／雜湊不符／非預期合成封包皆 fail-closed 回傳 503）並於 `/health` 分離 `model_bundle_present`、`manifest_pinned`、`linux_abi_verified`、`hourly_history_fresh_verified`、`ml_live_verified` 狀態旗標**、CORS 白名單、串流 64 KiB 請求上限、POST 與 Live MOENV GET 速率限制（429）、`Cache-Control: no-store` 與 HTTP 狀態對映。
- **v0.2（2026-12-01，W4）**：於 `report.schema.json` 擴充選填結構化欄位 `planner_mode`、`official_guidance`、`exposure_estimate`、`clarification_prompts`、`tool_trace`、`verification`，並確立 Agent 資料與時間信任邊界。
- **v0.1（2026-11-24）**：初版規劃契約。

## 基本規則與安全邊界
1. **Base URL 與部署 Proxy Fail-Closed**：本機 FastAPI 預設 `http://127.0.0.1:8000/api/v1`；Next.js 前端透過同源 Server-side Rewrite（`AIRGUARD_API_BASE_URL`）呼叫後端。於 Vercel 部署環境（`VERCEL=1`／`VERCEL_ENV=preview|production`）若未設定或設為非公開 HTTPS 網址，前端不回退 `127.0.0.1`，改由 `/api/v1/[...path]` fallback Route Handler 回傳 `503`（`status="unavailable"`、`reason="backend_not_configured"|"invalid_production_api_base_url"`、`is_synthetic=false`、`Cache-Control: no-store`）。所有動態回應強制標頭 `Cache-Control: no-store` 與 `X-AirGuard-Trace-Id`。
2. **資料模式嚴格分流（`data_mode`）**：
   - `live`：呼叫環境部官方 API（需伺服器端 `MOENV_API_KEY`）與受信任本機 W3 模型封包；若缺少金鑰或模型封包，誠實回傳 `503` + `status="unavailable"`，絕不偷偷改回合成假資料。
   - `synthetic_demo`：使用固定合成測試資料與固定基準時間（`2026-12-01T06:00:00+00:00`），所有回應強制附帶 `data_mode="synthetic_demo"` 與 `is_synthetic=true`，UI 必須明顯標示「合成示範資料，非即時監測」。
3. **Server Time Policy 與整點時槽對齊**：
   - `live` 模式下查詢基準時間一律由後端注入受信任 `server_time_utc`（精確至秒）；若客戶端於 `live` 模式傳入早於現在 > 5 分鐘的 `as_of`，一律拒絕（`422`）以避免將過期資料偽裝為即時狀態。
   - W3 逐時特徵查詢之 `origin_at_utc` 由伺服器獨立對齊至已完成 UTC 整點（`minute=second=microsecond=0`），仍由伺服器鎖定不可由 LLM／客戶端改寫；官方 AQI 新鮮度（`<=3h`）與 W3 最新觀測新鮮度（`<=2h`）均**仍嚴格依真實 `server_time_utc` 檢核**，絕不以整點對齊掩蓋過期資料。
   - API 內部與儲存統一使用含明確時區的 UTC ISO-8601；前端顯示預設轉換為 `Asia/Taipei`。未知的 `published_at_utc` 保持 `null`，絕不以 `retrieved_at_utc` 冒充。
4. **語意分離、嚴禁歷史代未來與零外插**：
   - 官方 AQI（`AQX_P_432`）、官方當小時 PM2.5、移動平均 PM2.5 與 W3 1／3／6h 預測逐時 PM2.5（`μg/m³`）嚴格分欄，禁止換算或命名為「未來官方 AQI」。
   - 預測與活動比較僅支援離散時距 `{1, 3, 6}` 小時；禁止內插 2／4／5h 或外插 >6h。
   - 未來活動（`+1/+3/+6h`）**絕不可在缺少已驗證 W3 預測時回退使用當下 `AQX_P_432` 或歷史 `AQX_P_13` 觀測值冒充未來濃度**；若無對應預測則回傳 `503 unavailable`、`exposure_index_ug_h_m3=null`、`coverage_ratio=0`、`verified_future_coverage_ratio=0`；若請求明示 `source_preference="official_observed_pm25"|"history"` 用於未來時段，回傳 `422 needs_input`（`reason="future_window_requires_verified_forecast"`）。
   - 暴露指數 `exposure_index_ug_h_m3 = Σ(C × Δt)`（`μg·h/m³`）為測站尺度估算，`is_personal_inhaled_dose` 恆為 `false`；缺段不補 0，必揭露 `coverage_ratio`、`verified_future_coverage_ratio` 與缺失時段。
5. **信任邊界與秘密保護**：
   - `POST /api/v1/forecast` 拒絕客戶端傳入原始 `observations`；`POST /api/v1/activity/estimate` 拒絕客戶端傳入自填濃度冒充官方／已驗證估算。
   - `MOENV_API_KEY`、`AIRGUARD_LLM_API_KEY` 與本機模型實體路徑僅留存伺服器端，絕不出現於 `NEXT_PUBLIC_*`、HTTP 回應、錯誤訊息或日誌。

## 實作端點（v0.3）

| Endpoint | Method | Request 參數／Body | Response 核心欄位與限制 |
|---|---|---|---|
| `/api/v1/health` | `GET` | 選填 `mode`（`live`/`synthetic_demo`） | `status`、`data_mode`、`readiness`（`moenv_ready`、`model_bundle_ready`、`model_bundle_present`、`manifest_pinned`、`model_trust_status`、`model_rejection_reason`、`linux_abi_verified`、`hourly_history_fresh_verified`、`ml_live_verified`、`llm_ready`、`planner_mode`、`rule_version`；絕不曝露金鑰、環境變數值與本機路徑） |
| `/api/v1/stations` | `GET` | `county?`、`limit`（1..1000）、`mode?`、`scenario?` | `status`、`data_mode`、`is_synthetic`、`stations[]`（含 `station_id`、`station_name`、`county`、`longitude_twd97`、`latitude_twd97`、`coordinate_system`、`coordinate_status`、`map_coordinates`（僅經範圍驗證之 WGS84 近似點，缺座標必為 `null`））、`sources`、`trace_id` |
| `/api/v1/aqi` | `GET` | 必填 `station_id`、`population_group?`（`general`/`sensitive`/`unspecified`）、`mode?`、`scenario?` | `status`、`data_mode`、`official_aqi`（獨立 `official_aqi`/`observed_pm25_ug_m3`/`pm25_moving_avg_ug_m3`/`published_at_utc`/`retrieved_at_utc`/`freshness_status`/`is_cached`）、`official_guidance`（`moenv-aqi-rules-2025.1`）、`sources`、`limitations`、`trace_id` |
| `/api/v1/history` | `GET` | 必填 `station_id`、`hours`（1..168，預設 24）、`start_at?`、`end_at?`（含時區，單雙側總窗皆 `<=168h` 且不可為未來）、`mode?`、`scenario?` | `status`、`reason`、`data_mode`、`station_id`、`requested_range`、`accessible_range`、`averaging_window="hourly"`、`unit="μg/m³"`、`observations[]`（UTC 時間戳、缺值為 `null` 不補 0、`quality_flag`）、`quality`、`sources`、`limitations`、`trace_id`；超出資料來源可存取範圍必回 `503 unavailable`（`reason="historical_range_not_supported"`）；上游逾時／worker 配額滿載／可預期上游擷取解析失敗回 `503 unavailable`（`history_range_timeout`、`history_worker_pool_exhausted`、`history_upstream_unavailable`），保留 `requested_range` 與零密鑰洩漏；尾部資料時間短於 `end_at` 回 `200 partial`（`partial_temporal_coverage`）；真正未預期程式缺陷保留 `500` |
| `/api/v1/forecast` | `POST` | JSON `{station_id, horizons∈{1,3,6}[], mode?, scenario?}`（`extra="forbid"`，禁止傳 `observations`） | `status`、`data_mode`、`station_id`、`server_time_utc`、`origin_at_utc`（UTC 整點對齊）、`latest_valid_observed_at_utc`、`observation_age_hours`、`slot_alignment_lag_minutes`、`forecasts[]`（僅 1/3/6h、`pm25_ug_m3`、`model_version`、`error_reference`、`observation_age_hours`、`freshness_warning`）、`sources`、`limitations`、`trace_id` |
| `/api/v1/activity/estimate` | `POST` | JSON `{station_id, activity_type?, population_group, candidate_horizons[], duration_hours, source_preference?, mode?, scenario?}`（`extra="forbid"`，禁止傳自填濃度／`segments`，亦拒絕以 `official_observed_pm25`/`history` 替代未來時段） | `status`、`reason`、`data_mode`、`as_of_utc`、`forecast_origin_utc`、`window_comparison`（保守 MAE 門檻啟發式）、`exposure_estimate`（`μg·h/m³`、`coverage_ratio`、`verified_future_coverage_ratio`、`segments[]`、`is_personal_inhaled_dose=false`；無未來預測必回 `503 unavailable`、`coverage_ratio=0`）、`official_guidance`、`sources`、`limitations`、`trace_id` |
| `/api/v1/agent/query` | `POST` | 符合 `query.schema.json` + 選填 `mode`／`scenario` | 嚴格符合 `report.schema.json`（由 W4 `AirGuardAgent.run()` + `verify_output` 產生），含 `planner_mode`（無真實 LLM Key 時明示 `rule_only`）、`tool_trace`（去敏）、`verification`、`trace_id` |

## HTTP 與應用程式狀態對映
- `200`：`status` 為 `ok` 或 `partial`（`partial` 必於 `limitations` 說明缺漏原因；`status` 不得被 HTTP 200 遮蓋）。
- `400` / `422`：`status="needs_input"`（缺參數、未指定族群、站點／時間歧義，或輸入未通過 Pydantic／JSON Schema 驗證）。
- `422`：`status="out_of_horizon"`（請求超出 1／3／6h 已驗證模型時距，禁止外插）。
- `413`：請求主體超過伺服器大小上限（64 KiB）。
- `429`：超過每 IP 速率限制（涵蓋昂貴 POST 端點與 `mode=live` 上游 GET 端點 `/stations`、`/aqi`、`/history`，含安全 `trace_id`；`synthetic_demo` GET 與 `/health` 不受影響）。
- `503`：`status="unavailable"`（官方 API 故障／逾時、缺少金鑰、模型封包缺失、過期／快取官方 AQI 無法作即時判斷或跨請求 worker 配額滿載）。
- `500`：未預期伺服器錯誤，僅回傳安全錯誤訊息與去敏 `trace_id`，絕不曝露金鑰、實體路徑或堆疊資訊。

## Agent 查詢／回覆示例（**合成示例**）
請參考 [request](examples/agent-query-request.json)、[response](examples/agent-query-response.json)。示例內 999 號站點與 AQI 為**合成測試值**，不可顯示為臺灣目前即時 AQI。

## 契約變更流程
1. 修改本檔及對應 `docs/schemas/*.json`，註明契約版本及相容性影響。
2. 同步更新 `src/airguard/api/schemas.py`、`app/src/types/api.ts` 與 `tests/test_api.py`／`tests/test_contracts.py`。
3. 同一 PR 更新 `DESIGN.md` 與前端調用端，避免前後端字段脫鉤。
