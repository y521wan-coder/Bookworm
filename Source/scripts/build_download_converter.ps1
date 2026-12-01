$ErrorActionPreference = 'Stop'
$sourceRoot = Split-Path -Parent $PSScriptRoot
$projectRoot = Join-Path $sourceRoot 'download_converter'
$publish = Join-Path $projectRoot 'publish'
$dependencyRoot = Join-Path (Split-Path -Parent $sourceRoot) 'Build_Tools\download_converter'
$dotnet = Join-Path $dependencyRoot 'dotnet\dotnet.exe'
if (-not (Test-Path -LiteralPath $dotnet)) { throw "Missing downloader .NET 10 SDK: $dotnet" }
$env:NUGET_PACKAGES = Join-Path $dependencyRoot 'nuget\packages'

Push-Location $projectRoot
try {
    & python (Join-Path $projectRoot 'worker\scripts\build_worker.py')
    if ($LASTEXITCODE -ne 0) { throw "Downloader worker build failed: $LASTEXITCODE" }
    & $dotnet publish (Join-Path $projectRoot 'src\AccessibleVideoToText.App\AccessibleVideoToText.App.csproj') -c Release -r win-x64 --self-contained true -o $publish
    if ($LASTEXITCODE -ne 0) { throw "Downloader app build failed: $LASTEXITCODE" }
    Copy-Item -LiteralPath (Join-Path $projectRoot 'worker\dist\feichuan-worker.exe') -Destination $publish -Force
    foreach ($name in @('ffmpeg.exe', 'ffprobe.exe', 'yt-dlp.exe', 'SHA2-256SUMS')) {
        $origin = Join-Path $dependencyRoot "tools\$name"
        if (-not (Test-Path -LiteralPath $origin)) { throw "Missing downloader tool: $origin" }
        $toolsDir = Join-Path $publish 'tools'
        New-Item -ItemType Directory -Path $toolsDir -Force | Out-Null
        Copy-Item -LiteralPath $origin -Destination $toolsDir -Force
    }
    Copy-Item -LiteralPath (Join-Path $projectRoot 'worker\assets') -Destination $publish -Recurse -Force
    Copy-Item -LiteralPath (Join-Path $projectRoot 'worker\licenses') -Destination $publish -Recurse -Force
    Copy-Item -LiteralPath (Join-Path $projectRoot 'THIRD_PARTY_NOTICES.txt') -Destination $publish -Force
    foreach ($name in @('隐私说明.txt', '快捷键.txt', '测试候选版说明.txt')) {
        Copy-Item -LiteralPath (Join-Path $projectRoot "docs\release\$name") -Destination $publish -Force
    }
    $publishLogs = Join-Path $publish 'logs'
    if (Test-Path -LiteralPath $publishLogs) {
        Remove-Item -LiteralPath $publishLogs -Recurse -Force
    }
    foreach ($required in @('飞船下载转换工具.exe', 'feichuan-worker.exe', 'tools\ffmpeg.exe', 'tools\ffprobe.exe', 'tools\yt-dlp.exe')) {
        if (-not (Test-Path -LiteralPath (Join-Path $publish $required))) { throw "Missing downloader payload: $required" }
    }
} finally {
    Pop-Location
}
