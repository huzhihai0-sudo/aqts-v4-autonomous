# AQTS Windows Non-Admin Installer (IMPLEMENTED_NOT_VERIFIED on Linux sandbox)
$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $RepoRoot
py -3.12 -m venv (Join-Path $RepoRoot ".venv")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$Wheelhouse = Join-Path $RepoRoot "wheelhouse"
$PipOptions = @()
if (Test-Path $Wheelhouse -PathType Container) { $PipOptions = @("--no-index", "--find-links", $Wheelhouse) }
& (Join-Path $RepoRoot ".venv\Scripts\python.exe") -m pip install @PipOptions -r (Join-Path $RepoRoot "requirements-v0.1.lock")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& (Join-Path $RepoRoot ".venv\Scripts\python.exe") -m pip check
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& (Join-Path $RepoRoot ".venv\Scripts\python.exe") (Join-Path $RepoRoot "scripts\doctor.py")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "AQTS Windows installation complete. Run scripts\windows\doctor_windows.ps1 next."
