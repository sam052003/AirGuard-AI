# AirGuard AI｜W6-RealML-G1 私有 W3 模型 Linux Python 3.12 驗證操作書與威脅模型

**對應 Issue**：`#46`（W6-RealML-G1-Prep，Parent `#45`，總 Release Gate `#40` 維持 OPEN／HOLD）  
**最後更新**：2026-12-25  
**目前狀態**：**G1 真實 18 模型 Linux Python 3.12 ABI Parity 已於 2026-12-22 獨立私有倉庫實測通過（Run `51063903844`），惟短期 Private Release 清理期限為 `2026-12-29`，且 G3／G4 正式上線仍維持未通過／HOLD**

> **G1 真實驗證紀錄與嚴格授權／清理聲明**：
> - **G1 已實測通過（2026-12-22）**：在 PR `#47` 正式合併至 `main`（審查鎖定公開 Commit `9a737257440cb63f5206b7e05829a820c17d5aca`）且專案負責人完成 Issue `#45` 授權後，已於獨立私有倉庫 `sam052003/airguard-w3-private-verify` 手動執行 `workflow_dispatch`（**Run ID `51063903844`**，UTC `2026-12-22 13:00:55–13:01:46`，51s，`completed/success`）：
>   - `real_w3_linux_py312_abi_parity=passed`（`18/18` 精選真實模型、`max_abs_diff_ug_m3=0.0`、`max_rel_diff=0.0`、`nvidia_cuda_mib=0.0`、冷載 `462.56 ms`、Peak RSS `217.43 MiB`、`is_synthetic_bundle=false`）。
>   - 僅保留脫敏摘要作為 Issue `#45` 證據；公開倉庫持續零 `.joblib`、零 Windows 基線與零私有憑證。
> - **短期資產清理期限（最遲 `2026-12-29`）**：Private Release `w3-g1-parity-20261222`（`w3_taichung6_selected18.tar.gz`、`windows_baseline_minimal.json`）與 Run `51063903844` 日誌須於 **`2026-12-29`** 前依序清理（**先撤銷 G2 Canary PAT 並停用／刪除一次性 Canary `airguard-w3-ml-canary`，再刪除 Release 與 Tag**），絕不可將短期 Release 當作長期 Production 模型來源。
> - **範本重用與 Fail-Closed 前置規則**：本文件與 [`docs/templates/real-w3-private-verify.workflow.yml.example`](templates/real-w3-private-verify.workflow.yml.example) 範本仍維持 Fail-Closed 佔位符 `REPLACE_WITH_OWNER_AUDITED_MERGED_MAIN_40HEX_SHA`（且明文封鎖合併前過時 SHA `80173d80210c60b864b9d592d62e10190afc624b`）；未來若因依賴升級或模型變更需重跑 G1，仍須人工審查並替換為最新已合併之 `main` 40 位 SHA 後始得執行。
> - **G3／G4 誠實未通過狀態（嚴禁以 G1／G2 通過冒充正式 Live ML 上線）**：
>   - `real_w3_linux_py312_abi_parity=passed`（Run `51063903844`，`2026-12-22`；短期 Release 待 `2026-12-29` 前清理）
>   - `g1_private_release_cleanup=pending_due_2026-12-29`
>   - `cloud_postgres=not_configured`
>   - `hourly_collector_schedule=disabled`
>   - `ml_live_verified=not_run`
>   - `external_llm_verified=not_run`
>   - `w3_test_split=sealed_not_evaluated`
> - **重要風險揭露**：**GitHub Actions Private Repo Runner 並非完全零風險的離線環境**。上傳至私有 Release Assets 與於 GitHub-hosted Ubuntu Runner 執行期間，檔案會經由第三方雲端供應商（GitHub／Microsoft）之網路、暫存磁碟與記憶體處理，且刪除後備份系統並非密碼學即時抹除；任何再次傳輸皆須專案負責人明確核准。

---

## 1. 隔離架構設計（公開程式倉庫 vs 獨立私有驗證倉庫）

本設計讓專案主倉庫 `sam052003/AirGuard-AI` 持續維持 `public`（方便開源協作、CI 與課程評閱），同時不需在本機 Windows 安裝 WSL2、Docker 或 Podman：

