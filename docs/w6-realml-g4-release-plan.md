# AirGuard AI｜W6-RealML-G4 Full Live ML 整合與上線操作書

**對應 Issue**：`#40`（W6c2b2b-Release｜Production Release HOLD）、`#45`（G1）、`#48`（G2）、`#50`（G3）  
**最後更新**：2026-12-25  
**目前階段**：**`G4_INTEGRATION_READY_PENDING_G3_WARMUP_AND_OWNER_CLOUD_AUTH`**

---

## 1. 目前實測 Gate 總覽（誠實反映真實狀態）

| Gate / Phase | 狀態 | 實測證據與剩餘門檻 |
|---|---|---|
| **G1｜真實 18 模型 Linux Py3.12 Parity** | **`passed`**（短期資產待清理） | Private Run `51063903844`（`18/18`、`max_abs_diff_ug_m3=0.0`、`nvidia_cuda_mib=0.0`、`cold_load_ms=462.56`）。本機已核對 `models/w3_taichung6_selected18/` 18 檔 SHA256 與三組 Manifest SHA 全數通過（`verify_canary_bundle_before_load=PASS`）。**短期 Release `w3-g1-parity-20261222` 清理期限 `2026-12-29`**；在永久私有模型儲存就緒前，不得刪除唯一線上副本（本機保有完整 54＋18 檔原始備份）。 |
| **G2｜隔離 Vercel ML Canary（18/18）** | **`accepted`** | `airguard-w3-ml-canary`（`prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`、`dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J` READY，最佳化前 `244.11 MB` / Lambda `47.10 MiB`、`18/18` 推論 PASS）。 |
| **Phase A（G3）｜Neon 逐時資料與 42 維特徵** | **`in_progress_warmup`** | PR #57（`afaeed19bdb9f8f49fbd20b7e6178cdb55cae411`）已合併啟用每小時 `:20 UTC` 排程；首次真實收集 Run `51778009920`（`2026-12-25 11:29 UTC`）`6/6` 站插入成功、`freshness_lag_hours=0.501h`、`blocked_warmup`（`1/6` 筆）。預計再經 **5 次 `:20 UTC` 排程（約 5 小時）** 累積滿 `valid_history_24h >= 6` 並達成 `ready_with_missing_long_lags`（滿 7 天達 `ready_full_lags`）。 |
| **Phase B｜G4 永久私有模型交付** | **`passed_on_isolated_canary`** | 已於 Hobby `$0` Private Blob Store `store_6rjozj7KUJf091XU`（`airguard-w3-g4-private-models`、`access=private`、`iad1`）上傳 `w3_taichung6_selected18.tar.gz`（`13,175,415 bytes`、`sha256=3cc9fd30bf6e23a3bf5164a133e9cd7c7c2cc065ae009185937764086f567f16`），實測未授權 GET 回 `403`、授權 GET 回 `200` 且 SHA256 精確相符。隔離 Canary 部署 `dpl_23EyuWvi8L2JVWo4Ed9nPgRNYviN`（`0f83ce3`）已實測 `delivery_source=vercel_private_blob`、`blob_token_mode=vercel_rw_token_get_only_fallback`、`cold_download_ms=135.48ms`、`18/18` 真實推論 `HTTP 200`、`peak_rss_mib=229.08`、`nvidia_cuda_mib=0.0`。 |
| **Phase C｜Neon `airguard_api_reader` Pooled TLS 整合** | **`code_ready_pending_owner_reader_setup`** | `canary/` 已新增 `psycopg[binary]==3.3.6` 並接入 `create_hourly_store_from_env(default_auto_migrate=False)`；新增 [scripts/w6_realml_g4_neon_reader_setup.py](../scripts/w6_realml_g4_neon_reader_setup.py) 專責首次安全建立隔離 Canary `airguard_api_reader` Pooled TLS（`-pooler`）Sensitive Env（唯讀四項探針全拒、既有 `AIRGUARD_DATABASE_URL` 預檢 Fail-Closed、非破壞性歸屬清理）。 |
| **Phase D｜6 站端到端＋7-Case Live ML Smoke** | **`offline_verified_cloud_pending`** | 離線完整 6 站端到端測試＋7-Case `w6c_live_ml_smoke.py` 全數通過；雲端隔離 Canary 實測待 Phase A 暖機達 6 筆＋Phase B/C 憑證配置後執行。 |
| **Phase E / F｜Production 切流與最終驗收** | **`HOLD`（待 Owner 核准）** | 既有 Lite Production（`air-guard-ai`、`air-guard-ai-pm7m`）目前零異動；須於隔離 Canary 通過 7-Case Live ML Smoke 後，由 Owner 獨立授權切流。 |

---

## 2. 永久私有模型儲存方案比較（Phase B，維持 `$0` 免費額度）

