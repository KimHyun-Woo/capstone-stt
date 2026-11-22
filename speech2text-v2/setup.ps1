param(
    [string]$Python = "python",
    [string]$AssetRoot = "",
    [string]$FFmpegDir = "",
    [string]$Wheelhouse = ""
)
$ErrorActionPreference = "Stop"
$moduleRoot = $PSScriptRoot
$runtimePath = Join-Path $moduleRoot ".venv"
$runtimePython = Join-Path $runtimePath "Scripts\python.exe"

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    $setupTemp = Join-Path $moduleRoot ".cache\setup-temp"
    $pipCache = Join-Path $moduleRoot ".cache\pip"
    New-Item -ItemType Directory -Force -Path $setupTemp, $pipCache | Out-Null
    $previousTemp, $previousTmp, $previousPipCache = $env:TEMP, $env:TMP, $env:PIP_CACHE_DIR
    try {
        $extendedTemp = Get-SetupExtendedPath $setupTemp
        $env:TEMP, $env:TMP, $env:PIP_CACHE_DIR = $extendedTemp, $extendedTemp, $pipCache
        & $Executable @Arguments
        $commandExit = $LASTEXITCODE
    } finally {
        $env:TEMP, $env:TMP, $env:PIP_CACHE_DIR = $previousTemp, $previousTmp, $previousPipCache
    }
    if ($commandExit -ne 0) { throw "Command failed with exit code ${commandExit}: $Executable" }
}

function Get-SetupFullPath {
    param([string]$Value)
    if (-not [IO.Path]::IsPathRooted($Value)) { $Value = Join-Path (Get-Location).Path $Value }
    return [IO.Path]::GetFullPath($Value)
}

function Get-SetupExtendedPath {
    param([string]$Value)
    if ($Value.StartsWith('\\?\')) { return $Value }
    if ($Value.StartsWith('\\')) { return '\\?\UNC\' + $Value.Substring(2) }
    return '\\?\' + $Value
}

# Check external prerequisites before installing or downloading large artifacts.
Invoke-Checked -Executable $Python -Arguments @("-I", "-c", "import sys,struct; assert sys.version_info[:2] == (3,13) and struct.calcsize('P') == 8, 'Requires Python 3.13 x64'")
if (-not $FFmpegDir) {
    $ffmpegCommand = Get-Command ffmpeg -CommandType Application -ErrorAction Stop
    $FFmpegDir = Split-Path -Parent $ffmpegCommand.Source
}
$FFmpegDir = Get-SetupFullPath $FFmpegDir
foreach ($tool in @("ffmpeg.exe", "ffprobe.exe")) {
    $toolExecutable = Join-Path $FFmpegDir $tool
    if (-not (Test-Path -LiteralPath $toolExecutable -PathType Leaf)) { throw "Missing tool: $toolExecutable" }
    & $toolExecutable -version *> $null
    if ($LASTEXITCODE -ne 0) { throw "Tool cannot run: $toolExecutable" }
}
if (-not $AssetRoot) { $AssetRoot = Join-Path $moduleRoot "models" }
$AssetRoot = Get-SetupFullPath $AssetRoot
if (Test-Path -LiteralPath $runtimePath) {
    if (-not (Test-Path -LiteralPath $runtimePython -PathType Leaf)) { throw "Existing .venv is not a usable Python environment." }
} else {
    Invoke-Checked -Executable $Python -Arguments @("-I", "-m", "venv", $runtimePath)
}
Invoke-Checked -Executable $runtimePython -Arguments @("-I", "-c", "import sys,struct; assert sys.version_info[:2] == (3,13) and struct.calcsize('P') == 8")
$packageSources = @("--extra-index-url", "https://download.pytorch.org/whl/cu128")
if ($Wheelhouse) {
    $Wheelhouse = (Resolve-Path -LiteralPath $Wheelhouse).Path
    $packageSources = @("--no-index", "--find-links", $Wheelhouse)
}
Invoke-Checked -Executable $runtimePython -Arguments (@("-I", "-m", "pip", "install", "--require-hashes", "--only-binary=:all:") + $packageSources + @("-r", (Join-Path $moduleRoot "requirements-win-cu128.lock")))
# The pinned setuptools runtime includes bdist_wheel. Avoid an unpinned temporary
# build environment; all build operations use the declared, pinned setuptools.
Invoke-Checked -Executable $runtimePython -Arguments @("-I", "-m", "pip", "install", "--no-deps", "--no-build-isolation", $moduleRoot)
$conversionDeps = Get-SetupExtendedPath (Join-Path $moduleRoot ".cache\conversion-deps")
Invoke-Checked -Executable $runtimePython -Arguments (@("-I", "-m", "pip", "install", "--target", $conversionDeps, "--upgrade", "--no-deps", "--require-hashes", "--only-binary=:all:") + $packageSources + @("-r", (Join-Path $moduleRoot "requirements-conversion.lock")))
Invoke-Checked -Executable $runtimePython -Arguments @("-I", "-X", "utf8", (Join-Path $moduleRoot "scripts\download_models.py"), "--asset-root", $AssetRoot, "--conversion-deps", $conversionDeps)
Invoke-Checked -Executable $runtimePython -Arguments @("-I", "-m", "pip", "check")
Invoke-Checked -Executable $runtimePython -Arguments @("-I", "-c", "import importlib.util; assert importlib.util.find_spec('onnx') is None, 'ONNX must remain outside the runtime environment'")
# Publish launcher configuration only after installation and every asset check
# succeeds. Model preparation can resume without a half-ready launcher config.
$cachePath = Join-Path $moduleRoot ".cache"
New-Item -ItemType Directory -Force -Path $cachePath | Out-Null
$configPath = Join-Path $cachePath "runtime-config.json"
$configTemporary = Join-Path $cachePath ("runtime-config-" + [guid]::NewGuid().ToString("N") + ".tmp")
$config = @{asset_root = $AssetRoot; ffmpeg_dir = $FFmpegDir; engine_version = "0.2.0rc1"} | ConvertTo-Json
[IO.File]::WriteAllText($configTemporary, $config, (New-Object Text.UTF8Encoding($false)))
try {
    if (Test-Path -LiteralPath $configPath) {
        [IO.File]::Replace($configTemporary, $configPath, [NullString]::Value)
    } else {
        [IO.File]::Move($configTemporary, $configPath)
    }
} finally {
    if (Test-Path -LiteralPath $configTemporary) { Remove-Item -LiteralPath $configTemporary }
}
Write-Host "STTP setup complete. Run worker.cmd or transcribe.cmd."
