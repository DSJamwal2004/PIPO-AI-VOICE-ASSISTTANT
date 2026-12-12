# PIPO installer: creates .venv with Python 3.11 and installs dependencies.
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\install.ps1   (from the project folder)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

$py = $null
foreach ($v in @("3.11", "3.12", "3.10")) {
    try { & py "-$v" -c "import sys" 2>$null; if ($LASTEXITCODE -eq 0) { $py = @("py", "-$v"); break } } catch {}
}
if (-not $py) { Write-Error "Python 3.10-3.12 not found. Install Python 3.11 from https://www.python.org/downloads/"; exit 1 }
Write-Host "Using Python $($py[1])"

if (-not (Test-Path ".venv")) { & $py[0] $py[1] -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install --upgrade pip setuptools
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path ".env")) { Copy-Item .env.example .env; Write-Host "Created .env: add GEMINI_API_KEY (optional)." }

Write-Host "`nDownloading the Whisper speech model (~145 MB, first run only)..."
& .\.venv\Scripts\python.exe -c "from faster_whisper import WhisperModel; WhisperModel('base', device='cpu', compute_type='int8')"
Write-Host "`nRunning diagnostics..."
& .\.venv\Scripts\python.exe -m pipo doctor
Write-Host "`nDone. Start PIPO with:  .\scripts\run.ps1"
