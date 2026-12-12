# Start PIPO (web UI in an app-style window). Extra arguments are passed through, e.g. -- --no-audio
Set-Location (Split-Path $PSScriptRoot -Parent)
& .\.venv\Scripts\python.exe -m pipo serve --app @args