```mermaid
flowchart LR
  subgraph WIN["Owner 本機 Windows（離線，不裝 WSL2/Docker）"]
    M18["models/w3_taichung6_selected18/<br/>18 .joblib + bundle_manifest.json"]
    WB["windows_baseline_minimal.json<br/>(原生 Windows 基線，已最小化)"]
  end

  subgraph PUB["公開倉庫 sam052003/AirGuard-AI (public)"]
    SHA["已審查固定 40 位 commit SHA<br/>scripts/w6_realml_private_parity_gate.py<br/>scripts/w6c2b2a_real_w3_local_parity.py"]
  end

  subgraph PRIV["獨立私有驗證倉庫（僅 Owner 可存取，尚未建立）"]
    REL["Private GitHub Release Assets<br/>(短期存放，驗證後 <=7 天手動刪除)"]
    WF["手動 workflow_dispatch<br/>permissions: contents: read<br/>Ubuntu x86_64 Python 3.12 [ml-cpu]"]
    GATE["1. 核對 repo.private=true<br/>2. 認證 API 下載 + 安全解壓<br/>3. 載入 joblib 前全檔 SHA256 驗證"]
    PAR["4. verify-linux --require-linux-py312<br/>6站×1/3/6h=18組 / 42特徵 / <=1e-4 / 0 CUDA"]
    OUT["5. 僅允許值清單脫敏摘要<br/>(零原始預測向量 / 零路徑 / 零 Artifact 上傳)"]
    WIPE["6. if: always() 清除暫存目錄與 venv"]
  end

  M18 -->|"Owner 手動壓縮並上傳"| REL
  WB -->|"Owner 手動上傳"| REL
  SHA -->|"checkout pinned 40-hex SHA<br/>persist-credentials: false"| WF
  REL -->|"GITHUB_TOKEN (env-only)<br/>Accept: application/octet-stream"| GATE
  WF --> GATE --> PAR --> OUT --> WIPE
```

### 1.1 關鍵固定鎖定值（Owner 核准之真實 W3 封包契約）

| 核對項目 | 固定鎖定值 | 檢核位置 |
|---|---|---|
| 原始 54 檔來源 Manifest SHA256 | `c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced` | Pre-load Gate ＋ `verify-linux` |
| 精選 18 檔 Selected Manifest SHA256 | `15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa` | Pre-load Gate ＋ `verify-linux` |
| W2 Frozen Split Manifest SHA256 | `ffca6a0b446d7ea68298eef9f64c5fca0546f568ab92e47b5fdb368bb96c6b92` | Pre-load Gate ＋ `verify-linux` |
| 模型版本 (`model_version`) | `w3-v1-f25afb32-ffca6a0b` | Pre-load Gate ＋ `verify-linux` |
| 測站 × 時距覆蓋 | 臺中六站 `28, 29, 30, 31, 32, 88` × `1h / 3h / 6h` ＝ 精確 **18 組** | Pre-load Gate ＋ `verify-linux` |
| 特徵契約 | `w3.features.v1` 精確 42 維名稱與順序 | Pre-load Gate ＋ `verify-linux` |
| Test 密封旗標 | 全部 18 檔模型 `test_excluded == true` | Pre-load Gate |
| 跨平台誤差容差 | `abs_tol <= 1e-4 μg/m³` 且 `rel_tol <= 1e-4` | `run_verify_parity` |
| Linux Runtime 與 CPU-only | `Linux x86_64`、`Python 3.12`、`nvidia-* == 0.00 MiB` | Pre-load Gate ＋ `verify-linux` |
| 基準來源 (`provenance`) | 強制 `runtime.system == "Windows"`（拒絕 Linux 自產或合成基線） | Pre-load Gate ＋ `verify-linux` |

---

## 2. 公開威脅模型（Threat Model）

下表涵蓋私有 W3 模型跨平台驗證流程之十大風險面與對應防禦控制：

