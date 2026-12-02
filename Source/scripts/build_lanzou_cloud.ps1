param([string]$DotNetPath = 'dotnet')

$ErrorActionPreference = 'Stop'
$sourceRoot = Split-Path -Parent $PSScriptRoot
$component = Join-Path $sourceRoot 'lanzou_cloud'
$project = Join-Path $component 'LanzouAccessibleClient.App\LanzouAccessibleClient.App.csproj'
$output = Join-Path $component 'publish'
& $DotNetPath publish $project -c Release -r win-x64 --self-contained true -o $output -p:PublishSingleFile=true -p:EnableCompressionInSingleFile=true
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
