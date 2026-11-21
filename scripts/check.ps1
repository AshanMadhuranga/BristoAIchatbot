$ErrorActionPreference = "Stop"
Push-Location "$PSScriptRoot/../backend"
try {
    & ./.venv/Scripts/python.exe tests/run_postgres.py
    if ($LASTEXITCODE) { throw "Backend tests failed" }
    & ./.venv/Scripts/python.exe -m ruff check .
    if ($LASTEXITCODE) { throw "Backend lint failed" }
} finally { Pop-Location }
Push-Location "$PSScriptRoot/../frontend"
try {
    foreach ($task in @("test", "lint", "build")) {
        npm.cmd run $task
        if ($LASTEXITCODE) { throw "Frontend $task failed" }
    }
} finally { Pop-Location }