| # | 威脅面 | 潛在攻擊／外洩情境 | 本方案技術與程序控制 | 殘餘風險與 Owner 責任 |
|---|---|---|---|---|
| **1** | **Repository 可見性誤設** | 誤將資產上傳至公開 `sam052003/AirGuard-AI`，或誤將私有 Repo 設為 Public／開啟 Fork | `w6_realml_private_parity_gate.py` 強制拒絕 `sam052003/AirGuard-AI`，並在下載前先呼叫 GitHub API 確認 `repo.private === true`，否則 fail-closed 立即中止 | Owner 建立與維護 Private Repo 時必須核對 Visibility 為 Private 且無多餘 Collaborators |
| **2** | **Release Asset 存取、重導外洩與資源耗盡** | 使用公開 `browser_download_url`、跨主機重導時把 `Authorization: Bearer` 送給第三方主機、下載超大惡意回應導致 Runner 記憶體耗盡，或在日誌印出含簽章 Query 之重導網址 | 強制僅經由 `https://api.github.com/repos/{owner}/{repo}/releases/assets/{id}`（`Accept: application/octet-stream`）進行**有界串流下載**（預檢 Release 宣告 `size`、`Content-Length` 與串流上限：模型壓縮包 `<=50 MiB`、基線／API JSON `<=2 MiB`）；自訂 `_SafeGitHubAssetRedirectHandler` 僅放行官方 GitHub Asset 主機且於跨主機時剝離 `Authorization`；網路／認證失敗轉為脫敏 `blocked`/`failed`，絕不印出 URL 或 Token | 若帳號權限、SSO 或 API 限流導致失敗，誠實記錄 `blocked`，嚴禁改用公開 URL 繞過 |
| **3** | **雲端 Runner 環境非零風險** | 將 GitHub-hosted Runner 誤認為離線本機，忽略第三方雲端基礎設施對記憶體／暫存磁碟之接觸 | 本操作書明確揭露第三方雲端暫存風險；工作流全程設定 `umask 077` 並於 `if: always()` 清除 `/tmp` 與 `$RUNNER_TEMP` | **GitHub-hosted Runner 非零風險離線環境**；Owner 須明確接受 GitHub 雲端資料處理條款後方可授權 |
| **4** | **Secrets／Token 權限過大與外洩** | 使用高權限個人 PAT、將 Token 放進 CLI 參數（被 `ps` 或錯誤訊息記錄）或開啟 `set -x` 印出 | 工作流置於私有 Repo 本身，只需內建短效 `GITHUB_TOKEN` 搭配頂層 `permissions: contents: read`（零 write 權限、零長期 PAT）；Token 僅走 `env:`、禁止 `set -x` 與 CLI 參數傳遞 | 若未來改由跨 Repo PAT，須另設最小單倉唯讀 Fine-grained PAT 並於驗證後立即撤銷 |
| **5** | **`joblib`／`pickle` 任意程式碼執行（RCE）** | 惡意或遭竄改的 `.joblib`／tar 檔在 `joblib.load()` 時執行任意程式碼或路徑穿越寫檔 | **嚴格執行「先驗雜湊與結構，後載入」**：`safe_extract_selected_bundle_tarball()` 封鎖 symlink／`..`／超大檔／未白名單副檔名；`verify_extracted_bundle_before_load()` 於載入任何 `.joblib` 前核對雙重 Manifest SHA256、18 檔磁碟 SHA256、無多餘 `.joblib`、42 維特徵與 Windows 基線一致 | 僅信任 Owner 親自以已知雜湊簽核之自有模型，絕不載入第三方或未鎖定 SHA 的 pickle／joblib |
| **6** | **供應鏈與依賴版本飄移** | 未鎖定 Action 分支（`@main`）或 pip 安裝 GPU 版 `xgboost` 夾帶 `nvidia-nccl-cu12` | 所有 `uses:` 皆鎖定主版本（建議 Owner 於私有 Repo 進一步鎖定 40 位完整 Action commit SHA）；安裝強制 `-c requirements.lock.txt --no-cache-dir -e ".[ml-cpu]"` 並實測 `nvidia_cuda_mib == 0.00` | 執行前應檢視 `requirements.lock.txt` 與所選公開 Repo 40 位 commit SHA 是否為已審查版本 |
| **7** | **工作流觸發、任意 SHA 執行與 PR Injection** | 啟用 `pull_request`／`pull_request_target`／`push`，或允許透過 `workflow_dispatch` 輸入任意 40 位 SHA（語法合法卻未經審查的惡意 commit），使 `pip install -e` 與後續程式在持有 `GITHUB_TOKEN` 與模型檔下執行未審查程式碼 | `audit_private_workflow_template()` 強制僅允許 `workflow_dispatch`，**禁止任何 `workflow_dispatch` 輸入覆寫 Checkout Commit SHA 或 Manifest SHA**；`APPROVED_PUBLIC_REPO_COMMIT_SHA` 寫死於 Private Repo 不可變頂層 `env`（範本預設 Fail-Closed 佔位符，並封鎖過時 `80173d8...`）；Checkout 後、`pip install` 前強制核對 `git rev-parse HEAD` 與 `scripts/w6_realml_private_parity_gate.py` 存在，且 `persist-credentials: false` | **40 位 SHA 語法本身無法證明程式碼已經過安全審查**；每次更新 `APPROVED_PUBLIC_REPO_COMMIT_SHA` 必須由 Owner 於 Private Repo 進行人工安全審查並獨立提交 |
| **8** | **Logs、Artifacts、Caches、預測向量外洩與 Markdown 注入** | 執行日誌印出原始預測向量、本機路徑或異常堆疊；透過 `upload-artifact`／`actions/cache` 延長留存；或異常欄位夾帶惡意 Markdown 連結／換行表格注入至 Job Summary | 模板**零 `actions/upload-artifact`、零 `actions/cache`**；`verify-linux` 輸出經 `sanitize_parity_report()` 允許值清單過濾，再由 `verify-sanitized-output` 進行**頂層欄位白名單＋每欄型別與字元白名單＋Markdown 逸出**二次攔截，拒絕原始預測鍵、路徑、Token、換行與任何 Markdown/HTML 注入 | Owner 複製脫敏摘要至公開 Issue／PR 前，仍須人工目視確認不含任何敏感字串 |
| **9** | **雲端供應商留存與非即時刪除** | 刪除 Release Asset 後誤以為雲端磁碟與備份已瞬間完全抹除 | 規範於驗證完成後 **7 天內**手動刪除私有 Release Assets、Release、Tag 與 Workflow Run Logs，並於檢核表留存刪除紀錄 | GitHub 備份／CDN 快取可能存在非即時清除視窗，僅傳最小必要資產（18 檔＋最小基線）以縮小曝險面 |
| **10** | **Private Repo 計費與額度暴衝** | 誤以為私有 Repo 執行 GitHub Actions 永遠免費且無計費風險 | 工作流設有 `timeout-minutes: 15` 與 `concurrency` 防重入，但私有 Repo 仍計入帳號 Actions 分鐘數與儲存配額 | Owner 執行前**必須**親自至 GitHub Billing 檢查免費額度、Spending Limit 與 Hard Stop（見 §3.1） |

