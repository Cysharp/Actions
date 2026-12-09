# Linux guest helper

`benchmark_guest.py` installs an approved runtime, inspects Ubuntu 24.04 guests, stages benchmark artifacts, executes them with systemd, and cleans each lease. Python 3, systemd, cgroup v2 and native .NET dependencies are prerequisites. The workload Docker image starts without .NET.

The trusted controller invokes it as root with one base64-encoded JSON argument. Required fields are `environmentId`, `operationId`, `epoch`, `role`, `action`, `runId`, and `leaseId`. Identifiers are 32 lowercase hexadecimal characters; roles are `server` and `client`. Actions are `validate`, `bind`, `execute`, and `clean`. Output is a bounded JSON report. Approval settings, repository credentials, and cloud credentials do not belong in this helper.

Optional `runtime` carries version/url/sha512. `runtime.json` pins ASP.NET Core Runtime 10.0.15 linux-x64 to its official archive and SHA-512. Validate installs it under a digest-specific directory. Execution uses its absolute dotnet path and disables roll-forward. Publish applications with the same RuntimeFrameworkVersion. Native OS packages are not version-pinned; this is not a fully reproducible OS image.

Bind and Execute accept `launch` with artifact, benchmark, and maximumSeconds. Artifacts contain url/sha256, restricted to public HTTPS Azure Blob URLs ending in `/benchmarks/<sha256>.tar.gz`. SAS, credentials, redirects and arbitrary entry points are rejected. A trusted publisher must establish the artifact's provenance; its digest alone does not authenticate a producer. Downloads are capped at 256 MiB; extraction permits at most 20,000 regular files/directories and 1 GiB of declared content, with additional decompression and metadata-read bounds. Links, special files, duplicate paths and path escapes are rejected.

The root-owned journal in `/var/lib/benchmark-guest` fences stale operations and returns completed results on duplicate requests. Bind creates a DynamicUser idle service and stages immutable lease files. Execute durably records launch intent before replacing the idle service with the benchmark. An uncertain launch is not repeated. The server report confirms startup; the client report requires exit code zero. Supported workloads are MagicOnion Unary, StreamingHub, ServerStreaming, and Broadcast at 15/30/60 FPS over h2c, h2, and h3 with messagepack/memorypack. TLS uses the existing benchmark certificate on the private pair network. h3 requires Ubuntu 24.04 libmsquic on both guests and exact HTTP/3 on the client. The workload Docker check runs all three protocols on the same pair with cleanup between runs. Cleanup stops the cgroup, verifies no processes or runtime directory remain, and removes extracted lease artifacts. Verified root-only archive caches remain for reuse.

## Local checks

From the repository root:

```powershell
python -m unittest discover -s guest -p test_benchmark_guest.py -v
python -m unittest discover -s guest -p test_workload.py -v
./benchmark/guest/verify-docker.ps1
```

Docker Desktop must use Linux containers and cgroup v2. The last command runs protocol tests and real-systemd inspection, preparation, process cleanup and reuse tests.

To publish and execute the existing MagicOnion benchmark pair:

```powershell
./benchmark/guest/verify-workload.ps1 -MagicOnionDirectory C:/github/cysharp/MagicOnion
# Reuse the published files on subsequent runs:
./benchmark/guest/verify-workload.ps1 -MagicOnionDirectory C:/github/cysharp/MagicOnion -SkipPublish
```

The workload script downloads and checks the pinned runtime, publishes server/client with that runtime version, packages their output, and seeds an image-local archive cache. It runs two short unary workloads on the same container pair with cleanup between leases. Containers use private IPv4 addresses on an internal Docker network. This tests real RPC execution, not throughput. It does not upload artifacts or verify live Blob downloads. No Datadog credentials or external result-upload step are supplied.

Both scripts require a development Docker engine: systemd containers use `--privileged`, a private cgroup namespace, and tmpfs, without host directories, host cgroup mounts, or the Docker socket. Run only trusted source and artifacts. Finally blocks attempt container/network removal, including partially failed startup; Docker daemon failure can still prevent removal and is reported. Images and ignored `benchmark/guest/.work` publish/cache files remain for subsequent runs. The CPU/kernel/NIC reflect Docker's host and are not a cloud performance baseline. Cloud permissions, VM agents and real network throughput require separate verification.

## Local artifact manifest

