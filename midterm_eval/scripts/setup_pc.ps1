<#
  원클릭 설치 — 저장소 맨 위의 setup.bat을 더블클릭하면 이 파일이 실행된다.

  처음부터 끝까지 순서대로 확인하고, 없는 것만 설치한다. 이미 끝난 단계는 건너뛰므로 여러 번 실행해도 안전하다.
    1. winget·디스크 공간       5. 파이썬 가상환경(.venv-eval) + 패키지 (GPU에 맞는 torch 자동 선택)
    2. NVIDIA GPU·드라이버      6. 교정 모델(올라마, 약 4.6GB) · 음성인식 모델(Whisper, 약 1.6GB)
    3. Python 3.13 · ffmpeg · 7-Zip · JDK · Node.js   7. 스모크 테스트 (합성 음성으로 STT→교정 한 번)
    4. 올라마 설치·실행          8. 결과 체크리스트

  기록: 저장소 맨 위 setup.log (전사 원문·데이터는 남기지 않음)
  옵션: -SkipSmoke (스모크 테스트 생략), -Cpu (GPU가 있어도 CPU용 torch)
#>
param([switch]$SkipSmoke, [switch]$Cpu)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONUTF8 = '1'

$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Venv = Join-Path $Repo '.venv-eval'
$Py = Join-Path $Venv 'Scripts\python.exe'
$TorchVersion = '2.11.0'
$OllamaModel = 'gemma4-e4b-q4'
$OllamaSource = 'hf.co/ggml-org/gemma-4-E4B-it-GGUF:Q4_0'
try { Start-Transcript -Path (Join-Path $Repo 'setup.log') -Append | Out-Null } catch {}

$Results = [ordered]@{}
function Step($title) { Write-Host ''; Write-Host "== $title ==" -ForegroundColor Cyan }
function Ok($key, $msg)   { $Results[$key] = @('OK', $msg); Write-Host "  [OK] $msg" -ForegroundColor Green }
function Warn($key, $msg) { $Results[$key] = @('주의', $msg); Write-Host "  [주의] $msg" -ForegroundColor Yellow }
function Bad($key, $msg)  { $Results[$key] = @('실패', $msg); Write-Host "  [실패] $msg" -ForegroundColor Red }
function Has($name) { [bool](Get-Command $name -ErrorAction SilentlyContinue) }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}
function Winget-Install($id, $label) {
    if (-not (Has 'winget')) { return }
    Write-Host "  $label 설치 중... (winget: $id, 관리자 확인 창이 뜨면 '예')"
    & winget install -e --id $id --silent --accept-package-agreements --accept-source-agreements --disable-interactivity | Out-Host
    Refresh-Path
}

Write-Host '캡스톤 STT·교정 — PC 준비 (원클릭 설치)' -ForegroundColor White
Write-Host "저장소: $Repo"
Write-Host '설치 프로그램과 모델을 내려받아 30분~1시간 걸릴 수 있습니다. 창을 닫지 마세요.'

# ---------------------------------------------------------------- 1. winget·디스크
Step '1/8 기본 확인 (winget·디스크 공간)'
if (Has 'winget') { Ok 'winget' 'winget 사용 가능' }
else {
    Bad 'winget' "winget이 없습니다. Microsoft Store에서 '앱 설치 관리자'를 설치·업데이트한 뒤 다시 실행하세요."
    Start-Process 'ms-windows-store://pdp/?productid=9NBLGGH4NNS1' -ErrorAction SilentlyContinue
}
$drives = @((Split-Path -Qualifier $Repo), $env:SystemDrive) | Select-Object -Unique
foreach ($d in $drives) {
    $free = [math]::Round((Get-PSDrive ($d.TrimEnd(':'))).Free / 1GB, 1)
    if ($free -lt 25) { Warn "disk$d" "$d 남은 공간 ${free}GB — 모델·패키지에 약 15~20GB, 데이터까지 약 35GB 필요" }
    else { Ok "disk$d" "$d 남은 공간 ${free}GB" }
}