---

## 3. Owner 手動操作手冊（須先取得 Issue #45 A–E 核准，目前未執行）

> **前置門檻**：本手冊所有步驟皆為 **Owner 手動執行**。在負責人尚未明確核准 Issue `#45` 項目 A–E 前，**請勿執行下列步驟**。

### 3.1 步驟 0：核對 GitHub Billing 預算與 Hard Stop（避免非預期計費）

1. 登入 GitHub 個人帳號，前往 **Settings → Billing and licensing → Budgets and alerts（或 Spending limits）**。
2. 確認目前帳號方案之 **Private Repository GitHub Actions 免費分鐘數**與 **Packages / Release 儲存配額**（私有 Repo **不等於**免費無上限，實際定價與剩餘額度以 GitHub Billing 畫面為準）。
3. 確認 Actions／Storage **Spending limit / Budget Hard Stop** 已設為 `$0`（或負責人核准之明確上限），並開啟用量通知警示。
4. 單次 G1 驗證預計消耗約 `3–6 分鐘` Ubuntu Linux Runner 時間與約 `13 MiB` 短期 Release Asset 儲存空間。

### 3.2 步驟 1：先確認 PR #47 已合併並核准 Commit，再建立獨立 Private Repository

> **重要阻斷提醒**：在 **PR `#47` 正式合併至 `main`** 且負責人完成 **Issue `#45` 項目 A–E 獨立核准**之前，**不可建立 Private Repository 或執行工作流**；不可把尚未合併的 PR HEAD 或合併前過時 SHA（`80173d80210c60b864b9d592d62e10190afc624b`）當成核准版本。

