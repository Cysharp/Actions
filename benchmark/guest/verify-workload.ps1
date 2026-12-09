param([Parameter(Mandatory)][string]$MagicOnionDirectory, [switch]$SkipPublish)
$ErrorActionPreference = 'Stop'
$pin = Get-Content (Join-Path $PSScriptRoot 'runtime.json') -Raw | ConvertFrom-Json
$workPath = Join-Path $PSScriptRoot '.work'
$cachePath = Join-Path $workPath 'cache'
New-Item -ItemType Directory -Force -Path $cachePath | Out-Null
$runtimePath = Join-Path $cachePath ($pin.sha512 + '.tar.gz')
if (-not (Test-Path -LiteralPath $runtimePath)) {
    Invoke-WebRequest -Uri $pin.url -OutFile $runtimePath
}
if ((Get-FileHash -LiteralPath $runtimePath -Algorithm SHA512).Hash.ToLowerInvariant() -ne $pin.sha512) {
    throw 'Runtime archive digest mismatch.'
}
if (-not $SkipPublish) {
    $commit = (& git -C $MagicOnionDirectory rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0) { throw 'Cannot resolve source commit.' }
    $changes = & git -C $MagicOnionDirectory status --porcelain --untracked-files=normal
    if ($LASTEXITCODE -ne 0 -or $changes) { throw 'Use a clean trusted MagicOnion checkout.' }
    $publishPath = Join-Path $workPath ('build-' + [Guid]::NewGuid().ToString('N'))
    foreach ($role in @('Server', 'Client')) {
        & dotnet publish (Join-Path $MagicOnionDirectory "perf/BenchmarkApp/PerformanceTest.$role") -c Release -r linux-x64 --self-contained false "-p:RuntimeFrameworkVersion=$($pin.version)" -p:UseAppHost=false -o (Join-Path $publishPath $role.ToLowerInvariant())
        if ($LASTEXITCODE -ne 0) { throw "Benchmark $role publish failed." }
    }
    $cli = Join-Path $PSScriptRoot '../../src/BenchmarkCtl/BenchmarkCtl.csproj'
    & dotnet run --project $cli -c Release --no-launch-profile -- pack --source $publishPath --work $workPath --runtime-file (Join-Path $PSScriptRoot 'runtime.json') --target-commit $commit
    if ($LASTEXITCODE -ne 0) { throw 'Artifact manifest creation failed.' }
}
& python (Join-Path $PSScriptRoot 'docker_workload.py')
if ($LASTEXITCODE -ne 0) { throw 'Docker workload verification failed.' }
