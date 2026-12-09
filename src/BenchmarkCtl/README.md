# BenchmarkCtl

Independent .NET 10 CLI for packaging artifacts, publishing them and requesting benchmark runs. The service runs the VM workload and owns environment cleanup and reuse.

## Local commands

```powershell
dotnet build src/BenchmarkCtl -c Release
dotnet run --project src/BenchmarkCtl -c Release --no-build -- run --request request.json --endpoint https://<execution-api> --token-file <private-token-file> --state <private-receipt.json> --result <public-result.json>
# Resume: repeat the same command and receipt. Deadline, proof and request key remain unchanged.
# Cancel: replace run with cancel, retaining the same request, endpoint and receipt.
```

`--allow-local` allows HTTP only for a loopback host and adds local simulation headers. Production accepts HTTPS and rejects redirects. For execution, the CLI reads an externally refreshed token file on every request.

Request JSON has `configuration`, `configSource: {commit,path}`, `target: {repository,commit}` and `source: {repository,workflowRunId,runAttempt,jobKey}`. Configuration data follows [the public configuration contract](../../contracts/benchmark/README.md). Target repository is MagicOnion; source is MagicOnion or Actions. Both commits must be full lower-case SHAs. Config paths are under `benchmark/configs/`. The CLI rejects duplicate/unknown object properties; catalog combinations, numerical limits and authorization remain service checks.

The client persists a random 32-byte base64url Run-Proof (43 characters) before submission, and a request key derived from the entire request including all matrix/source inputs. Network/5xx retries reuse the same proof, bytes and operation keys. Losing the receipt cannot be recovered using a public request key alone. Store the receipt and credential outside public artifacts; the receipt includes the proof. Unix receipt files are owner-only; Windows callers must use a private directory. One process holds the receipt lock. A new workflow attempt uses a new request identity.

The lifecycle is submit → wait with heartbeat → verify service-managed connection → start → wait for automatic execution/collection → read saved result → save public projection → complete. Preparing does not mean that the lease is ready. A lease-conflict response from connection is retried while waiting. `POST collect` is deliberately not used: for service-managed executions the service moves Running to Collecting itself; asking to collect while still running is rejected by the API. ResultNotSaved is retried while heartbeats continue.

Results are checked against run, target commit and configuration digest. Only fixed numeric measurement fields and public identifiers/digest are saved. The digest identifies the service's full stored result; the client cannot recompute it from the public projection alone. No raw VM logs, archive URLs or unrecognized response fields are written to the public result. A result file can exist before complete acknowledgement; exit code 0 is required before publication.

Heartbeat starts immediately after submission and runs every 45 seconds, including provisioning and result collection. The default overall deadline is 110 minutes, retained across resume. HTTP calls are bounded and retried at most three times. SIGINT/SIGTERM and failures attempt cancellation for up to 5 seconds with an independent token. A lost submit reply is recovered by replaying the original request before cancel. Hard kills, lost runner storage and lost credentials can prevent cancellation; service heartbeat/absolute deadlines remain responsible for reclamation. A cancel acknowledgement is not confirmation that cloud resources have been deleted.

For run and cancel, exit code 0 means confirmed success or cancel acknowledgement, 130 means interruption or deadline, and 1 means rejection or failure. Stdout is bounded JSON. Stderr reports phase changes and fixed error codes.

## Artifact packaging and publication

`pack` takes server and client publish directories, an explicit runtime pin and the complete source SHA. It writes normalized archives, their SHA-256 manifest and build metadata. `publish` validates the manifest, selected variant and both archive digests before requesting credentials. The publisher job exchanges GitHub OIDC in memory. Local verification supplies a simulation token with `--token-file`. See [build and publication commands](../../benchmark/guest/README.md#build-and-publish-artifacts).

## GitHub wiring

- `.github/actions/benchmark-run` builds the independent CLI from the approved control checkout, refreshes the execution token every two minutes, and supervises the process. The separate publisher CLI command obtains its own Entra token from the protected publication job.
- `.github/workflows/benchmark-execute-v2.yaml` is a reusable workflow with a bounded configuration matrix. `.github/workflows/benchmark-manual-v2.yaml` lets Actions select a MagicOnion commit and independent config commit. The manual workflow builds and publishes the selected commit/runtime in separate jobs before execution. Direct callers of the execution reusable workflow must supply previously published artifacts. See [build/publication setup](../../benchmark/guest/README.md#v2-workflow-connection-and-names).
- Both paths are opt-in (`BENCHMARK_V2_ENABLED=true`) and main-only; PR/pull_request_target runs are excluded. Existing ADE workflows and MagicOnion callers are unchanged.
- Configure the protected `benchmark-execution` environment in each caller repository, including approved branches/reviewers and the proper execution federation subject. Reusable workflows inherit the caller's repository context. No publisher role or infrastructure permission is requested here.
- The execution job uses the standard GitHub-hosted `ubuntu-24.04` runner. Its protected `benchmark-execution` job exchanges GitHub OIDC for an Entra access token scoped to the execution API.
- Pin the control revision alongside the workflow revision. The publication workflow expects its build and publication scripts under `benchmark/guest/` in the control checkout.
- Environment variables: `BENCHMARK_CONTROL_SHA` (approved full SHA containing v2 code), `BENCHMARK_EXECUTION_ENDPOINT`, `BENCHMARK_TENANT_ID`, `BENCHMARK_EXECUTION_CLIENT_ID`, `BENCHMARK_EXECUTION_AUDIENCE`. Control SHA is separate from the user-selected configuration SHA; config checkout is read as JSON only.
- The caller must pin the reusable workflow to an approved SHA and grant contents:read/id-token:write. Include a unique caller job key; each expanded matrix index/config path contributes to request identity.
- Only `result.json`, after successful completion, is uploaded for seven days. Receipt/token/request data stays in private runner temp and is never an artifact glob. Credential file is removed when the adapter exits; discarded runner storage is not a substitute for service cleanup.

Initial distribution builds from the approved source SHA on the runner. The manual workflow supports the mapped legacy suites through public configuration. See the compatibility table and remaining workload limits in [LEGACY-COMPATIBILITY.md](../../benchmark/LEGACY-COMPATIBILITY.md).

## Verification

```powershell
dotnet test src/BenchmarkCtl.Tests -c Release
python .github/actions/benchmark-run/test_github_adapter.py
seiton --include-actions .github/actions/benchmark-run/action.yaml .github/workflows/benchmark-execute-v2.yaml .github/workflows/benchmark-manual-v2.yaml
```

The tests use a public-contract fake HTTP service, so this repository can build/test without infrastructure source access. Real GitHub OIDC and Azure-backed execution still require separate deployment/integration approval.