1. 確認 PR `#47` 已合併至 `sam052003/AirGuard-AI` 的 `main` 分支，由 Owner 人工審查合併後 `main` commit 內容（確認包含 `scripts/w6_realml_private_parity_gate.py`、`scripts/w6c2b2a_real_w3_local_parity.py` 與 `requirements.lock.txt`）並抄錄該 40 位完整 `main` commit SHA。
2. 在負責人帳號下新建獨立私有倉庫（例如 `sam052003/airguard-w3-private-verify`，**嚴禁**修改公開倉庫 `sam052003/AirGuard-AI`）：
   - **Visibility**：`Private`（建立後於 Settings → General 再次確認為 Private，且 **關閉 Allow forking**）。
   - **Collaborators**：僅保留 Owner 本人（0 位外部成員）。
   - **Settings → Actions → General**：
     - Workflow permissions 設為 **Read repository contents and packages permissions**。
     - 取消勾選「Allow GitHub Actions to create and approve pull requests」。
     - 可選：啟用「Allow select actions」僅放行 `actions/checkout` 與 `actions/setup-python`。
3. 將公開倉庫已審查之 [`docs/templates/real-w3-private-verify.workflow.yml.example`](templates/real-w3-private-verify.workflow.yml.example) 複製為該 Private Repo 內的 `.github/workflows/real-w3-private-verify.yml`，**並在提交前手動將頂層不可變 `env.APPROVED_PUBLIC_REPO_COMMIT_SHA` 的佔位符 `REPLACE_WITH_OWNER_AUDITED_MERGED_MAIN_40HEX_SHA` 替換為步驟 1 核准之合併後 40 位 `main` commit SHA**（不可直接未改動執行；後續任何 Commit SHA 或 Manifest SHA 變更皆須於 Private Repo 經人工審查後重新提交，無法透過 `workflow_dispatch` 介面臨時覆寫）。
4. （建議上線前自檢）於本機以部署就緒模式執行靜態稽核，確認無佔位符且完全匹配核准 SHA：
   ```powershell
   py scripts/w6_realml_private_parity_gate.py `
     --mode audit-workflow `
     --workflow-path <private-repo-path>\.github\workflows\real-w3-private-verify.yml `
     --require-concrete-approved-sha `
     --approved-commit-sha <OWNER_AUDITED_MERGED_MAIN_40HEX_SHA>
   ```
5. （可選加強）若負責人希望把 `actions/checkout@v6` 與 `actions/setup-python@v6` 改為 full 40-char commit SHA pin，可先查核官方 release tag 對應之 commit SHA 後替換，`audit_private_workflow_template()` 完整支援 40 位 SHA。

### 3.3 步驟 2：於本機 Windows 準備最小化受控資產（僅 18 檔＋最小基線）

> **嚴格交付範圍**：只打包 `models/w3_taichung6_selected18/`（精選 18 檔 `.joblib` ＋ `bundle_manifest.json`）與最小化 `windows_baseline_minimal.json`。**嚴禁**包含 54 全模型、原始歷史快照（`data/raw/`）、`.env`、API Keys 或完整未脫敏實驗目錄。

於本機 Windows PowerShell（離線）依序執行：

```powershell
# 1) 由原始 W3 封包匯出精選 18 檔並產出 Windows 原生基線（核對雙重 Owner SHA256）
py scripts/w6c2b2a_real_w3_local_parity.py `
  --mode export-windows-baseline `
  --source-bundle-dir models/w3_taichung6 `
  --selected-bundle-dir models/w3_taichung6_selected18 `
  --baseline-json experiments/outputs/w6c2b2a_win_baseline_local_only.json `
  --expected-source-manifest-sha256 c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced `
  --expected-selected-manifest-sha256 15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa `
  --expected-model-version w3-v1-f25afb32-ffca6a0b

# 2) 最小化 Windows 基線（剔除 runtime.platform 與非必要中繼欄位；保留 18 組比對必要數值與 SHA256）
#    註：predictions 係針對公開固定因果輸入 fixture 計算，非個人或真實用戶資料，但仍屬私有模型行為，
#    僅存於 Private Release Asset，絕不提交至公開倉庫或印出於日誌。
py scripts/w6_realml_private_parity_gate.py `
  --mode minimize-baseline `
  --baseline-in experiments/outputs/w6c2b2a_win_baseline_local_only.json `
  --baseline-out experiments/outputs/windows_baseline_minimal.json

# 3) 僅將精選 18 檔 .joblib 與 bundle_manifest.json 打包成單一 tar.gz（不含額外檔案）
tar -czf experiments/outputs/w3_taichung6_selected18.tar.gz -C models/w3_taichung6_selected18 .
```

