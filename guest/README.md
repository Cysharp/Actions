# Linux guest helper

`benchmark_guest.py` implements inspection, session preparation, and cleanup for Ubuntu 24.04 with systemd and cgroup v2. Python 3 and .NET 10 must already be installed. It does not install a runtime or execute benchmark artifacts.

The trusted controller invokes it as root with one base64-encoded JSON argument. The request contains `environmentId`, `operationId`, `epoch`, `role`, `action`, `runId`, and `leaseId`. Identifiers are 32 lowercase hexadecimal characters. Actions are `validate`, `bind`, and `clean`; roles are `server` and `client`. Output is a bounded JSON report. Approval settings and credentials do not belong in this helper.

The root-owned journal in `/var/lib/benchmark-guest` fences stale operations. Preparation creates an idle `benchmark-workload.service` with DynamicUser and a private runtime directory. Cleanup stops the unit's cgroup and checks that its runtime directory and processes are gone. Artifact delivery and execution within that session are separate work.

## Local checks

Protocol tests work without Linux:

```powershell
python -m unittest discover -s guest -p test_benchmark_guest.py -v
```

With Docker Desktop using Linux containers and cgroup v2:

```powershell
./guest/verify-docker.ps1
```

The script builds an Ubuntu 24.04/.NET 10 test image, boots systemd as PID 1, runs protocol and real-systemd tests, and removes its container in `finally`. The image remains for subsequent runs. Package versions in this developer image follow the base image and Ubuntu repositories; it is not a production image or a performance baseline.

The disposable test container uses `--privileged` and a private cgroup namespace so systemd can create service namespaces and cgroups. Run it only on a development Docker engine. No host directories, host cgroup hierarchy, or Docker socket are mounted. It runs only this repository's trusted tests, not downloaded benchmark artifacts.

Tests cover real CPU/OS/runtime inspection, duplicate preparation, conflicting leases, stale workspaces, stopping an additional process in the session cgroup, cleanup and reuse, and the TCP probe over container loopback. They do not verify a cloud VM pair, network throughput, cloud permissions, or the cloud command agent. The kernel, CPU, memory, and NIC reflect Docker's Linux host.
