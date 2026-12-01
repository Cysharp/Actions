"""Run the existing benchmark pair in disposable systemd containers."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import time
import uuid

root = Path(__file__).resolve().parent


def docker(*arguments, timeout=120):
    return subprocess.run(["docker", *arguments], check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout).stdout.strip()


def main():
    pin = json.loads((root / "runtime.json").read_text())
    cache = root / ".work" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    artifacts = {}
    for role in ("server", "client"):
        source = root / ".work" / role
        archive = root / ".work" / (role + ".tar.gz")
        with tarfile.open(archive, "w:gz") as output:
            for path in sorted(source.rglob("*")):
                if path.is_file():
                    if path.is_symlink():
                        raise ValueError("linked build output")
                    output.add(path, arcname=path.relative_to(source).as_posix())
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        destination = cache / (digest + ".tar.gz")
        destination.write_bytes(archive.read_bytes())
        artifacts[role] = {"url": "https://localtest.blob.core.windows.net/benchmarks/" + digest + ".tar.gz", "sha256": digest}
    docker("build", "-f", str(root / "Dockerfile.workload"), "-t", "benchmark-workload-test:local", str(root), timeout=300)
    name = "benchmark-workload-" + uuid.uuid4().hex
    containers = {role: name + "-" + role for role in artifacts}
    network_created = False
    created = []
    try:
        network_created = True
        docker("network", "create", "--internal", "--subnet", "10.42.0.0/24", "--label", "cysharp.local-test=benchmark-workload", name)
        for role, address in (("server", "10.42.0.4"), ("client", "10.42.0.5")):
            created.append(containers[role])
            docker("run", "-d", "--name", containers[role], "--label", "cysharp.local-test=benchmark-workload",
                   "--network", name, "--ip", address, "--privileged", "--cgroupns=private", "--tmpfs", "/run",
                   "--tmpfs", "/run/lock", "benchmark-workload-test:local")
        for container in created:
            for _ in range(100):
                value = subprocess.run(["docker", "exec", container, "systemctl", "is-system-running"], capture_output=True, text=True, timeout=10)
                if value.stdout.strip() in ("running", "degraded"):
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("systemd startup timed out")
        environment = uuid.uuid4().hex
        for iteration in range(2):
            lease, run = uuid.uuid4().hex, uuid.uuid4().hex
            epoch = iteration * 2 + 1
            for action in (("validate", "bind", "execute", "clean") if iteration == 0 else ("bind", "execute", "clean")):
                operation = uuid.uuid4().hex
                def invoke(role):
                    request = dict(environmentId=environment, operationId=operation, epoch=epoch + (action == "clean"),
                                   role=role, action=action, runId=run, leaseId=lease, runtime=pin)
                    if action in ("bind", "execute"):
                        request["launch"] = dict(artifact=artifacts[role], maximumSeconds=60,
                            benchmark=dict(scenario="unary", serialization="messagepack", protocol="h2c",
                                           streams=1, channels=1, warmupSeconds=1, measurementSeconds=1, iterations=1))
                    encoded = base64.b64encode(json.dumps(request).encode()).decode()
                    result = json.loads(docker("exec", containers[role], "python3", "/opt/benchmark-guest/benchmark_guest.py", encoded))
                    key = {"validate": "networkVerified", "bind": "sessionReady", "execute": "executionSucceeded", "clean": "clean"}[action]
                    assert result[key] is True, (role, action, result)
                    assert "Microsoft.NETCore.App " + pin["version"] in result["facts"]["runtimes"]
                    # A repeated operation must return the journaled result.
                    repeat = json.loads(docker("exec", containers[role], "python3", "/opt/benchmark-guest/benchmark_guest.py", encoded))
                    assert repeat == result
                    return role
                with ThreadPoolExecutor(max_workers=2) as executor:
                    list(executor.map(invoke, artifacts))
                print(f"run {iteration + 1}: {action} passed", flush=True)
    except BaseException:
        for container in created:
            try:
                result = subprocess.run(["docker", "exec", container, "journalctl", "-u", "benchmark-workload.service", "--no-pager", "-n", "40"], capture_output=True, text=True, timeout=10)
                print(container, result.stdout, file=sys.stderr)
            except (OSError, subprocess.SubprocessError):
                print(container, "diagnostics unavailable", file=sys.stderr)
        raise
    finally:
        failures = []
        for container in created:
            try:
                docker("rm", "-f", container)
            except Exception as error:
                failures.append(str(error))
        if network_created:
            try:
                docker("network", "rm", name)
            except Exception as error:
                failures.append(str(error))
        if failures:
            raise RuntimeError("Docker cleanup failed: " + "; ".join(failures))


if __name__ == "__main__":
    main()