### 3.4 步驟 3：手動上傳至 Private GitHub Release Assets

1. 進入獨立 Private Repo 的 **Releases → Draft a new release**（再次確認網址為 Private Repo 且有鎖頭標示）。
2. 建立短期驗證 Tag（例如 `w3-g1-parity-20261222`），標題註明 `TEMPORARY - DELETE WITHIN 7 DAYS`。
3. 僅手動附加以下 **2 個檔案**（切勿勾選或發佈到公開倉庫）：
   - `w3_taichung6_selected18.tar.gz`（約 `12.73 MiB`）
   - `windows_baseline_minimal.json`（數 KB）
4. 點選 **Publish release**（僅在 Private Repo 內對 Owner 可見；不複製或散佈任何下載連結）。

### 3.5 步驟 4：手動觸發 `workflow_dispatch`（不可由輸入覆寫 Commit／Manifest SHA）

1. 進入獨立 Private Repo → **Actions → W6-RealML-G1 Private W3 Linux Py3.12 Parity → Run workflow**。
2. 確認輸入參數（刻意僅開放 `release_tag`，所有 Commit SHA 與 Manifest SHA256 皆由 Private Repo 內不可變頂層 `env` 鎖定，防止觸發端篡改）：
   - `release_tag`：填入步驟 3 建立之 Tag（如 `w3-g1-parity-20261222`）。
   - Private Repo 工作流內已鎖定之不可變常數：
     - `APPROVED_PUBLIC_REPO_COMMIT_SHA`：步驟 1 由 Owner 人工審查後填入之合併後 40 位 `main` commit SHA
     - `APPROVED_BUNDLE_ASSET_NAME`：`w3_taichung6_selected18.tar.gz`
     - `APPROVED_BASELINE_ASSET_NAME`：`windows_baseline_minimal.json`
     - `APPROVED_SOURCE_MANIFEST_SHA256`：`c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced`
     - `APPROVED_SELECTED_MANIFEST_SHA256`：`15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa`
     - `APPROVED_SPLIT_MANIFEST_SHA256`：`ffca6a0b446d7ea68298eef9f64c5fca0546f568ab92e47b5fdb368bb96c6b92`
     - `APPROVED_MODEL_VERSION`：`w3-v1-f25afb32-ffca6a0b`
3. 觸發執行並等待完成（`timeout-minutes: 15`）。工作流依序執行：
   - **Checkout 前守門**：確認 `APPROVED_PUBLIC_REPO_COMMIT_SHA` 非佔位符、為 40 位 SHA、且非合併前過時 SHA `80173d80...`
   - Checkout 鎖定 SHA（`persist-credentials: false`）
   - **`pip install` 前守門**：核對 `git rev-parse HEAD == APPROVED_PUBLIC_REPO_COMMIT_SHA` 且 `scripts/w6_realml_private_parity_gate.py`、`scripts/w6c2b2a_real_w3_local_parity.py`、`requirements.lock.txt` 全數存在
   - 安裝鎖定 CPU-only `[ml-cpu]`（零 NVIDIA CUDA）
   - `fetch-and-verify-assets`：驗證 `repo.private=true`、有界認證 API 下載、安全解壓、**載入 joblib 前**核對雙重 Manifest SHA256 ＋ 18 檔 SHA256 ＋ 42 維特徵 ＋ `test_excluded=true` ＋ Windows 基線 ＋ 0.00 MiB CUDA
   - `w6c2b2a_real_w3_local_parity.py --mode verify-linux --require-linux-py312`
   - `verify-sanitized-output`：嚴格欄位白名單＋字元白名單＋Markdown 逸出檢核，確認零原始預測向量／路徑／Token 後寫入私有 Run 的 Job Summary
   - `if: always()` 清除 `$RUNNER_TEMP/airguard-private-w3` 與 `/tmp/airguard-ml-cpu-venv`

### 3.6 步驟 5：審核與保存脫敏報告（以及失敗停止原則）

