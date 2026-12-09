$ErrorActionPreference = 'Stop'
$containerName = 'benchmark-guest-test-' + [Guid]::NewGuid().ToString('N')
$imageName = 'benchmark-guest-test:local'

& docker build -f (Join-Path $PSScriptRoot 'Dockerfile.test') -t $imageName $PSScriptRoot
if ($LASTEXITCODE -ne 0) { throw 'Guest test image build failed.' }
try {
    & docker run -d --name $containerName --label cysharp.local-test=benchmark-guest --privileged --cgroupns=private --tmpfs /run --tmpfs /run/lock $imageName
    if ($LASTEXITCODE -ne 0) { throw 'Guest test container startup failed.' }
    $state = & docker exec $containerName timeout 30s systemctl is-system-running --wait
    if ($state -notin @('running', 'degraded')) { throw "Guest test systemd did not finish starting: $state" }
    & docker exec -w /opt/benchmark-guest $containerName python3 -m unittest -v test_benchmark_guest test_workload test_artifact_manifest test_results
    if ($LASTEXITCODE -ne 0) { throw 'Guest protocol tests failed.' }
    & docker exec -w /opt/benchmark-guest $containerName python3 test_systemd_guest.py -v
    if ($LASTEXITCODE -ne 0) { throw 'Guest systemd tests failed.' }
}
finally {
    & docker rm -f $containerName
    if ($LASTEXITCODE -ne 0) { throw "Test container cleanup failed: $containerName" }
}
