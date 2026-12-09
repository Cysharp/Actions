"""Run the existing benchmark pair in disposable systemd containers."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

root = Path(__file__).resolve().parent


def docker(*arguments, timeout=120):
    return subprocess.run(["docker", *arguments], check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout).stdout.strip()


def save_result(directory, result):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (result["runId"] + ".json")
    data = json.dumps(result, sort_keys=True, separators=(",", ":"))
    if path.exists():
        if path.read_text(encoding="utf-8") != data:
            raise ValueError("result conflict")
        return
    temporary = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        # The harness is the only writer for its random run ID.
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv=()):
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository-package", type=Path, default=root / ".work")
    parser.add_argument("--expanded", action="store_true",
                        help="Exercise high connection counts and TLS/QUIC comparison cases.")
    parser.add_argument("--client-package", type=Path)
    parser.add_argument("--server-package", type=Path)
    options = parser.parse_args(argv)
    if (options.client_package is None) != (options.server_package is None):
        parser.error("provide both comparison packages")
    if options.expanded and options.client_package is None:
        parser.error("expanded checks require comparison packages")
    pin = json.loads((root / "runtime.json").read_text())
    from artifact_manifest import load
    manifest = load(options.repository_package, pin)
    cases = [(protocol, "unary", "messagepack", manifest) for protocol in ("h2c", "h2", "h3")]
    comparisons = []
    if options.client_package:
        for role, package in (("client", options.client_package), ("server", options.server_package)):
            comparison = load(package, pin)
            if comparison["targetCommit"] != manifest["targetCommit"]:
                raise ValueError("comparison must use the same source commit")
            comparisons.append((package, comparison))

        cases = [("h2c", scenario, "messagepack", manifest) for scenario in
                 ("serverstreaming", "broadcast15fps", "broadcast30fps", "broadcast60fps", "unary", "streaminghub")]
        cases.append(("h3", "broadcast30fps", "memorypack", manifest))
        for _, comparison in comparisons:
            cases.extend(("h2c", scenario, "messagepack", comparison) for scenario in ("unary", "streaminghub"))
    if options.expanded:
        cases = [("h2c", "broadcast15fps", "messagepack", manifest)]
        for _, comparison in comparisons:
            cases.extend((protocol, scenario, "messagepack", comparison)
                         for protocol in ("h2", "h3") for scenario in ("unary", "streaminghub"))
    roles = ("server", "client")
    docker("build", "-f", str(root / "Dockerfile.workload"), "-t", "benchmark-workload-test:local", str(root), timeout=300)
    name = "benchmark-workload-" + uuid.uuid4().hex
    containers = {role: name + "-" + role for role in roles}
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
        for package, comparison in [(options.repository_package, manifest), *comparisons]:
            for role in roles:
                archive = comparison[role]["sha256"] + ".tar.gz"
                docker("cp", str(package / "cache" / archive),
                       containers[role] + ":/var/cache/benchmark-guest/" + archive)
        environment = uuid.uuid4().hex
        for iteration, (protocol, scenario, serialization, package) in enumerate(cases):
            label = f"{protocol}/{scenario}/{serialization}"
            if package is not manifest:
                label += "/" + ("nuget-client" if package is comparisons[0][1] else "nuget-server")
            print("running " + label, flush=True)
            duration = 5 if iteration == 0 and not comparisons else (10 if comparisons else 12)
            iterations = 1 if comparisons else 2
            channels = 10000 if options.expanded and scenario.startswith("broadcast") else 1
            warmup = 15 if channels == 10000 else 1
            lease, run = uuid.uuid4().hex, uuid.uuid4().hex
            epoch = iteration * 2 + 1
            for action in (("validate", "bind", "execute", "clean") if iteration == 0 else ("bind", "execute", "clean")):
                operation = uuid.uuid4().hex
                def invoke(role):
                    request = dict(environmentId=environment, operationId=operation, epoch=epoch + (action == "clean"),
                                   role=role, action=action, runId=run, leaseId=lease, runtime=pin)
                    if action in ("bind", "execute"):
                        request["launch"] = dict(artifact=package[role], maximumSeconds=120 if channels == 10000 else 60,
                            benchmark=dict(scenario=scenario, serialization=serialization, protocol=protocol,
                                           streams=1, channels=channels, warmupSeconds=warmup, measurementSeconds=duration, iterations=iterations))
                    encoded = base64.b64encode(json.dumps(request).encode()).decode()
                    raw = docker("exec", containers[role], "python3", "/opt/benchmark-guest/benchmark_guest.py", encoded, timeout=210)
                    def decode_report(raw):
                        if raw.startswith("G1:"):
                            import gzip
                            return json.loads(gzip.decompress(base64.b64decode(raw[3:])))
                        return json.loads(raw)
                    result = decode_report(raw)
                    key = {"validate": "networkVerified", "bind": "sessionReady", "execute": "executionSucceeded", "clean": "clean"}[action]
                    assert result[key] is True, (role, action, result)
                    assert "Microsoft.NETCore.App " + pin["version"] in result["facts"]["runtimes"]
                    # A repeated operation must return the journaled result.
                    repeat = decode_report(docker("exec", containers[role], "python3", "/opt/benchmark-guest/benchmark_guest.py", encoded, timeout=210))
                    assert repeat == result
                    return role, result
                with ThreadPoolExecutor(max_workers=2) as executor:
                    reports = dict(executor.map(invoke, roles))
                if action == "execute":
                    rounds = reports["client"]["measurements"]
                    assert len(rounds) == iterations and all(
                        row["requestsPerSecond"] > 0 and row["server"]["samples"] >= 2 and row["server"]["maxMemoryMb"] > 0
                        and len(base64.b64decode(row["server"]["windows"])) in ((18, 28) if comparisons else ((18,) if duration == 5 else (28,)))
                        and row["server"]["elapsedSeconds"] >= duration * .95
                        for row in rounds
                    ), rounds
                    if scenario.startswith("broadcast") and options.expanded:
                        for row in rounds:
                            counts = row["broadcast"]
                            assert counts["serverMessages"] > 0 and counts["serverEstimatedSends"] >= counts["serverMessages"]
                            assert counts["clientReceived"] > 0
                            print(f"channels={channels}, broadcast={counts}", flush=True)
                    result = dict(schemaVersion=1, runId=run, environmentId=environment, leaseId=lease,
                        targetCommit=package["targetCommit"], artifacts=dict(targetCommit=package["targetCommit"], server=package["server"], client=package["client"]),
                        measurements=reports["client"]["measurements"])
                    save_result(root / ".work" / "results", result)
                    save_result(root / ".work" / "results", result)
                    print("result saved: " + run + ".json", flush=True)
                print(f"{label}: {action} passed", flush=True)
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
    main(sys.argv[1:])