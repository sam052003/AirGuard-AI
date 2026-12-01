# Python／前端依賴版本與可重現性規範

## 1. 目前 W1–W3 Python 依賴與單一鎖檔策略

W1–W3 共用根目錄單一 pip constraints 鎖檔 [`requirements.lock.txt`](../requirements.lock.txt) 並在 [`pyproject.toml`](../pyproject.toml) 聲明相容版本範圍；本機安裝與 GitHub Actions CI（Python 3.11／3.12）統一執行：

```powershell
# Windows PowerShell（優先使用 py）
py -m pip install -c requirements.lock.txt -e .
```

```bash
# Linux / GitHub Actions CI
python -m pip install -c requirements.lock.txt -e .
```

### 執行期套件清單、授權與跨版本相容性（2026-12-01 核實）

| 套件 | 類型 | `pyproject.toml` 範圍 | `requirements.lock.txt` 鎖定版本 | 授權 | 用途與相容性 |
|---|---|---|---|---|---|
| `python-dotenv` | 直接依賴 | `>=1.0.0,<2.0.0` | `1.2.4` | BSD-3-Clause | 載入本機 `.env`（不覆蓋非空系統環境變數）；支援 Python 3.10–3.14 |
| `numpy` | 直接依賴 | `>=2.2.0,<3.0.0` | `2.2.6`（`<3.11`）／`2.4.4`（`>=3.11`） | BSD-3-Clause | W3 特徵矩陣與數值運算；預編譯 wheel 支援 Windows／Linux 與 Python 3.10–3.14（註：NumPy 2.5+ 僅支援 `>=3.12`，故鎖定 `2.4.4` 以同時相容 CI Python 3.11／3.12 與本機 3.14） |
| `scipy` | 直接依賴 | `>=1.15.0,<2.0.0` | `1.15.3`（`<3.11`）／`1.17.1`（`>=3.11`） | BSD-3-Clause | `scikit-learn` 與 `xgboost` 底層稀疏矩陣／線性代數依賴；同上鎖定 `1.17.1` 相容 3.11–3.14 |
| `scikit-learn` | 直接依賴 | `>=1.7.0,<2.0.0` | `1.7.2` | BSD-3-Clause | `Pipeline`、`SimpleImputer`、`StandardScaler`、`Ridge`、`RandomForestRegressor`；支援 Python 3.10–3.14（Windows／Linux 皆有預編譯 wheel） |
| `joblib` | 直接依賴 | `>=1.5.0,<2.0.0` | `1.5.3` | BSD-3-Clause | 模型封包序列化（限內部受信任產物並強制 SHA256 核對）與樹模型平行執行 |
| `xgboost` | 直接依賴 | `>=3.1.0,<4.0.0` | `3.2.0` | Apache-2.0 | `XGBRegressor`（`tree_method="hist"`）；支援 Python 3.10–3.14（註：XGBoost 3.3+ 僅支援 `>=3.12`，故鎖定 `3.2.0` 相容 CI Python 3.11／3.12 與本機 3.14） |
| `threadpoolctl` | 間接依賴（`scikit-learn`） | — | `3.8.0` | BSD-3-Clause | BLAS／OpenMP 執行緒控制 |
| `nvidia-nccl-cu12` | 間接依賴（Linux `xgboost`） | — | `2.32.7; platform_system == "Linux"` | NVIDIA Redistribution | `xgboost==3.2.0` 於 Linux 輪子聲明之執行期相依；Windows 不安裝 |

> **未引入重型非必要套件**：W3 刻意不引入 PyTorch、TensorFlow、LightGBM、SHAP（屬 P1）或 `pandas` 至核心執行期依賴，避免 CI 體積膨脹與多餘授權風險。

## 2. 專案治理規範

1. **Python**：遵循 `requires-python >=3.10`；CI 以 Python 3.11、3.12 執行 unit tests 與合成 CLI 冒煙測試。開發者應在 PR 說明本機 Python 版本（目前實測本機為 Windows Python `3.14.3`）。
2. **新增 Python 依賴**：先列用途、授權、安全與版本需求；在 `pyproject.toml` 明確聲明版本範圍，並同步更新單一 `requirements.lock.txt` 與 CI 安裝步驟；**不要同時混用多份來源不一致的 lockfile**。
3. **Next.js**：未來建立 `app/` 時依選定套件管理器保留唯一 lockfile（例如 `package-lock.json`），CI 使用 `npm ci`、`npm test`／`npm run build`，不要僅 `npm install` 後不提交鎖檔。
4. **模型可重現性**：紀錄 Python／ML 套件版本、訓練程式 Git SHA、資料 SHA256、Frozen Split Manifest SHA256、random seed、特徵規格版本、切分與模型封包雜湊。模型檔保存於 Git ignored `models/` 或 `experiments/outputs/`，載入前強制驗證 `bundle_manifest.json` 檔案雜湊且僅限受信任內部產物。
5. 不在 CI 安裝未使用的大型套件，不在 PR 寫「已鎖定」但沒有提交或測試實際鎖檔；依賴變更須經 ChatGPT GitHub PR Review 檢視並由專案負責人確認後合併（依 [AGENTS.md](../AGENTS.md) 單人負責人協作流程，不要求第二位真人 Approve）。