A normal workload verification requires a clean, trusted MagicOnion checkout. It records HEAD, publishes into a fresh ignored build directory, and writes `benchmark/guest/.work/artifact-manifest.json` only after packaging both roles. The manifest has schemaVersion=1, targetCommit, runtime, server and client. Each role contains the public test URL and SHA-256 of its archive. Timestamps and owner metadata in archives are normalized, so packaging unchanged file bytes and executable modes gives stable digests. This does not claim reproducible compilation.

`-SkipPublish` uses the existing manifest and validates both cached archives and the current runtime pin before creating any container. Old caches from runs before manifest support require one normal publish. The manifest is local evidence, not a signature or proof of a trusted build. Authentication of a production publisher and actual Blob uploads remain separate work. The test URLs are placeholders backed by image-local caches. Fresh build directories remain under ignored `.work` for inspection.

## Collected measurements

The client uses its existing `--report` option in the private session runtime directory. After successful exit, the helper reads at most 64 KiB from a regular file without following symlinks. It accepts exactly the requested rounds (1–5) and extracts only requestsPerSecond, meanLatencyMs, p99LatencyMs, maxCpuPercent and maxMemoryMb. These are client metrics. Missing, duplicate, malformed, negative and nonfinite values fail the guest operation. Raw report metadata and logs are not returned as results. This adapter depends on the existing MagicOnion report labels; format changes fail closed.

The Docker workload check saves the measurements with run/environment/lease IDs, target commit and both artifact references under `benchmark/guest/.work/results/<runId>.json` before cleanup. A duplicate save must match the existing bytes; it cannot replace a different result. The files remain after containers are removed. This short smoke test is not a performance baseline. A save error fails the harness and triggers container cleanup; scheduled save retries are tested in the management service. Cloud uploads and Datadog export are not connected.


## Build and publish artifacts

Build in a clean, trusted MagicOnion checkout with no publisher credential or federation permission:

```powershell
./benchmark/guest/build-artifacts.ps1 -MagicOnionDirectory C:/github/cysharp/MagicOnion -OutputDirectory ./benchmark/guest/.work/publisher-build
```

The output directory must be new. The script checks the source commit before and after publishing, pins the runtime, and creates deterministic server/client archives plus a manifest. Do not grant upload credentials to a job that runs untrusted PR code or MSBuild targets. The token check is a guard, not a sandbox: use separate build and publisher jobs/machines and restrict the publisher workflow/ref/environment.

In a separate trusted publisher job, obtain a short-lived `Benchmark.Publish` token through the configured identity federation and set `BENCHMARK_PUBLISH_TOKEN` without logging it. Run only the trusted uploader; do not execute the uploaded source or binaries:

```powershell
python benchmark/guest/upload_artifacts.py --work ./benchmark/guest/.work/publisher-build --expected-commit <verified-source-commit> --runtime-id <approved-runtime-id> --endpoint https://<publisher-api>
```

No private repository checkout or PAT is required. The endpoint receives archive bytes and digest/runtime metadata; it chooses storage URLs itself. Each archive is limited to 64 MiB by this API. Redirects are rejected. Transport errors and 5xx responses retry the same content; conflicts and authorization failures stop. Source commit and runtime pin must match the separately verified build inputs. A signed token identifies the publisher, not the truth of arbitrary commit metadata.

For local testing only, use `--endpoint http://localhost:5088/local-api/publisher --allow-local` with the local publisher token and matching runtime pin. The build and upload scripts never deploy Azure resources. Production federation, storage access, delivery and retention configuration remain separate setup steps.

Tests: `python -m unittest discover -s guest -p test_upload_artifacts.py` and `python -m unittest discover -s guest -p test_artifact_manifest.py`.

## v2 workflow connection and names

`benchmark-manual-v2.yaml` calls `benchmark-publish-v2.yaml`, then starts `benchmark-execute-v2.yaml` only after publication succeeds. Initial build/publication is restricted to manual dispatch on Actions main; automatic MagicOnion scheduling remains on the existing path. One Server/Client pair is built per commit/runtime, even for multiple measurement configurations. All selected configs must use the approved profile and repository builds; incompatible selections fail before build and again before publication.

