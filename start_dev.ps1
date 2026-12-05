# Launch CollabBoard locally with Redis Pub/Sub (mini_redis), two FastAPI nodes, and Vite frontend
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "Starting mini_redis RESP2 broker on 127.0.0.1:6379..." -ForegroundColor Cyan
$redis = Start-Process -FilePath "$root\backend\.venv\Scripts\python.exe" `
  -ArgumentList "$root\backend\scripts\mini_redis.py 6379" `
  -WorkingDirectory "$root\backend" -PassThru

Start-Sleep -Milliseconds 600

Write-Host "Starting FastAPI node-1 on http://127.0.0.1:8000..." -ForegroundColor Cyan
$env:COLLABBOARD_INSTANCE_ID = "node-1"
$env:COLLABBOARD_PUBSUB_MODE = "redis"
$env:COLLABBOARD_REDIS_URL = "redis://127.0.0.1:6379/0"
$be1 = Start-Process -FilePath "$root\backend\.venv\Scripts\python.exe" `
  -ArgumentList "-m uvicorn app.main:app --host 127.0.0.1 --port 8000" `
  -WorkingDirectory "$root\backend" -PassThru

Write-Host "Starting FastAPI node-2 on http://127.0.0.1:8001..." -ForegroundColor Cyan
$env:COLLABBOARD_INSTANCE_ID = "node-2"
$be2 = Start-Process -FilePath "$root\backend\.venv\Scripts\python.exe" `
  -ArgumentList "-m uvicorn app.main:app --host 127.0.0.1 --port 8001" `
  -WorkingDirectory "$root\backend" -PassThru

Write-Host "Starting React Vite frontend on http://127.0.0.1:5173..." -ForegroundColor Cyan
$fe = Start-Process -FilePath "npm.cmd" `
  -ArgumentList "run dev -- --host 127.0.0.1 --port 5173" `
  -WorkingDirectory "$root\frontend" -PassThru

Write-Host ""
Write-Host "CollabBoard is running!" -ForegroundColor Green
Write-Host "  App UI:          http://localhost:5173"
Write-Host "  Node-2 Test Tab: http://localhost:5173/?room=architecture-sync&backend=ws://127.0.0.1:8001&name=Bob"
Write-Host "  Backend Node 1:  http://127.0.0.1:8000/health"
Write-Host "  Backend Node 2:  http://127.0.0.1:8001/health"
Write-Host ""
Write-Host "Press Ctrl+C or close window; PIDs: redis=$($redis.Id), be1=$($be1.Id), be2=$($be2.Id), fe=$($fe.Id)"
