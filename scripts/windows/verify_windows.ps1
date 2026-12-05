# AQTS Windows Full Verification (IMPLEMENTED_NOT_VERIFIED on Linux sandbox)
$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $RepoRoot
$Py = Join-Path $RepoRoot ".venv\Scripts\python.exe"
& $Py (Join-Path $RepoRoot "scripts\doctor.py")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $Py (Join-Path $RepoRoot "scripts\security_audit.py")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& (Join-Path $RepoRoot ".venv\Scripts\pytest.exe") -v
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
