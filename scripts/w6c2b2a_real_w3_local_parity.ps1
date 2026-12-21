<#
.SYNOPSIS
  AirGuard AI W6c2b2a｜本機真實 W3 18 模型 Windows → Linux x86_64 Python 3.12 Parity 統一包裝腳本。
.DESCRIPTION
  1. 唯讀偵測可用 Linux 後端（解析 probe JSON 之 available_backends，不盲信 PATH 上存在 docker.exe）。
  2. 於 Windows 原始環境呼叫 `scripts/w6c2b2a_real_w3_local_parity.py --mode export-windows-baseline`
     核對雙重外部 SHA256 並將完整基線僅留存於本機 Git-ignored 目錄。
  3. 若 Docker daemon 確認可用，透過唯讀掛載執行 `scripts/w6c2b2a_real_w3_local_parity.sh`
     （內部呼叫同一 `verify-linux` 與 `sanitize_parity_report()`），僅將已脫敏摘要寫入 $SanitizedReportOut。
  4. 若僅有 WSL2 可用，明示為「手動兩步驟流程」並印出 WSL 驗證指令（exit 2），絕不偽報自動完成。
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
$probeRaw = py scripts/w6c2b2a_real_w3_local_parity.py --mode probe-only `
    --expected-source-manifest-sha256 $ExpectedSourceManifestSha256 `
    --expected-selected-manifest-sha256 $ExpectedSelectedManifestSha256 `
    --expected-model-version $ExpectedModelVersion
$probeRc = $LASTEXITCODE
if ($probeRc -ne 0) {
    Write-Warning "BLOCKED: No ready local Docker/Podman/WSL2 Linux runtime available (exit=$probeRc)."
    Write-Output $probeRaw
    exit 2
}

$probeObj = $probeRaw | ConvertFrom-Json
$backends = @($probeObj.linux_runtime_probe.available_backends)

Write-Host "[2/3] Exporting selected 18 models and Windows baseline (dual SHA pin, local Git-ignored dir)..."
py scripts/w6c2b2a_real_w3_local_parity.py --mode export-windows-baseline `
    --source-bundle-dir $SourceBundleDir `
    --selected-bundle-dir $WorkDir `
    --baseline-json $BaselineJson `
    --expected-source-manifest-sha256 $ExpectedSourceManifestSha256 `
    --expected-selected-manifest-sha256 $ExpectedSelectedManifestSha256 `
    --expected-model-version $ExpectedModelVersion
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if ($backends -contains "docker") {
    Write-Host "[3/3] Running Linux x86_64 Python 3.12 [ml-cpu] verify-linux via unified sanitizer inside read-only Docker container..."
    $repoAbs = (Resolve-Path ".").Path
    $sanitizedJson = docker run --rm -v "${repoAbs}:/work:ro" -w /work python:3.12-slim `
        bash scripts/w6c2b2a_real_w3_local_parity.sh `
        "$WorkDir" "$BaselineJson" "$ExpectedSourceManifestSha256" "$ExpectedSelectedManifestSha256" "$ExpectedModelVersion"
    $dockerRc = $LASTEXITCODE
    $outDir = Split-Path -Parent $SanitizedReportOut
    if ($outDir -and -not (Test-Path $outDir)) { New-Item -ItemType Directory -Path $outDir | Out-Null }
    $sanitizedJson | Out-File -FilePath $SanitizedReportOut -Encoding utf8
    Write-Output $sanitizedJson
    exit $dockerRc
}

if ($backends -contains "wsl2") {
    Write-Warning "[3/3] Docker daemon unavailable; WSL2 detected. Run step 2 manually inside your WSL2 Ubuntu shell (manual two-step flow):"
    Write-Host "  bash scripts/w6c2b2a_real_w3_local_parity.sh $WorkDir $BaselineJson $ExpectedSourceManifestSha256 $ExpectedSelectedManifestSha256 $ExpectedModelVersion > $SanitizedReportOut"
    exit 2
}

Write-Warning "BLOCKED: No supported container/WSL2 backend available in probe available_backends."
exit 2
