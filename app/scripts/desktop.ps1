param([switch]$Verify)

$ErrorActionPreference = 'Stop'
$taskProjectRoot = Split-Path -Parent $PSScriptRoot
$taskSocketDirectory = Join-Path $taskProjectRoot '.gradle'
$taskPreviousJavaOptions = $env:JAVA_TOOL_OPTIONS
$taskExitCode = 1

New-Item -ItemType Directory -Path $taskSocketDirectory -Force | Out-Null
# Some Windows JDKs fail to create their selector socket in the default temp path.
# Scope this workaround to the launched JVMs, and restore the caller's environment.
$taskSocketOption = '"-Djdk.net.unixdomain.tmpdir=' + $taskSocketDirectory + '"'
$env:JAVA_TOOL_OPTIONS = (@($taskPreviousJavaOptions, $taskSocketOption) | Where-Object { $_ }) -join ' '
Push-Location $taskProjectRoot
try {
    $taskGradleArguments = if ($Verify) {
        @(':app:desktopApp:compileKotlin', ':app:shared:jvmTest', '--console=plain', '--no-configuration-cache')
    } else {
        @(':app:desktopApp:run', '--console=plain', '--no-configuration-cache')
    }
    & (Join-Path $taskProjectRoot 'gradlew.bat') @taskGradleArguments
    $taskExitCode = $LASTEXITCODE
} finally {
    Pop-Location
    $env:JAVA_TOOL_OPTIONS = $taskPreviousJavaOptions
}
exit $taskExitCode