Both jobs run on standard GitHub-hosted Ubuntu runners. The build job has `contents: read`. The publication job uses the protected `benchmark-publisher` environment for manual runs or `benchmark-scheduled-publisher` for scheduled MagicOnion runs. It checks out approved control code and configuration data, downloads the package from the same workflow run, checks commit, runtime and digests, and exchanges GitHub OIDC for a dedicated publisher token in memory. The benchmark executable runs on the measurement VMs. The execution job uses its separate identity and environment.

Set repository variable `BENCHMARK_CONTROL_SHA` to a full approved commit containing this workflow adapter. Use the same value for build/publication/execution; do not override it per environment. Protect main and both environments. Set publisher environment variables `BENCHMARK_PUBLISHER_ENDPOINT`, `BENCHMARK_TENANT_ID`, `BENCHMARK_PUBLISHER_CLIENT_ID`, and `BENCHMARK_PUBLISHER_AUDIENCE`. Execution settings remain documented in BenchmarkCtl. Real federation and network access have not been tested locally.

`benchmark/guest/profile.json` identifies the fixed runtime configuration as `aspnetcore-10-0-15-linux-x64-v1`. This ID identifies the runtime version and platform, not a MagicOnion build. `benchmark/guest/runtime.json` still pins the exact runtime version, archive URL and SHA-512. A changed runtime requires a new approved profile; changing the label alone must not change its contents. The new profile replaces the initial sample ID; old local records are not silently rewritten.

GitHub transfer artifact names are `<profile>-<full-target-commit>-<run-id>-<attempt>`. Thus the date alone never identifies a compiled binary. Server/Client Blob keys remain SHA-256 content addresses; the service indexes immutable publications by target commit and profile. Management Web shows that pair, with individual file digests and sizes in the detail dialog. Different compiled bytes for an existing pair are rejected, not overwritten. Archive packaging is deterministic for the same input bytes; compilation is not claimed to be reproducible across SDK/OS changes.

Only `artifact-manifest.json`, `build-metadata.json` and cache archives transfer between jobs, retained on GitHub for one day. Azure retention is separate. Rerun the whole workflow after a failure: retrying only publication in a newer workflow attempt will not select an older attempt's package. The uploader itself retries ambiguous transfers using the same bytes. Rebuilding different bytes for an existing publication can produce a conflict, which requires investigation rather than automatic replacement.

Validation: `python -m unittest discover -s guest -p test_publication_workflow.py`. This covers configuration constraints, identity-derived artifact names and package→uploader content checks without Azure. The manifest is data, not build attestation; protected workflows and isolated runners remain part of the trust boundary.


Artifact display names are separate from runtime IDs and Blob names. Packaging writes `build-metadata.json` with the build date (`yyyy-MM-dd`, Asia/Tokyo); upload forwards this optional date to the authenticated publication API. The service derives `magiconion-net10-20261202-219e76a` from that date, the runtime major version and the first seven commit characters. The management table shows `.NET 10.0.15` separately. The complete commit and archive digests remain authoritative; seven-character SHAs are display-only.

The publication retains its first recorded build date when identical bytes are uploaded again. Old packages without build metadata remain supported and show an unknown date; the service does not infer a build date from upload time or the runtime ID. Archive bytes and SHA-256 Blob keys do not include the display metadata. Do not rewrite historical dates when retrying an existing package.

Build comparison packages using the same clean source revision and separate output directories:

```powershell
./benchmark/guest/build-artifacts.ps1 -MagicOnionDirectory C:/github/cysharp/MagicOnion -OutputDirectory benchmark/guest/.work/compare-client -BuildVariant nuget-client-6-1-4
./benchmark/guest/build-artifacts.ps1 -MagicOnionDirectory C:/github/cysharp/MagicOnion -OutputDirectory benchmark/guest/.work/compare-server -BuildVariant nuget-server-6-1-4
python benchmark/guest/docker_workload.py --client-package benchmark/guest/.work/compare-client --server-package benchmark/guest/.work/compare-server
```

The comparison harness uses the repository build manifest and cache from the standard workload check. It measures repository and both NuGet variants on one isolated pair. The build-only workflow uses the variant derived from the public configuration. A publication job accepts one variant per package and matches the build metadata before uploading.

Use `--expanded` with the comparison packages to run Broadcast at 10,000 channels (one stream per channel) and both NuGet variants with Unary and StreamingHub over h2 and h3. Use `--repository-package` when the repository build is outside the default cache. The expanded check requires a Broadcast count in the report and prints the server estimate and client receive count separately.
