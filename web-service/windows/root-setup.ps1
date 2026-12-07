param(
    [ValidateSet('ask', 'mock', 'v2', 'local', 'resident')][string]$Mode = 'ask',
    [ValidateRange(0, 65535)][int]$Port = 0,
    [string]$InferencePython = '',
    [string]$ModelPath = '',
    [string]$AssetRoot = '',
    [string]$FFmpegDir = '',
    [string]$EngineProfile = '',
    [string]$Wheelhouse = '',
    [switch]$NoPrompt,
    [switch]$Offline,
    [switch]$ForceEngineSetup
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding

function Invoke-Script {
    param([string]$ScriptPath, [hashtable]$Parameters)
    & $ScriptPath @Parameters
    if ($LASTEXITCODE -ne 0) {
        throw ("Step failed (exit code " + $LASTEXITCODE + "): " + $ScriptPath)
    }
}

function Get-SetupPath {
    param([string]$Path)
    if ($Path) {
        $cleaned = $Path.Trim().Trim('"')
        if (-not $cleaned) { return '' }
        $expanded = [Environment]::ExpandEnvironmentVariables($cleaned)
        return $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($expanded)
    }
}

function Test-V2AssetsReady {
    param([string]$EngineDir, [string]$WebDir, [string]$ExplicitAssetRoot)
    # 1) Reuse already-configured valid v2 profile in web-service/var/local-engine.json
    $savedProfilePath = Join-Path $WebDir 'var\local-engine.json'
    if (-not $ExplicitAssetRoot -and (Test-Path -LiteralPath $savedProfilePath -PathType Leaf)) {
        try {
            $prof = Get-Content -LiteralPath $savedProfilePath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($prof.provider -eq 'v2' -and $prof.command -and $prof.command.Count -gt 0 -and $prof.environment -and $prof.environment.STTP_ASSET_ROOT) {
                $savedPy = [string]$prof.command[0]
                $savedAssets = [string]$prof.environment.STTP_ASSET_ROOT
                $savedVad = Join-Path $savedAssets 'pyannote-segmentation-3.0\model.pt'
                $savedWhisper = Join-Path $savedAssets 'whisper-large-v3-turbo\model.safetensors'
                if ((Test-Path -LiteralPath $savedPy -PathType Leaf) -and (Test-Path -LiteralPath $savedVad -PathType Leaf) -and (Test-Path -LiteralPath $savedWhisper -PathType Leaf)) {
                    return $true
                }
            }
        } catch {
            # fall through to standard speech2text-v2 check
        }
    }
    # 2) Standard speech2text-v2/.venv + runtime-config.json / explicit asset root check
    $venvPy = Join-Path $EngineDir '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $venvPy -PathType Leaf)) { return $false }
    $resolvedAssets = $ExplicitAssetRoot
    if (-not $resolvedAssets) {
        $runtimeCfgPath = Join-Path $EngineDir '.cache\runtime-config.json'
        if (-not (Test-Path -LiteralPath $runtimeCfgPath -PathType Leaf)) { return $false }
        try {
            $cfg = Get-Content -LiteralPath $runtimeCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($cfg.asset_root) { $resolvedAssets = [string]$cfg.asset_root }
        } catch {
            return $false
        }
    }
    if (-not $resolvedAssets) { $resolvedAssets = Join-Path $EngineDir 'models' }
    $vadModel = Join-Path $resolvedAssets 'pyannote-segmentation-3.0\model.pt'
    $whisperWeights = Join-Path $resolvedAssets 'whisper-large-v3-turbo\model.safetensors'
    return (Test-Path -LiteralPath $vadModel -PathType Leaf) -and (Test-Path -LiteralPath $whisperWeights -PathType Leaf)
}

function Get-PreviousRootMode {
    param([string]$WebDir)
    $launcherPath = Join-Path $WebDir 'var\launcher.json'
    if (-not (Test-Path -LiteralPath $launcherPath -PathType Leaf)) { return 'mock' }
    try {
        $launcher = Get-Content -LiteralPath $launcherPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($launcher.mode -eq 'local') {
            $profilePath = Join-Path $WebDir 'var\local-engine.json'
            if (Test-Path -LiteralPath $profilePath -PathType Leaf) {
                $prof = Get-Content -LiteralPath $profilePath -Raw -Encoding UTF8 | ConvertFrom-Json
                if ($prof.provider -eq 'v2') { return 'v2' }
            }
            return 'local'
        }
        if ($launcher.mode) { return [string]$launcher.mode }
    } catch {
        return 'mock'
    }
    return 'mock'
}

try {
    if (-not [Environment]::Is64BitProcess -or $env:PROCESSOR_ARCHITECTURE -ne 'AMD64') {
        throw 'This installer requires 64-bit Windows on x64.'
    }
    $webDir = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    $repoRoot = [IO.Path]::GetFullPath((Join-Path $webDir '..'))
    $webSetup = Join-Path $webDir 'windows\setup.ps1'
    $engineDir = Join-Path $repoRoot 'speech2text-v2'
    $engineSetup = Join-Path $engineDir 'setup.ps1'

    # Resolve user paths before web setup changes the working directory.
    $InferencePython = Get-SetupPath $InferencePython
    $ModelPath = Get-SetupPath $ModelPath
    $AssetRoot = Get-SetupPath $AssetRoot
    $FFmpegDir = Get-SetupPath $FFmpegDir
    $EngineProfile = Get-SetupPath $EngineProfile
    $Wheelhouse = Get-SetupPath $Wheelhouse

    $selectedMode = $Mode
    if ($selectedMode -eq 'ask') {
        $prevMode = Get-PreviousRootMode $webDir
        if ($NoPrompt) {
            $selectedMode = $prevMode
        } else {
            $defaultChoice = '1'
            if ($prevMode -eq 'v2') { $defaultChoice = '2' }
            elseif ($prevMode -eq 'resident' -or $prevMode -eq 'local') { $defaultChoice = '3' }

            Write-Host ''
            Write-Host '=== Capstone STT 통합 설치 (Windows 10/11 x64) ==='
            Write-Host '  1) Mock 모드          : GPU 불필요 · 빠른 UI/API 체험 (Python·FFmpeg 자동 준비)'
            Write-Host '  2) 로컬 GPU v2 [권장] : NVIDIA CUDA GPU · speech2text-v2 + Whisper/VAD 모델 일괄 준비'
            Write-Host '  3) 고급 모드          : web-service 상세 설정 직접 선택 (이전 상주 / v1 호환)'
            Write-Host ("기본 선택: [" + $defaultChoice + "] (Enter 입력 시 기본값 적용)")
            Write-Host ''
            $rawAnswer = Read-Host ("설치 모드를 선택하세요 (1 / 2 / 3) [" + $defaultChoice + "]")
            $answer = if ($null -eq $rawAnswer) { '' } else { $rawAnswer.Trim() }
            if (-not $answer) { $answer = $defaultChoice }
            if ($answer -eq '1') { $selectedMode = 'mock' }
            elseif ($answer -eq '2') { $selectedMode = 'v2' }
            elseif ($answer -eq '3') { $selectedMode = 'advanced' }
            else { throw '1, 2, 3 중 하나를 선택해 주세요.' }
        }
    }

    if ($selectedMode -eq 'mock' -or $selectedMode -eq 'local' -or $selectedMode -eq 'resident' -or $selectedMode -eq 'advanced') {
        $forwardMode = $selectedMode
        if ($forwardMode -eq 'advanced') { $forwardMode = 'ask' }
        $pass = @{ Mode = $forwardMode }
        if ($Port -gt 0) { $pass['Port'] = $Port }
        if ($InferencePython) { $pass['InferencePython'] = $InferencePython }
        if ($ModelPath) { $pass['ModelPath'] = $ModelPath }
        if ($AssetRoot) { $pass['AssetRoot'] = $AssetRoot }
        if ($FFmpegDir) { $pass['FFmpegDir'] = $FFmpegDir }
        if ($EngineProfile) { $pass['EngineProfile'] = $EngineProfile }
        if ($NoPrompt -or $selectedMode -eq 'mock') { $pass['NoPrompt'] = $true }
        if ($Offline) { $pass['Offline'] = $true }
        Invoke-Script -ScriptPath $webSetup -Parameters $pass
        exit 0
    }

    # Unified v2 GPU setup flow
    if ($ModelPath) {
        throw 'v2 GPU 모드의 모델 자산 경로는 -AssetRoot로 지정해 주세요.'
    }
    if ($EngineProfile) {
        $pass = @{ Mode = 'v2'; EngineProfile = $EngineProfile; NoPrompt = $true }
        if ($Port -gt 0) { $pass['Port'] = $Port }
        if ($Offline) { $pass['Offline'] = $true }
        Invoke-Script -ScriptPath $webSetup -Parameters $pass
        exit 0
    }

    Write-Host '[1/3] 웹 실행 환경(uv · Python 3.13 · FFmpeg · web-service/.venv) 준비 중 ...'
    $prepArgs = @{ PrepareToolsOnly = $true }
    if ($Offline) { $prepArgs['Offline'] = $true }
    Invoke-Script -ScriptPath $webSetup -Parameters $prepArgs

    $resolvedFFmpegDir = $FFmpegDir
    if (-not $resolvedFFmpegDir) {
        $resolvedFFmpegDir = Join-Path $webDir 'var\tools'
    }
    $resolvedFFmpegDir = [IO.Path]::GetFullPath($resolvedFFmpegDir)

    $needEngineSetup = $false
    if (-not $InferencePython) {
        if ($ForceEngineSetup -or -not (Test-V2AssetsReady -EngineDir $engineDir -WebDir $webDir -ExplicitAssetRoot $AssetRoot)) {
            $needEngineSetup = $true
        }
    }

    if ($needEngineSetup) {
        if (-not (Test-Path -LiteralPath $engineSetup -PathType Leaf)) {
            throw ('speech2text-v2 setup script not found: ' + $engineSetup)
        }
        if ($Offline -and -not $Wheelhouse) {
            throw '오프라인 v2 엔진 신규 설치에는 -Wheelhouse가 필요합니다. 기존 추론 환경을 연결하려면 -InferencePython과 -AssetRoot를 지정해 주세요.'
        }
        $nvSmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
        if (-not $nvSmi) {
            throw 'NVIDIA GPU 드라이버(nvidia-smi)가 감지되지 않았습니다. 최신 NVIDIA 드라이버(CUDA 12.8 지원)를 설치하거나, GPU 없는 PC에서는 1) Mock 모드를 선택해 주세요.'
        }
        & $nvSmi.Source -L *> $null
        if ($LASTEXITCODE -ne 0) {
            throw 'NVIDIA GPU를 인식하지 못했습니다(nvidia-smi 실패). 드라이버 상태를 확인하거나 1) Mock 모드를 선택해 주세요.'
        }
        $webPy = Join-Path $webDir '.venv\Scripts\python.exe'
        $basePy = (& $webPy -X utf8 -c "import os, sys; print(os.path.join(sys.base_prefix, 'python.exe'))").Trim()
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $basePy -PathType Leaf)) {
            throw '웹 환경에서 관리형 Python 3.13 경로를 확인하지 못했습니다.'
        }
        Write-Host '[2/3] speech2text-v2 GPU 추론 환경 및 Whisper/VAD 모델 자산 준비 중 ...'
        $engArgs = @{ Python = $basePy; FFmpegDir = $resolvedFFmpegDir }
        if ($AssetRoot) { $engArgs['AssetRoot'] = $AssetRoot }
        if ($Wheelhouse) { $engArgs['Wheelhouse'] = $Wheelhouse }
        Invoke-Script -ScriptPath $engineSetup -Parameters $engArgs
    } else {
        Write-Host '[2/3] 기존 speech2text-v2 추론 환경 및 모델 자산을 재사용합니다.'
    }

    Write-Host '[3/3] web-service에 speech2text-v2(v2) 엔진 연결 및 GPU 환경 확인 중 ...'
    $v2Args = @{ Mode = 'v2'; NoPrompt = $true; RepoRoot = $repoRoot; FFmpegDir = $resolvedFFmpegDir }
    if ($Port -gt 0) { $v2Args['Port'] = $Port }
    if ($InferencePython) { $v2Args['InferencePython'] = $InferencePython }
    if ($AssetRoot) { $v2Args['AssetRoot'] = $AssetRoot }
    if ($Offline) { $v2Args['Offline'] = $true }
    Invoke-Script -ScriptPath $webSetup -Parameters $v2Args
    exit 0
} catch {
    Write-Host ('ROOT SETUP FAILED: ' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
