# AQTS Windows Dependency Update (IMPLEMENTED_NOT_VERIFIED on Linux sandbox)
$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
& (Join-Path $RepoRoot ".venv\Scripts\python.exe") -m pip install -r (Join-Path $RepoRoot "requirements-v0.1.lock")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& (Join-Path $RepoRoot ".venv\Scripts\python.exe") -m pip check
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& (Join-Path $RepoRoot ".venv\Scripts\python.exe") (Join-Path $RepoRoot "scripts\doctor.py")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "AQTS Windows dependencies refreshed."
