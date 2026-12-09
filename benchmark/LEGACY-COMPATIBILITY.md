# Legacy benchmark compatibility (v2 trial)

The reviewed source revision is recorded in `legacy-inventory.json`. The inventory covers 22 YAML files, 126 execution matrix rows, and one loader with six branches.

This is an opt-in trial with a new baseline, not a drop-in replacement for ADE. Existing MagicOnion triggers and ADE workflows remain unchanged. No workflow has been dispatched by this change.

## Measurement mapping

| Legacy field | v2 mapping / difference |
| --- | --- |
| CI | Unary and StreamingHub become separate requests; no shared server process or ordering guarantee. |
| streams / channels / serialization / region | Preserved in generated configurations. |
| omitted warmup / duration | Explicitly 10 s / 10 s, from the existing client defaults. The original v2 sample uses 30 s / 60 s. |
| rounds | Three iterations for the supported CI suites. |
| timeout 10 min | maxRunMinutes 10 (service execution limit); workflow wait timeout remains separate. |
| expire-min, reuse, reuse_runid, benchmarkName suffix | Not converted into RG names. Allocation/reuse/idle/delete deadlines belong to the service. |
| dotnet-version 10.0 | Pinned .NET 10.0.15; new VM/image/runtime baseline. |
| validate true | Legacy switch requires a Datadog API key in the workload. The managed guest leaves it disabled. The sender will validate its own Datadog configuration. Explicit baseline acknowledgement required. |
| tags / Datadog | Managed v2 exports measured timestamps and configuration tags through the management service. The optional `target-branch` workflow input carries the target branch label (default `HEAD` for a detached SHA). The managed service uses the old Linux legend concatenation, for example `messagepack-h2c-linux70x1`. The protocol is preserved in the legend for each trial configuration. Live dashboard parity remains to be checked. |
| server metrics | Updated workload and guest collect max/average CPU and memory for each round. Updated workloads also record approximately 10-second windows and the trailing partial window. |
| h2 / h3 | TLS on TCP 5000 for h2 and QUIC on UDP 5000 for h3. The client requires HTTP/3 for h3. Both use the benchmark application’s bundled TLS certificate on the private pair network. |
| ServerStreaming / Broadcast | Maps to ServerStreaming and Broadcast at 15/30/60 FPS. Broadcast RPS measures client receives per second. The workload does not capture per-message latency. |
| UseNuGetClient / UseNuGetServer | Maps the exact 6.1.4 selector for one role to a distinct build and publication. The other role uses the same source revision. Each manual suite must use one build variant. |
| custom scripts / packages / options | Not executed or silently ignored. |

## Complete suite inventory

A suite with any unsupported row is rejected as a whole. Nineteen suites fit the single-request planning limit of 16 configurations. Two scheduled suites are split. Across the inventory, 196 distinct public configurations represent supported rows. Individual row options and build arguments are in `legacy-inventory.json`.

| Source YAML | Matrix rows | Trial paths | Status |
| --- | ---: | ---: | --- |
| issue | 4 | 8 | Trial only; acknowledge baseline differences |
| schedule | 6 branches | 97 | Opt-in v2 schedule, eight shards |
| schedule_broadcast_memorypack | 6 | 6 | Trial only; acknowledge baseline differences |
| schedule_broadcast_messagepack | 6 | 6 | Trial only; acknowledge baseline differences |
| schedule_memorypack | 15 | 30 | Scheduled in shards of 16 and 14 |
| schedule_messagepack | 15 | 30 | Scheduled in shards of 16 and 14 |
| schedule_serverstreaming | 15 | 15 | Trial only; acknowledge baseline differences |
| workflow_dispatch_broadcast | 9 | 9 | Trial only; acknowledge baseline differences |
| workflow_dispatch_memorypack_h2 | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_memorypack_h2c | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_memorypack_h3 | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_messagepack_h2 | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_messagepack_h2_nugetclient | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_messagepack_h2_nugetserver | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_messagepack_h2c | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_messagepack_h2c_eastus | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_messagepack_h2c_nugetclient | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_messagepack_h2c_nugetserver | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_messagepack_h2c_serverstreaming | 4 | 4 | Trial only; acknowledge baseline differences |
| workflow_dispatch_messagepack_h3 | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_messagepack_h3_nugetclient | 4 | 8 | Trial only; acknowledge baseline differences |
| workflow_dispatch_messagepack_h3_nugetserver | 4 | 8 | Trial only; acknowledge baseline differences |

## Actions connection

Use `benchmark-manual-v2.yaml` on Actions main with the existing `BENCHMARK_V2_ENABLED` gate. Set exact target/configuration commits and choose a supported `legacy-suite` with at most 16 configurations. Set `accept-baseline-change=true` after reviewing the differences above. An empty suite retains the explicit configuration-paths mode. Selecting a suite replaces configuration-paths.

The planner, publisher, and execution adapter resolve `benchmark/configs/legacy/<id>.json` from the reviewed inventory and its `configurationBase` in the pinned Actions configuration commit. These paths identify generated configurations and keep their existing IDs and digests. Editing a standalone preset does not change the legacy base. The benchmark build uses its own target commit. Pin a control revision that supports inventory-backed configurations when selecting this format.

The plan job has contents:read only. Trusted, SHA-pinned control code checks both github.actor and github.triggering_actor through the existing benchmark-runnable action before build/publish/execute. The configured publisher/execution environments and OIDC gates remain in place.

MagicOnion calls `benchmark-schedule-v2.yaml` by full SHA and separately pins the control checkout and public configuration checkout. The workflow uses the event's `github.sha` as the exact source revision for each of the six existing `main` branches. If the reviewed loader or a child YAML changes at that revision, regenerate and review the inventory, then update the configuration SHA. A mismatch blocks the entire plan before publishing.

The scheduled workflow checks both `BENCHMARK_V2_ENABLED` and `BENCHMARK_V2_SCHEDULE_ENABLED`. Protect the MagicOnion `benchmark-execution` and `benchmark-scheduled-publisher` environments before enabling it. A run builds and publishes each of the three required variants once, then executes all eight shards. Use a full workflow rerun if artifact transfer fails; artifact names include the run attempt.

Plan summary lists public paths; final summary lists plan/publication/execution outcomes. The CLI already logs phase changes on stderr and publishes only sanitized result JSON. No PR/issue comments or reactions are sent by this trial workflow. The old progress-comment action and old workflows are unchanged.

## Local verification

Python 3.11+ and PyYAML (tested with 6.0) are needed for inventory/tests only. Runtime suite planning uses the standard library. Build the trusted existing CysharpActions CLI, then:

```powershell
python benchmark/tools/legacy_inventory.py --source C:/github/cysharp/MagicOnion
python benchmark/tools/verify_legacy_matrix.py --source C:/github/cysharp/MagicOnion --cli src/CysharpActions/bin/Release/net9.0/CysharpActions.dll
python -m unittest discover -s benchmark/tools -p test_compatibility.py
seiton .github/workflows/benchmark-manual-v2.yaml
```

`legacy_inventory.py --write` refreshes the reviewed inventory locally. Without `--write`, drift fails. The CLI parity check invokes the old parser and compares all 126 expanded rows and all six loader entries. Review inventory changes before selecting them in v2.

Azure/OIDC/real job transfer and actual VM performance equivalence are not established by local simulation. Production catalog approval is still required for every environment selection.
