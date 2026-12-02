param([Parameter(Mandatory)][string]$MagicOnionDirectory, [Parameter(Mandatory)][string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
# Run in a build-only job, before granting any publisher token or federation permission.
if ($env:BENCHMARK_PUBLISH_TOKEN -or $env:ACTIONS_ID_TOKEN_REQUEST_TOKEN) { throw 'Do not build with publisher credentials.' }
$sourcePath = (Resolve-Path -LiteralPath $MagicOnionDirectory).Path
$commit = & git -C $sourcePath rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or -not $commit) { throw 'Cannot resolve source commit.' }
$commit = $commit.Trim()
$changes = & git -C $sourcePath status --porcelain --untracked-files=normal
if ($LASTEXITCODE -ne 0 -or $changes) { throw 'Use a clean trusted MagicOnion checkout.' }
$outputPath = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $outputPath) { throw 'Output directory must not exist.' }
New-Item -ItemType Directory -Path $outputPath | Out-Null
$pin = Get-Content (Join-Path $PSScriptRoot 'runtime.json') -Raw | ConvertFrom-Json
foreach ($role in @('Server', 'Client')) {
    & dotnet publish (Join-Path $sourcePath "perf/BenchmarkApp/PerformanceTest.$role") -c Release -r linux-x64 --self-contained false "-p:RuntimeFrameworkVersion=$($pin.version)" -p:UseAppHost=false -o (Join-Path $outputPath $role.ToLowerInvariant())
    if ($LASTEXITCODE -ne 0) { throw "Benchmark $role publish failed." }
}
$after = (& git -C $sourcePath rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $after -ne $commit) { throw 'Source commit changed during build.' }
$changes = & git -C $sourcePath status --porcelain --untracked-files=normal
if ($LASTEXITCODE -ne 0 -or $changes) { throw 'Source changed during build.' }
& python (Join-Path $PSScriptRoot 'artifact_manifest.py') $commit $outputPath $outputPath
if ($LASTEXITCODE -ne 0) { throw 'Artifact packaging failed.' }
Write-Output "Packaged commit $commit. Upload in a separate trusted publisher job."