1. 於私有 Repo 的該次 Workflow Run 頁面檢視 **Job Summary**（Markdown 摘要表）與 `Verify allowlisted sanitized output` 步驟之脫敏 JSON。
2. 人工覆核下列必要證據：
   - `status == "passed"`、`real_w3_linux_py312_abi_parity == "passed"`、`cross_platform_windows_to_linux_verified == true`
   - `is_synthetic_bundle == false`、`verified_pairs_count == 18`、`verified_station_ids == ["28","29","30","31","32","88"]`
   - `max_abs_diff_ug_m3 <= 1e-4` 且 `max_rel_diff <= 1e-4`
   - `linux_runtime_versions.nvidia_cuda_mib == 0.0`
   - `raw_predictions_omitted_for_sanitization == true` 且全文不含原始預測值、絕對路徑或憑證
3. **保存與回報**：僅複製上述**已脫敏摘要**留存作為 Issue `#45` 驗收證據；**絕不**複製原始基線 JSON 或任何模型檔案至公開倉庫或 PR。
4. **失敗／不相容停止原則（Fail-closed）**：
   - 若因帳號權限、Release Asset API 或計費限制無法執行：記錄為 `blocked`，**禁止**調成 Public Repo 或公開 URL。
   - 若 Python 3.14 → Linux 3.12 反序列化失敗、或任一測站／時距誤差超限：立即 **STOP** 並標記 `failed`；**嚴禁**擅自重訓模型、放寬容差、解封 W3 Test 或推進至 Canary（須另立人工核准變更）。

### 3.7 步驟 6：驗收後 7 天內可稽核刪除與殘餘風險紀錄

驗證完成（無論通過或失敗）後，**最遲於 7 天內**（建議當日）由 Owner 手動執行清除並於 Issue `#45` 記錄刪除日期（不含敏感資料）：

1. 進入 Private Repo → **Releases**，刪除 `w3_taichung6_selected18.tar.gz` 與 `windows_baseline_minimal.json` 兩個 Assets，再刪除該 Release 與對應 Git Tag。
2. 進入 Private Repo → **Actions**，手動刪除該次 Workflow Run 的執行日誌（Delete all logs / Delete workflow run）。
3. 確認本機臨時打包檔 `experiments/outputs/w3_taichung6_selected18.tar.gz` 與 `experiments/outputs/windows_baseline_minimal.json` 維持 Git-ignored（`git status` 零未追蹤敏感檔），不再需要時亦可刪除本機暫存壓縮包。
4. **殘餘風險認知**：刪除 GitHub Release Assets 與 Workflow Logs 後，GitHub 內部備份與底層物件儲存快取並非密碼學即時抹除；因此本流程堅持最小交付範圍（僅 18 個精選模型與公開固定輸入之最小基線，不含任何原始觀測資料、個資或 API Key）。

---

## 4. 公開倉庫離線安全契約測試（零私有資料）

公開倉庫 `sam052003/AirGuard-AI` 僅使用公開合成 Fixture 與 Stub 測試整個守門邏輯（[`tests/test_w6_realml_private_parity_prep.py`](../tests/test_w6_realml_private_parity_prep.py)），涵蓋：
- Workflow 範本存在於 `docs/templates/` 且**絕不**存在於 `.github/workflows/`。
- 拒絕非 `workflow_dispatch`（`push`／`pull_request`／`pull_request_target`／`schedule`／`workflow_run`）。
- 拒絕 `permissions: contents: write`／`write-all`／缺失權限。
- 拒絕公開 Release URL、拒絕未鎖定分支之 checkout ref、拒絕 `actions/upload-artifact`／`actions/cache`／`set -x`。
- 拒絕公開倉庫 `sam052003/AirGuard-AI` 與 API 回報 `private: false` 之倉庫。
- 拒絕路徑穿越／符號連結 tar、缺基線、錯 Source/Selected SHA、單檔 `.joblib` 竄改（在載入前攔截）、非 Windows provenance、少於 18 組測站／時距、`test_excluded=false`、CUDA 非 0 MiB，以及模型載入例外脫敏與原始預測向量洩漏攔截。

> 再次強調：上述公開合成與契約測試全部通過，僅證明「範本與守門程式本身安全可靠」，**絕不**代表真實 18 檔 W3 模型已通過 Linux Python 3.12 ABI Parity。
