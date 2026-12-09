# Execution API v1 used by BenchmarkCtl

All calls require a Bearer token for the execution audience/role and `Run-Proof` (43-character base64url encoding of 32 random bytes). A caller must be on the service's execution identity allowlist. Config, target and source values are data and grant no authorization. The optional `target.branch` is the public target branch label for metrics, and is part of the idempotent request body. A fixed `target.commit` is still required. The caller owns branch-to-commit attribution. Omit the branch to use the detached-checkout label `HEAD`. Send only the short branch name, using up to 100 ASCII letters, digits, dots, underscores, slashes or hyphens. Begin with a letter or digit. Consecutive dots, consecutive slashes, and a trailing dot or slash are rejected.

| Method / path | Input | Successful response |
| --- | --- | --- |
| POST /v1/runs | configuration, configSource, target, source; Idempotency-Key | 202 runId, phase, leaseId, configurationDigest, effectiveConfiguration |
| GET /v1/runs/{id} | proof | runId, phase, leaseId, configurationDigest |
| POST /v1/runs/{id}/heartbeat | {} | run view |
| POST /v1/runs/{id}/connection | leaseId | runId, leaseId, mode=service-managed, expiresAt |
| POST /v1/runs/{id}/start | leaseId; Idempotency-Key | run view |
| GET /v1/runs/{id}/result | proof | runId, targetCommit, configurationDigest, digest, measurements |
| POST /v1/runs/{id}/complete | leaseId, success; Idempotency-Key | run view |
| POST /v1/runs/{id}/cancel | {}; Idempotency-Key | run view |

Phases: Queued, Preparing, Running, Collecting, Succeeded, Failed, Canceled, Lost. Preparing includes infrastructure setup and is not sufficient to start; connection must succeed first. The service-managed driver performs execution and storage collection. The client waits for Collecting/result availability rather than calling collect while Running.

Retries retain identical bodies and keys. Connection LeaseConflict and result ResultNotSaved (409) are wait conditions; other 4xx errors are terminal for this client. 5xx/429/408 and transport failures receive bounded retries. A 2xx cancellation only accepts intent, not cloud deletion completion.

Public result measurements: requestsPerSecond, meanLatencyMs, p99LatencyMs, maxCpuPercent, maxMemoryMb; one to five entries. Each round can also include a server object with elapsedSeconds, samples, maxCpuPercent, avgCpuPercent, maxMemoryMb and avgMemoryMb (memory values are MiB). Managed runs that require server measurements must have them for every round to publish a result. Earlier results may omit the server object. The CLI exports only these documented fields. No connection address, VM authentication or infrastructure configuration is returned to this client.

Broadcast rounds from updated workloads include an optional `broadcast` object. `serverMessages` counts broadcasts. `serverEstimatedSends` is the existing instrumentation's estimate based on broadcast count and average membership. `clientReceived` counts messages observed by the client during its measurement window. CLI output retains these counts when present. Older results may omit the object.
