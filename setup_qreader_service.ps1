param(
    [string]$VenvPath = ".venv-qreader"
)

$pythonExe = Join-Path $VenvPath "Scripts\python.exe"

if (-not (Test-Path $pythonExe)) {
    py -m venv $VenvPath
}

& $pythonExe -m pip install --upgrade pip
& $pythonExe -m pip install -r requirements-qreader.txt

Write-Host "QReader venv is ready: $VenvPath"
Write-Host "Run service with:"
Write-Host "$VenvPath\\Scripts\\python.exe qreader_service.py --host 127.0.0.1 --port 8010"
