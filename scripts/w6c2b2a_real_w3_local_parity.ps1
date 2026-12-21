<#
.SYNOPSIS
  AirGuard AI W6c2b2a｜本機真實 W3 18 模型 Linux x86_64 Python 3.12 Parity 一鍵包裝腳本（Windows）。
.DESCRIPTION
  1. 僅偵測已存在的 Docker／WSL2，絕不自動安裝系統元件或提權。
  2. 以負責人外部鎖定之 source/selected SHA256 與模型版本，在本機匯出精選 18 檔（存於 Git-ignored 目錄）。
  3. 透過唯讀掛載於 Linux Python 3.12（安裝 [ml-cpu]，零 NVIDIA CUDA）執行 verify-parity。
  4. 嚴禁將任何 .joblib、原始快照或未脫敏絕對路徑提交至 Git。
#>
param(
    [string]$SourceBundleDir = "models/w3_taichung6",
    [string]$ExpectedSourceManifestSha256 = "c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced",
    [string]$ExpectedSelectedManifestSha256 = "15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa",
    [string]$ExpectedModelVersion = "w3-v1-f25afb32-ffca6a0b",
    [string]$WorkDir = "models/w3_taichung6_selected18",
    [string]$BaselineJson = "experiments/outputs/w6c2b2a_win_baseline_local_only.json",
    [string]$SanitizedReportOut = "experiments/outputs/w6c2b2a_linux_py312_parity_sanitized.json"
)

$ErrorActionPreference = "Stop"

Write-Host "[1/3] Probing local Linux runtime (read-only, no install/elevation)..."
$probeJson = py scripts/w6c2b2a_real_w3_local_parity.py --probe-only `
    --expected-source-manifest-sha256 $ExpectedSourceManifestSha256 `
    --expected-selected-manifest-sha256 $ExpectedSelectedManifestSha256 `
    --expected-model-version $ExpectedModelVersion
if ($LASTEXITCODE -eq 2) {
    Write-Warning "BLOCKED: No local Docker/Podman/WSL2 Linux runtime available. Install Docker Desktop or WSL2 Ubuntu manually before re-running."
    Write-Output $probeJson
    exit 2
}

Write-Host "[2/3] Exporting selected 18 models and generating Windows baseline (local Git-ignored dir)..."
py scripts/w6c2_model_linux_parity.py `
    --mode export-and-baseline `
    --source-bundle-dir $SourceBundleDir `
    --output-selected-dir $WorkDir `
    --expected-source-manifest-sha256 $ExpectedSourceManifestSha256 `
    --expected-model-version $ExpectedModelVersion `
    --json-out $BaselineJson
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (Get-Command docker -ErrorAction SilentlyContinue) {
    Write-Host "[3/3] Running Linux x86_64 Python 3.12 [ml-cpu] verify-parity inside read-only Docker container..."
    $repoAbs = (Resolve-Path ".").Path
    docker run --rm -v "${repoAbs}:/work:ro" -w /work python:3.12-slim `
        bash scripts/w6c2b2a_real_w3_local_parity.sh `
        "$WorkDir" "$BaselineJson" "$ExpectedSelectedManifestSha256" "$ExpectedModelVersion"
    exit $LASTEXITCODE
}

Write-Host "[3/3] Docker not found; please run inside your installed WSL2 Ubuntu Linux shell:"
Write-Host "  bash scripts/w6c2b2a_real_w3_local_parity.sh $WorkDir $BaselineJson $ExpectedSelectedManifestSha256 $ExpectedModelVersion"
exit 2
