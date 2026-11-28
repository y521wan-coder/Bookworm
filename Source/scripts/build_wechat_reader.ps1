$ErrorActionPreference = 'Stop'
$sourceRoot = Split-Path -Parent $PSScriptRoot
$project = Join-Path $sourceRoot 'wechat_reader\WeChatMessageReaderAssistant.App\WeChatMessageReaderAssistant.App.csproj'
$output = Join-Path $sourceRoot 'wechat_reader\publish'
$dotnet = Get-Command dotnet -ErrorAction SilentlyContinue
if ($null -eq $dotnet -or -not (& $dotnet.Source --list-sdks)) {
    $localSdk = Join-Path (Split-Path -Parent $sourceRoot) 'Build_Tools\dotnet\dotnet.exe'
    if (-not (Test-Path -LiteralPath $localSdk)) {
        throw '需要 .NET 8 Windows Desktop SDK。可安装到系统，或放在项目 Build_Tools\dotnet。'
    }
    $dotnetPath = $localSdk
} else {
    $dotnetPath = $dotnet.Source
}
& $dotnetPath publish $project -c Release -r win-x64 --self-contained true -o $output /p:PublishSingleFile=false
if ($LASTEXITCODE -ne 0) { throw "微信助手构建失败，退出码 $LASTEXITCODE" }
if (-not (Test-Path -LiteralPath (Join-Path $output 'WeChatMessageReaderAssistant.exe'))) {
    throw '发布目录缺少微信助手 EXE。'
}
