param(
    [ValidateSet('ask', 'mock', 'v2', 'local', 'resident')][string]$Mode = 'ask',
    [ValidateRange(0, 65535)][int]$Port = 0,
    [string]$InferencePython = '',
    [string]$ModelPath = '',
    [string]$RepoRoot = '',
    [string]$AssetRoot = '',
    [string]$FFmpegDir = '',
    [string]$EngineProfile = '',
    [switch]$NoPrompt,
    [switch]$Offline,
    [switch]$PrepareToolsOnly
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$setupGuard = $null
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

try {
    if (-not [Environment]::Is64BitProcess -or $env:PROCESSOR_ARCHITECTURE -ne 'AMD64') {
        throw 'This launcher requires 64-bit Windows on x64.'
    }
    $serviceRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    Set-Location -LiteralPath $serviceRoot
    $dataRoot = Join-Path $serviceRoot 'var'
    $downloads = if ($env:STT_SETUP_DOWNLOADS_DIR) { [IO.Path]::GetFullPath($env:STT_SETUP_DOWNLOADS_DIR) } else { Join-Path $dataRoot 'downloads' }
    $tools = Join-Path $dataRoot 'tools'
    New-Item -ItemType Directory -Force $downloads, $tools | Out-Null
    $runtime = Join-Path $dataRoot 'runtime'
    New-Item -ItemType Directory -Force $runtime | Out-Null
    try {
        $setupGuard = [IO.File]::Open((Join-Path $runtime 'setup.lock'), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    } catch { throw 'Setup or application startup is already in progress.' }
    $launcherLock = Join-Path $runtime 'launcher.lock'
    if (Test-Path -LiteralPath $launcherLock) {
        try {
            $check = [IO.File]::Open($launcherLock, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
            $check.Dispose()
        } catch { throw 'The app is running. Use stop.bat before setup.' }
    }
    $specification = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'tools.json') -Raw | ConvertFrom-Json

    function Get-VerifiedArchive($Spec) {
        $archive = Join-Path $downloads $Spec.archive
        if (-not (Test-Path -LiteralPath $archive)) {
            if ($Offline) { throw ('Offline archive missing: ' + $archive) }
            Write-Host ('Downloading ' + $Spec.archive + ' ...')
            $partial = $archive + '.part'
            Invoke-WebRequest -Uri $Spec.url -OutFile $partial -UseBasicParsing -Headers @{ 'User-Agent' = 'Capstone-STT-Setup' }
            if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Spec.sha256) {
                throw ('SHA-256 mismatch: ' + $Spec.archive)
            }
            Move-Item -LiteralPath $partial -Destination $archive -Force
        }
        if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Spec.sha256) {
            throw ('SHA-256 mismatch. Replace the cached archive: ' + $archive)
        }
        return $archive
    }

    function Copy-ZipProgram($Archive, [string]$Name, [string]$Destination) {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::OpenRead($Archive)
        try {
            $entries = @($zip.Entries | Where-Object { $_.Name -eq $Name })
            if ($entries.Count -ne 1) { throw ('Expected one archive entry: ' + $Name) }
            New-Item -ItemType Directory -Force (Split-Path $Destination -Parent) | Out-Null
            $inputStream = $entries[0].Open()
            try {
                $outputStream = [IO.File]::Create($Destination + '.part')
                try { $inputStream.CopyTo($outputStream) } finally { $outputStream.Dispose() }
            } finally { $inputStream.Dispose() }
            Move-Item -LiteralPath ($Destination + '.part') -Destination $Destination -Force
        } finally { $zip.Dispose() }
    }

    $uvPath = Join-Path $tools 'uv/uv.exe'
    if (-not (Test-Path -LiteralPath $uvPath)) {
        $archive = Get-VerifiedArchive $specification.uv
        Copy-ZipProgram $archive 'uv.exe' $uvPath
    }
    $uvVersion = & $uvPath --version
    if ($LASTEXITCODE -ne 0 -or $uvVersion -notmatch ('^uv ' + [regex]::Escape($specification.uv.version) + '(\s|$)')) {
        throw 'Unexpected uv version. Restore the pinned executable in var/tools/uv/.'
    }
    $ffmpeg = Join-Path $tools 'ffmpeg.exe'
    $ffprobe = Join-Path $tools 'ffprobe.exe'
    if (-not (Test-Path -LiteralPath $ffmpeg) -or -not (Test-Path -LiteralPath $ffprobe)) {
        $archive = Get-VerifiedArchive $specification.ffmpeg
        Copy-ZipProgram $archive 'ffmpeg.exe' $ffmpeg
        Copy-ZipProgram $archive 'ffprobe.exe' $ffprobe
    }
    foreach ($program in @($ffmpeg, $ffprobe)) {
        $versionLines = @(& $program -version 2>&1)
        if ($LASTEXITCODE -ne 0 -or $versionLines[0] -notmatch ('version ' + [regex]::Escape($specification.ffmpeg.version) + '[-\s]')) {
            throw ('Unexpected media tool version: ' + $program)
        }
    }
    if (-not $env:UV_CACHE_DIR) { $env:UV_CACHE_DIR = Join-Path $dataRoot 'uv-cache' }
    if (-not $env:UV_PYTHON_INSTALL_DIR) { $env:UV_PYTHON_INSTALL_DIR = Join-Path $dataRoot 'python' }
    $env:UV_LINK_MODE = 'copy'
    $env:UV_PROJECT_ENVIRONMENT = Join-Path $serviceRoot '.venv'
    $env:PYTHONUTF8 = '1'
    $syncArgs = @('sync', '--locked', '--no-dev', '--python', '3.13.13', '--python-preference', 'only-managed')
    if ($Offline) { $syncArgs += '--offline' }
    Write-Host 'Preparing the locked web environment (no GPU packages) ...'
    & $uvPath @syncArgs
    if ($LASTEXITCODE -ne 0) {
        if (Test-Path -LiteralPath (Join-Path $serviceRoot '.venv')) {
            Write-Host '기존 .venv 파일이 다른 프로세스(실행 중인 Python·IDE/VS Code·터미널)에 잠겨 있을 수 있습니다. stop.bat 실행 및 에디터/Python 프로세스를 닫고 .venv 폴더를 정리한 뒤 다시 시도해 주세요.' -ForegroundColor Yellow
        }
        throw 'Web environment installation failed.'
    }
    $setupGuard.Dispose()
    $setupGuard = $null
    if ($PrepareToolsOnly) {
        Write-Host 'Web runtime tools and environment are ready.'
        exit 0
    }
    $python = Join-Path $serviceRoot '.venv/Scripts/python.exe'
    $setupArgs = @('-X', 'utf8', '-m', 'stt_service.windows_launcher', '--root', $serviceRoot, 'setup', '--mode', $Mode, '--port', $Port)
    if ($NoPrompt) { $setupArgs += '--no-input' }
    if ($InferencePython) { $setupArgs += @('--inference-python', $InferencePython) }
    if ($ModelPath) { $setupArgs += @('--model-path', $ModelPath) }
    if ($RepoRoot) { $setupArgs += @('--repo-root', $RepoRoot) }
    if ($AssetRoot) { $setupArgs += @('--asset-root', $AssetRoot) }
    if ($FFmpegDir) { $setupArgs += @('--ffmpeg-dir', $FFmpegDir) }
    if ($EngineProfile) { $setupArgs += @('--engine-profile', $EngineProfile) }
    & $python @setupArgs
    if ($LASTEXITCODE -ne 0) { throw 'Launcher configuration was not completed.' }
    Write-Host 'Ready. Double-click run.bat. Use stop.bat or close the run window to stop.'
    exit 0
} catch {
    Write-Host ('SETUP FAILED: ' + $_.Exception.Message) -ForegroundColor Red
    exit 1
} finally {
    if ($null -ne $setupGuard) { $setupGuard.Dispose() }
}
