# Start Talk to Ticket local development (backend + optional queue worker + frontend)
# Run in separate PowerShell windows:
Write-Host "1) Backend API (http://localhost:8000):" -ForegroundColor Cyan
Write-Host "   cd backend; .\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000"
Write-Host ""
Write-Host "2) Separate Durable Worker (required when WORKER_MODE=queue_worker):" -ForegroundColor Cyan
Write-Host "   cd backend; .\.venv\Scripts\python.exe -m app.workers.runner"
Write-Host "   (Single-job mode: .\.venv\Scripts\python.exe -m app.workers.runner --once)"
Write-Host ""
Write-Host "3) Frontend Dev Server (http://localhost:5173):" -ForegroundColor Cyan
Write-Host "   cd frontend; npm run dev"
Write-Host ""
Write-Host "Environment template: .env.example (copy to .env)" -ForegroundColor Green
Write-Host "Demo Login (synthetic data, mock Jira/LLM):" -ForegroundColor Yellow
Write-Host "   Admin: admin@demo.local | Lead: lead@demo.local | Password: DemoPassword123!"