| 方案 | 設定值（`AIRGUARD_MODEL_DELIVERY_SOURCE`） | 優點 | 必要 Owner 授權與限制 |
|---|---|---|---|
| **方案 A（推薦）：Vercel Private Blob Store** | `vercel_private_blob` | 位於 Vercel 同區（`iad1`），冷啟動下載延遲最低；`12.57 MiB` 遠低於 Hobby 免費儲存額度；程式明文鎖定 `*.private.blob.vercel-storage.com` 並拒絕 Public Blob；不依賴即將於 `2026-12-29` 清理的短期 G1 Release | 需 Owner 登入 Vercel Dashboard 確認 Hobby 方案可建立 **Private** Blob Store（`$0` 不升級付費），取得唯讀 `AIRGUARD_CANARY_BLOB_READ_TOKEN` 並上傳 `w3_taichung6_selected18.tar.gz` |
| **方案 B（零新服務備選）：長期專用 Private GitHub Release** | `github_private_release` | 零新增雲端服務（`$0`），重用既有機制與 `repo.private === true` 驗證 | 須建立獨立於短期 G1 Tag（`w3-g1-parity-20261222`）之長期私有 Release，並訂定唯讀 Fine-grained PAT 定期輪替排程（不可永久共用即將過期之 7 天 PAT） |

---

## 3. `GET /api/v1/health?mode=live` 實時真值契約（Phase F，分離 `ml_runtime_ready` 與 `ml_live_verified`）

`AirGuardAPIService.get_health(mode="live")` 嚴格分離「執行期就緒（`ml_runtime_ready`）」與「雲端 7-Case 驗收通過（`ml_live_verified`）」：
- `hourly_history_fresh_verified`：呼叫 `assess_six_station_42_feature_readiness()`（帶 60s 短 TTL 快取，錯誤 fail-closed），僅當臺中六站 `28,29,30,31,32,88` 全數滿足 `freshness <= 2.0h`、`valid_history_24h >= 6` 且 42 維因果組裝無錯（`ready_with_missing_long_lags` 或 `ready_full_lags`）時始為 `true`；暖機期誠實回報 `hourly_store_status="blocked_warmup"`、`hourly_history_fresh_verified=false`。
- `model_bundle_ready`／`manifest_pinned`／`model_trust_status`：經 `CanaryModelRuntime`（或本機 `resolve_trusted_forecast_service`）通過雙重 Manifest SHA256、18 檔 SHA256 與 42 維特徵驗證後，分別為 `true`、`true`、`"verified_pinned"`。
- `linux_abi_verified`：僅於 Linux 執行環境且經 `CanaryModelRuntime` 實測 `nvidia_cuda_mib == 0.0` 時始為 `true`。
- `ml_runtime_ready`：僅當 `moenv_ready=true`、`model_bundle_ready=true`、`manifest_pinned=true`、`model_trust_status="verified_pinned"`、`linux_abi_verified=true`、`hourly_store_configured=true` 且 `hourly_history_fresh_verified=true` 同時成立時始為 `true`。
- `ml_live_verified`：**不可由普通布林環境變數或 `/health` 自行宣告**；必須同時滿足 `ml_runtime_ready=true` 且具備以伺服器專屬 `AIRGUARD_ATTESTATION_HMAC_KEY` 驗簽通過之 `w6c.live_ml_smoke_attestation.v1` 驗收憑證，精確綁定當前 `VERCEL_DEPLOYMENT_ID`、`model_version`、`selected_manifest_sha256`、`parent_bundle_manifest_sha256` 與完整 7/7 passed `w6c_live_ml_smoke` 報告雜湊；任一條件失效（未驗收、資料過期、Linux ABI 不成立、模型 SHA 不符或重新部署變更 `VERCEL_DEPLOYMENT_ID`）立即降級為 `ml_live_verified=false` 並於 `ml_live_verification_reason` 揭露原因。

---

## 4. Phase C：`airguard_api_reader` 安全交付與非破壞性回滾契約

[scripts/w6_realml_g4_neon_reader_setup.py](../scripts/w6_realml_g4_neon_reader_setup.py) 專責**首次在隔離 G4 Canary（`airguard-w3-ml-canary` / `prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll`）建立唯讀 Neon Pooled TLS Sensitive Env**，並強制遵守以下非破壞性安全契約：

1. **目標硬白名單與輪替前預檢（Fail-Closed）**：
   - 明文禁止寫入任何正式 Production 專案（`prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn`、`prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`）。
   - 在連線 Neon 或執行 `ALTER ROLE` 之前，先驗證本機 Vercel 登入 Token、目標 Canary 專案身分與 `/v10/projects/{id}/env` 權限；若無登入或權限不足，直接中止且**不更動資料庫密碼**。