# ---------------------------------------------------------------- 2. GPU
Step '2/8 GPU·드라이버'
$TorchIndex = 'cpu'
$Gpu = $null
if (-not $Cpu -and (Has 'nvidia-smi')) {
    $row = (& nvidia-smi --query-gpu=name,driver_version,memory.total,compute_cap --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
    if ($LASTEXITCODE -ne 0) { $row = $null }  # 오래된 드라이버는 compute_cap을 모른다
    if (-not $row) { $row = (& nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1) }
    if ($row) {
        $f = $row.Split(',') | ForEach-Object { $_.Trim() }
        $Gpu = [pscustomobject]@{ Name = $f[0]; Driver = $f[1]; VramGB = [math]::Round([double]$f[2] / 1024, 1); Cap = $(if ($f.Count -gt 3) { $f[3] } else { '' }) }
        # RTX 20 이상(compute 7.5+)은 cu128, GTX 10·900·Volta는 cu126 (cu128 빌드는 7.5 미만 미지원)
        $cap = 0.0
        if ([double]::TryParse($Gpu.Cap, [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$cap)) {
            $TorchIndex = $(if ($cap -ge 7.5) { 'cu128' } else { 'cu126' })
        } else {
            $TorchIndex = $(if ($Gpu.Name -match 'RTX|A\d{3,4}|L\d') { 'cu128' } else { 'cu126' })
        }
        $driverMajor = [int]($Gpu.Driver.Split('.')[0])
        $need = $(if ($TorchIndex -eq 'cu128') { 570 } else { 560 })
        $label = "$($Gpu.Name) · VRAM $($Gpu.VramGB)GB · 드라이버 $($Gpu.Driver) → torch $TorchIndex"
        if ($driverMajor -lt $need) {
            Warn 'gpu' "$label — 드라이버가 오래됐습니다($need 이상 권장). NVIDIA 앱 또는 nvidia.com/drivers 에서 업데이트 후 다시 실행하세요"
        } else { Ok 'gpu' $label }
    }
}
if (-not $Gpu) {
    if ($Cpu) { Ok 'gpu' 'CPU 모드로 설치 (-Cpu)' }
    else { Warn 'gpu' 'NVIDIA GPU를 찾지 못해 CPU용으로 설치합니다 (녹음 길이의 약 5배 시간 소요). GPU가 있다면 드라이버를 먼저 설치하세요' }
}

# ---------------------------------------------------------------- 3. 프로그램
Step '3/8 프로그램 (Python 3.13 · ffmpeg · 7-Zip · JDK · Node.js)'
function Find-Python313 {
    if (Has 'py') {
        $exe = (& py -3.13 -c 'import sys; print(sys.executable)' 2>$null)
        if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
    }
    foreach ($c in @("$env:LOCALAPPDATA\Programs\Python\Python313\python.exe", "$env:ProgramFiles\Python313\python.exe")) {
        if (Test-Path $c) { return $c }
    }
    return $null
}
$Python313 = Find-Python313
if (-not $Python313) { Winget-Install 'Python.Python.3.13' 'Python 3.13'; $Python313 = Find-Python313 }
if ($Python313) { Ok 'python' "Python 3.13 ($Python313)" } else { Bad 'python' 'Python 3.13 설치 실패 — python.org에서 3.13을 직접 설치 후 다시 실행' }

if (-not (Has 'ffmpeg')) { Winget-Install 'Gyan.FFmpeg' 'ffmpeg' }
if (Has 'ffmpeg') { Ok 'ffmpeg' 'ffmpeg (데이터 클립 만들기용)' } else { Warn 'ffmpeg' 'ffmpeg 없음 — 창을 새로 열어 다시 실행하거나 winget install Gyan.FFmpeg' }

$SevenZip = "$env:ProgramFiles\7-Zip\7z.exe"
if (-not (Test-Path $SevenZip)) { Winget-Install '7zip.7zip' '7-Zip' }
if (Test-Path $SevenZip) { Ok '7zip' '7-Zip (데이터 압축 풀기용)' } else { Warn '7zip' '7-Zip 없음 — 데이터 압축 해제 때 필요' }

function Java-Major {
    if (-not (Has 'java')) { return 0 }
    $text = (cmd /c 'java -version 2>&1') -join ' '
    if ($text -match 'version "(\d+)') { return [int]$Matches[1] }
    return 0
}
if ((Java-Major) -lt 17) { Winget-Install 'Microsoft.OpenJDK.21' 'JDK 21 (앱 실행용)' }
$jm = Java-Major
if ($jm -ge 17) { Ok 'java' "JDK $jm (앱 실행용)" } else { Warn 'java' 'JDK 없음 — 앱 실행에 필요 (winget install Microsoft.OpenJDK.21)' }

if (-not (Has 'npm')) { Winget-Install 'OpenJS.NodeJS.LTS' 'Node.js (PPT 생성용)' }
if (Has 'npm') { Ok 'node' 'Node.js (PPT 생성용)' } else { Warn 'node' 'Node.js 없음 — PPT 생성(make_deck.js)에만 필요' }

# ---------------------------------------------------------------- 4. 올라마
Step '4/8 올라마 (교정 모델 실행기)'
$OllamaExe = $null
function Find-Ollama {
    $c = Get-Command ollama -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    $p = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe"
    if (Test-Path $p) { return $p }
    return $null
}
function Ollama-Up {
    try { Invoke-RestMethod -Uri 'http://localhost:11434/api/version' -TimeoutSec 3 | Out-Null; return $true } catch { return $false }
}
$OllamaExe = Find-Ollama
if (-not $OllamaExe) { Winget-Install 'Ollama.Ollama' '올라마'; $OllamaExe = Find-Ollama }
if ($OllamaExe) {
    if (-not (Ollama-Up)) {
        $app = Join-Path (Split-Path $OllamaExe) 'ollama app.exe'
        if (Test-Path $app) { Start-Process $app } else { Start-Process $OllamaExe -ArgumentList 'serve' -WindowStyle Hidden }
        for ($i = 0; $i -lt 30 -and -not (Ollama-Up); $i++) { Start-Sleep -Seconds 2 }
    }
    if (Ollama-Up) { Ok 'ollama' '올라마 실행 중' } else { Bad 'ollama' '올라마가 켜지지 않습니다 — 시작 메뉴에서 Ollama를 실행한 뒤 다시 실행' }
} else { Bad 'ollama' '올라마 설치 실패 — ollama.com 에서 직접 설치 후 다시 실행' }

# ---------------------------------------------------------------- 5. 파이썬 환경
Step '5/8 파이썬 가상환경과 패키지'
$venvOk = $false
if (Test-Path $Py) {
    $ver = (& $Py -c 'import sys; print(sys.version_info[0], sys.version_info[1], sep=chr(46))' 2>$null)
    $venvOk = ($LASTEXITCODE -eq 0 -and "$ver".Trim() -eq '3.13')
    if (-not $venvOk) { Write-Host "  기존 .venv-eval(Python $ver)이 3.13이 아니라 다시 만듭니다."; Remove-Item -Recurse -Force $Venv }
}
if (-not $venvOk -and $Python313) {
    Write-Host '  .venv-eval 만드는 중...'
    & $Python313 -m venv $Venv
    $venvOk = Test-Path $Py
}
if ($venvOk) {
    & $Py -m pip install --upgrade pip --quiet --disable-pip-version-check
    # torch를 먼저 GPU에 맞는 빌드로 (requirements의 torch==2.11.0은 +cu128 등으로도 충족됨)
    $installed = "$(& $Py -c 'import torch; print(torch.__version__)' 2>$null)".Trim()
    if ($TorchIndex -ne 'cpu' -and $installed -ne "$TorchVersion+$TorchIndex") {
        Write-Host "  torch $TorchVersion+$TorchIndex 설치 중 (약 2.5GB)..."
        & $Py -m pip install "torch==$TorchVersion+$TorchIndex" --index-url "https://download.pytorch.org/whl/$TorchIndex" --disable-pip-version-check
    }
    Write-Host '  나머지 패키지 설치 중...'
    Push-Location (Join-Path $Repo 'midterm_eval')
    & $Py -m pip install -r requirements.txt --disable-pip-version-check
    $pipCode = $LASTEXITCODE
    Pop-Location
    $probe = "$(& $Py -c 'import torch, transformers, openai; print(torch.__version__, torch.cuda.is_available())' 2>$null)".Trim()
    if ($pipCode -ne 0 -or -not $probe) { Bad 'venv' "패키지 설치 실패 — setup.log의 pip 오류 확인 (torch: $probe)" }
    elseif ($TorchIndex -ne 'cpu' -and $probe -notmatch 'True$') { Bad 'venv' "torch $probe — GPU를 못 씁니다. NVIDIA 드라이버를 최신으로 업데이트 후 다시 실행" }
    else { Ok 'venv' "패키지 설치 완료 (torch $probe)" }
} else { Bad 'venv' '가상환경을 만들 수 없습니다 (Python 3.13 필요)' }

# ---------------------------------------------------------------- 6. 모델
Step '6/8 모델 (교정: 올라마 gemma, 음성인식: Whisper)'
if ($OllamaExe -and (Ollama-Up)) {
    $list = (& $OllamaExe list 2>$null) -join "`n"
    if ($list -notmatch [regex]::Escape($OllamaModel)) {
        Write-Host "  교정 모델 내려받는 중 (약 4.6GB)..."
        & $OllamaExe pull $OllamaSource
        & $OllamaExe cp $OllamaSource $OllamaModel
        $list = (& $OllamaExe list 2>$null) -join "`n"
    }
    if ($list -match [regex]::Escape($OllamaModel)) { Ok 'llm' "교정 모델 $OllamaModel" } else { Bad 'llm' "교정 모델 내려받기 실패 — ollama pull $OllamaSource" }
} else { Bad 'llm' '올라마가 없어 교정 모델을 받지 못했습니다' }

if ($venvOk) {
    Write-Host '  음성인식 모델 확인·내려받는 중 (처음 한 번 약 1.6GB)...'
    $code = @'
import sys
sys.path.insert(0, r"midterm_eval\adapters")
from contextlib import redirect_stdout
with redirect_stdout(sys.stderr):
    from stt_runner import Stt
    stt = Stt()
print(f"{stt.device} {stt.dtype_name} {stt.load_seconds:.0f}")
'@
    # 따옴표가 든 코드를 -c로 넘기면 PowerShell 5.1이 인자를 깨뜨려서 임시 파일로 실행
    $probeFile = Join-Path $env:TEMP 'capstone_stt_probe.py'
    Set-Content -Path $probeFile -Value $code -Encoding UTF8
    Push-Location $Repo
    $sttInfo = "$(& $Py $probeFile 2>$null | Select-Object -Last 1)".Trim()
    Pop-Location
    Remove-Item $probeFile -ErrorAction SilentlyContinue
    if ($sttInfo) {
        $parts = $sttInfo.Split(' ')
        $msg = "음성인식 모델 준비 완료 (장치 $($parts[0]), 정밀도 $($parts[1]))"
        if ($TorchIndex -ne 'cpu' -and $parts[0] -ne 'cuda') { Warn 'stt' "$msg — GPU를 쓰지 않고 있습니다" } else { Ok 'stt' $msg }
    } else { Bad 'stt' '음성인식 모델을 불러오지 못했습니다 — 인터넷 연결 확인 후 다시 실행 (setup.log 참고)' }
}

# 앱의 '교정 지시문' 편집 칸에 처음 보일 내용 = 팀 기본 지시문. 이미 편집한 사본은 덮어쓰지 않는다.
$appData = Join-Path $env:LOCALAPPDATA 'Capstone'
$userPrompt = Join-Path $appData 'correction_prompt.txt'
$defaultPrompt = Join-Path $Repo 'correction\prompts\default.txt'
if (Test-Path $userPrompt) { Ok 'prompt' "교정 지시문 — 사용자가 편집한 사본 유지 ($userPrompt)" }
elseif (Test-Path $defaultPrompt) {
    New-Item -ItemType Directory -Force $appData | Out-Null
    Copy-Item $defaultPrompt $userPrompt
    Ok 'prompt' '교정 지시문 — 기본 지시문을 앱 편집 칸에 넣어 둠 (앱의 [교정 지시문] 버튼으로 수정)'
} else { Bad 'prompt' "기본 지시문 파일이 없습니다: $defaultPrompt" }

if (Has 'npm') {
    Push-Location (Join-Path $Repo 'midterm_eval')
    & npm install --no-audit --no-fund --loglevel=error | Out-Null
    Pop-Location
}

# ---------------------------------------------------------------- 7. 스모크 테스트
Step '7/8 스모크 테스트 (합성 음성으로 STT → 교정 → 병합 한 번)'
if ($SkipSmoke) { Warn 'smoke' '건너뜀 (-SkipSmoke)' }
elseif (-not ($venvOk -and $Results['stt'] -and $Results['stt'][0] -ne '실패')) { Warn 'smoke' '앞 단계 실패로 건너뜀' }
else {
    $smokeDir = Join-Path $Repo 'midterm_eval\results\smoke\setup'
    New-Item -ItemType Directory -Force $smokeDir | Out-Null
    $wav = Join-Path $smokeDir 'setup_tts.wav'
    try {
        # AI Hub 데이터가 아닌, Windows 한국어 음성으로 만든 시험 문장
        Add-Type -AssemblyName System.Speech
        $tts = New-Object System.Speech.Synthesis.SpeechSynthesizer
        $ko = $tts.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -eq 'ko-KR' } | Select-Object -First 1
        if (-not $ko) { throw '한국어 음성(ko-KR)이 없습니다' }
        $tts.SelectVoice($ko.VoiceInfo.Name)
        $fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
        $tts.SetOutputToWaveFile($wav, $fmt)
        $tts.Speak('안녕하세요. 설치가 잘 되었는지 확인하는 시험 녹음입니다. 음성 인식 결과에서 신뢰도가 낮은 구간만 언어 모델로 교정합니다.')
        $tts.Dispose()
    } catch { $wav = $null; Warn 'smoke' "시험 음성을 만들 수 없어 건너뜀 ($($_.Exception.Message))" }
    if ($wav) {
        Write-Host '  실행 중 (GPU 1분 안팎, CPU 몇 분)...'
        $t = Get-Date
        Push-Location $Repo
        & $Py midterm_eval\scripts\pipeline.py $wav --out $smokeDir --stt-python $Py --correction-python $Py --transcript-id tr-setup *> (Join-Path $smokeDir 'pipeline.log')
        Pop-Location
        $sec = [int]((Get-Date) - $t).TotalSeconds
        $summaryPath = Join-Path $smokeDir 'summary.json'
        if (Test-Path $summaryPath) {
            $s = Get-Content $summaryPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $sttOk = $s.steps.stt.exit_code -eq 0
            $cor = $s.steps.correct
            $corOk = ($cor.skipped) -or ($cor.exit_code -eq 0 -and -not $cor.error)
            if ($sttOk -and $corOk) { Ok 'smoke' "STT·교정·병합 정상 (${sec}초)" }
            else { Bad 'smoke' "실패 — midterm_eval\results\smoke\setup 의 stderr 파일 확인 (STT 종료코드 $($s.steps.stt.exit_code), 교정 $($cor | ConvertTo-Json -Compress))" }
        } else { Bad 'smoke' '실패 — midterm_eval\results\smoke\setup\pipeline.log 확인' }
    }
}

# ---------------------------------------------------------------- 8. 결과
Step '8/8 결과'
$failed = 0
foreach ($k in $Results.Keys) {
    $state, $msg = $Results[$k]
    $color = switch ($state) { 'OK' { 'Green' } '주의' { 'Yellow' } default { 'Red' } }
    if ($state -eq '실패') { $failed++ }
    Write-Host ("  [{0}] {1}" -f $state, $msg) -ForegroundColor $color
}
Write-Host ''
if ($failed -eq 0) {
    Write-Host '준비 완료! 다음:' -ForegroundColor Green
    Write-Host '  - 앱 실행: 저장소 맨 위 run_app.bat 더블클릭 (첫 실행은 빌드 5~10분)'
    Write-Host '  - 측정: midterm_eval\HANDOFF.md 의 "측정 순서" 참고'
} else {
    Write-Host "실패 $failed개 — 위 안내대로 고친 뒤 setup.bat을 다시 실행하세요 (끝난 단계는 건너뜀)." -ForegroundColor Red
    Write-Host '  해결이 안 되면 setup.log 마지막 부분을 Claude에게 보여 주세요.'
}
try { Stop-Transcript | Out-Null } catch {}
exit $failed
