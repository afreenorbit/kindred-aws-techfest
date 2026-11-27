# Windows dev start: DynamoDB Local in Docker (the graphs), backend and web locally with hot reload.
$root = Split-Path -Parent $PSScriptRoot
docker compose -f "$root\docker-compose.yml" up -d dynamodb
$env:KINDRED_DYNAMODB_ENDPOINT = "http://localhost:8001"; $env:AWS_ACCESS_KEY_ID = "local"; $env:AWS_SECRET_ACCESS_KEY = "local"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root\backend'; .\.venv\Scripts\Activate.ps1; uvicorn swapnet.api.main:app --reload --port 8000"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root\web'; npm run dev"
Write-Host "Backend on http://localhost:8000, web on http://localhost:3001 (graphs saved in DynamoDB Local on port 8001)"