2. **既有 `AIRGUARD_DATABASE_URL` 保護（預設 Fail-Closed）**：
   - 若 Preflight 偵測到隔離 Canary 已存在 `AIRGUARD_DATABASE_URL`，工具直接回傳 `existing_canary_database_url_requires_controlled_rotation` 並中止，絕不輪替資料庫密碼、不覆寫也不刪除既有 Secret。
   - 本階段不實作覆寫式線上輪替；若日後需要零中斷受控輪替，須另以明確模式實作並確保可精確還原原 Secret 與資料庫登入狀態。
3. **非覆寫建立與歸屬確認**：
   - `AIRGUARD_DATABASE_URL` 採用非覆寫 `POST`（不使用 `upsert=true`）且型別鎖定 `sensitive`，必須取得本次 `POST` 回應之確切 `created.id` 並於寫後 `GET /env` 驗證該確切 ID 為 `sensitive`，始判定交付成功。
4. **非破壞性歸屬清理與不確定狀態保護**：
   - 失敗時僅允許刪除「本次執行建立且已確認歸屬」的 `AIRGUARD_DATABASE_URL` Env ID，**絕不查詢清單盲刪所有同名 Secret，亦絕不刪除 Preflight 之前存在的 Secret**。
   - 若 `POST AIRGUARD_DATABASE_URL` 發生 API 逾時、網路錯誤、HTTP 5xx 或缺少 `created.id`（遠端建立狀態不明或歸屬未確認），工具採 Fail-Closed：不發出任何 `DELETE`，僅將 Neon `airguard_api_reader` 密碼復原為 `PASSWORD NULL`，並輸出 `partial_state_manual_action_required=true` 與脫敏人工復原指示（嚴禁包含密碼、DSN、主機或 Token）。
   - 人工復原步驟：登入 Vercel Dashboard 檢查 `airguard-w3-ml-canary` 是否留有本次產生的孤兒 `AIRGUARD_DATABASE_URL`，必要時僅手動移除該孤兒項，並確認 Neon `airguard_api_reader` 為 `PASSWORD NULL` 後再重新執行。

---

## 5. Production Cutover 與快速回滾至 Lite API 程序（Phase E）

### 進入 Production Cutover 必備條件（缺一不可）
1. G3 排程已累積滿 6 小時以上，六站達成 `ml_history_ready=true` 且 `verify-42-features` 回 `ready_with_missing_long_lags` 或 `ready_full_lags`。
2. 永久私有模型儲存（方案 A 或 B）已完成上傳，且於隔離 G4 Canary（`airguard-w3-ml-canary`）搭配 `airguard_api_reader` Pooled TLS 通過完整 7-Case Live ML Smoke（`w6c_live_ml_smoke.py --canary-token-env ...`）與 6 站中文 Agent 端到端實測。
3. 本整合 PR 完成 ChatGPT Code Review 並合併至 `main`。
4. Owner 明確授權將 `air-guard-ai-pm7m` 切換至 CPU-only ML + Postgres Reader 並設定 Sensitive Environment Variables（`AIRGUARD_DATABASE_URL`、`AIRGUARD_POSTGRES_AUTO_MIGRATE=false`、`AIRGUARD_MODEL_DELIVERY_SOURCE`、三組 Manifest SHA256、`AIRGUARD_MODEL_VERSION` 與唯讀儲存 Token）。

### 緊急回滾至 Lite API（`< 2 分鐘`，零資料遺失）
1. 於 Vercel Dashboard 將 `air-guard-ai-pm7m` 還原至前一個 Lite Deployment（Promote previous deployment），或將 `AIRGUARD_MODEL_DELIVERY_SOURCE` 設為 `disabled` 並移除 `AIRGUARD_DATABASE_URL`。
2. 既有關鍵功能（官方 AQI、歷史查詢、Rule-only Agent、Synthetic Demo）立即恢復 Lite 安全降級運作；Neon `airguard_collector` 逐時收集完全不受影響。
3. 全程維持 `w3_test_split=sealed_not_evaluated`、零付費升級與零秘密洩漏。

### 隔離 Canary 解阻兩指令（Owner 遮罩輸入，無需將任何密鑰貼至聊天）
```powershell
# 1. 設定隔離 Canary Neon 唯讀 Pooled TLS Reader（先唯讀稽核再首次交付）
py scripts/w6_realml_g4_neon_reader_setup.py --dry-run-audit-only
py scripts/w6_realml_g4_neon_reader_setup.py

# 2. 驗證並設定有效 MOENV_API_KEY（實測 AQX_P_07/432/13 後寫入隔離 Canary Sensitive Env）
# （官方金鑰申請／查詢入口：https://data.moenv.gov.tw/paradigm -> 會員專區 -> API Key）
py scripts/w6_realml_g4_moenv_canary_setup.py
```
