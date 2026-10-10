# 앱을 "실제 STT·교정" 모드로 실행한다 (기본 실행 app\scripts\desktop.ps1 은 Mock).
#   .\midterm_eval\scripts\run_app_real.ps1 [-Glossary correction\terms.example.txt] [-TimeoutMinutes 30]
# 필요: .venv-eval (midterm_eval\requirements.txt 설치), 올라마 실행 + gemma4-e4b-q4 모델, JDK 17 이상
param(
    [string]$Glossary = "",
    [int]$TimeoutMinutes = 30
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$python = Join-Path $repo '.venv-eval\Scripts\python.exe'
if (-not (Test-Path $python)) {
    throw "파이썬 가상환경이 없습니다: $python  (midterm_eval\LOCAL_RUN.md 0단계 참고)"
}
try {
    Invoke-RestMethod -Uri 'http://localhost:11434/api/version' -TimeoutSec 3 | Out-Null
} catch {
    Write-Warning "올라마가 실행 중이 아닙니다. 교정 단계가 실패하고 원문이 유지됩니다. (트레이에서 올라마 실행)"
}
$env:CAPSTONE_PIPELINE = 'real'
$env:CAPSTONE_PYTHON = $python
$env:CAPSTONE_REPO = $repo
$env:CAPSTONE_TIMEOUT_MS = [string]($TimeoutMinutes * 60 * 1000)
$env:PYTHONIOENCODING = 'utf-8'
if ($Glossary) { $env:CAPSTONE_GLOSSARY = (Resolve-Path $Glossary).Path } else { Remove-Item Env:CAPSTONE_GLOSSARY -ErrorAction SilentlyContinue }
Write-Host "실제 STT·교정 모드로 앱을 실행합니다. 첫 전사는 Whisper 모델(약 1.6GB) 다운로드 때문에 오래 걸립니다."
Write-Host "모듈 로그는 이 창에 [transcribe]/[correct]/[merge]로 표시됩니다."
try {
    & (Join-Path $repo 'app\scripts\desktop.ps1')
} finally {
    Remove-Item Env:CAPSTONE_PIPELINE, Env:CAPSTONE_PYTHON, Env:CAPSTONE_REPO, Env:CAPSTONE_TIMEOUT_MS -ErrorAction SilentlyContinue
}
