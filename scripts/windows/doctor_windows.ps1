# AQTS Windows Diagnostics (IMPLEMENTED_NOT_VERIFIED on Linux sandbox)
$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
& (Join-Path $RepoRoot ".venv\Scripts\python.exe") (Join-Path $RepoRoot "scripts\doctor.py") @args
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
