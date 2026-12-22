"""Public Linux guest control protocol. No cloud credentials or policy belong here."""

import base64
import gzip
import hashlib
import math
import stat
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import shutil
import tarfile
import tempfile
import time
import urllib.request
import urllib.parse


def validate_request(request):
    required = {"environmentId", "operationId", "epoch", "role", "action", "runId", "leaseId"}
    if not required <= set(request) or set(request) - required - {"runtime", "launch"}:
        raise ValueError("invalid request")
    for key in ("environmentId", "operationId", "runId", "leaseId"):
        if not isinstance(request[key], str) or not re.fullmatch("[0-9a-f]{32}", request[key]):
            raise ValueError("invalid identifier")
    if type(request["epoch"]) is not int or not 1 <= request["epoch"] <= 2**63 - 1:
        raise ValueError("invalid epoch")
    if request["role"] not in ("server", "client") or request["action"] not in ("validate", "bind", "clean", "execute"):
        raise ValueError("invalid operation")
    runtime = request.get("runtime")
    if runtime is not None:
        if set(runtime) != {"version", "url", "sha512"} or not re.fullmatch(r"10\.0\.[0-9]{1,3}", runtime["version"]):
            raise ValueError("invalid runtime")
        if runtime["url"] != f'https://builds.dotnet.microsoft.com/dotnet/aspnetcore/Runtime/{runtime["version"]}/aspnetcore-runtime-{runtime["version"]}-linux-x64.tar.gz' or not re.fullmatch("[0-9a-f]{128}", runtime["sha512"]):
            raise ValueError("invalid runtime source")
    launch = request.get("launch")
    if launch is not None:
        if runtime is None or request["action"] not in ("bind", "execute") or set(launch) != {"artifact", "benchmark", "maximumSeconds"}:
            raise ValueError("invalid launch")
        artifact = launch["artifact"]
        if set(artifact) != {"url", "sha256"} or not re.fullmatch("[0-9a-f]{64}", artifact["sha256"]):
            raise ValueError("invalid artifact")
        url = urllib.parse.urlsplit(artifact["url"])
        if len(artifact["url"]) > 256 or url.scheme != "https" or not url.hostname or not url.hostname.endswith(".blob.core.windows.net") or url.port not in (None, 443) or url.username or url.password or url.query or url.fragment or url.path != "/benchmarks/" + artifact["sha256"] + ".tar.gz":
            raise ValueError("invalid artifact source")
        benchmark = launch["benchmark"]
        if set(benchmark) != {"scenario", "serialization", "protocol", "streams", "channels", "warmupSeconds", "measurementSeconds", "iterations"} or benchmark["scenario"] not in ("unary", "streaminghub", "serverstreaming", "broadcast15fps", "broadcast30fps", "broadcast60fps") or benchmark["serialization"] not in ("messagepack", "memorypack") or benchmark["protocol"] not in ("h2c", "h2", "h3"):
            raise ValueError("unsupported benchmark")
        for key, low, high in (("streams", 1, 256), ("channels", 1, 10000), ("warmupSeconds", 0, 300), ("measurementSeconds", 1, 600), ("iterations", 1, 5)):
            if type(benchmark[key]) is not int or not low <= benchmark[key] <= high:
                raise ValueError("invalid benchmark limits")
        if type(launch["maximumSeconds"]) is not int or not 1 <= launch["maximumSeconds"] <= 1800:
            raise ValueError("invalid execution deadline")
        if benchmark["streams"] * benchmark["channels"] > 10000 or benchmark["iterations"] * (benchmark["warmupSeconds"] + benchmark["measurementSeconds"]) >= launch["maximumSeconds"]:
            raise ValueError("invalid measurement budget")
    if request["action"] == "execute" and launch is None:
        raise ValueError("launch required")


def execute(request, state, ops, save):
    validate_request(request)
    rank = {"validate": 0, "bind": 1, "execute": 2, "clean": 3}
    if state:
        prior = state["request"]
        if (prior["environmentId"], prior["role"]) != (request["environmentId"], request["role"]):
            raise ValueError("wrong machine")
        if request["epoch"] < prior["epoch"] or (request["epoch"] == prior["epoch"] and rank[request["action"]] < rank[prior["action"]]):
            raise ValueError("stale operation")
        if request["epoch"] == prior["epoch"] and request["action"] == prior["action"] and request != prior:
            raise ValueError("conflicting operation")
        if request["epoch"] == prior["epoch"] and (request["runId"], request["leaseId"]) != (prior["runId"], prior["leaseId"]):
            raise ValueError("conflicting lease")
        if request == prior and state.get("report"):
            return state["report"]
        if request["action"] == "bind" and request != prior:
            report = state.get("report", {})
            if not (prior["action"] == "validate" and report.get("networkVerified") or prior["action"] == "clean" and report.get("clean")):
                raise ValueError("unclean session")
        if request["action"] == "execute" and request != prior:
            if prior["action"] != "bind" or not state.get("report", {}).get("sessionReady") or request.get("launch") != prior.get("launch") or request.get("runtime") != prior.get("runtime"):
                raise ValueError("session not prepared")
    elif request["action"] != "validate":
        raise ValueError("inspection required")
    next_state = {"request": request, "cgroup": state.get("cgroup") if state else None}
    save(next_state)
    if request.get("runtime"):
        ops.install_runtime(request["runtime"])
    facts = ops.inspect()
    network = ready = clean = executed = False
    if request["action"] == "validate":
        network = ops.probe(request["role"], request["environmentId"])
    elif request["action"] == "bind":
        if request.get("launch"):
            ops.stage(request["leaseId"], request["role"], request["launch"])
        next_state["cgroup"] = ops.prepare(request["leaseId"])
        ready = True
    elif request["action"] == "execute":
        next_state["cgroup"] = ops.run(request["leaseId"], request["role"], request["launch"])
        executed = True
    else:
        clean = ops.clean(next_state["cgroup"])
        if request.get("runtime"):
            ops.remove_artifact(request["leaseId"])
    report = {"schemaVersion": 1, "request": request, "facts": facts,
              "networkVerified": network, "sessionReady": ready, "clean": clean, "executionSucceeded": executed}
    if executed and request["role"] == "client":
        report["measurements"] = ops.measurements(request["launch"]["benchmark"]["iterations"], request["leaseId"])
    next_state["report"] = report
    save(next_state)
    return report


def parse_measurements(text, iterations, lease=None):
    fields = {"Requests per Second": ("requestsPerSecond", "rps"), "Mean latency": ("meanLatencyMs", "ms"),
              "p99 latency": ("p99LatencyMs", "ms"), "Max CPU Usage": ("maxCpuPercent", "%"),
              "Max Memory Usage": ("maxMemoryMb", "MB")}
    rounds = []
    current = None
    for line in text.splitlines():
        if re.fullmatch(r"Round\s+: \d+", line):
            if int(line.split(":")[1]) != len(rounds):
                raise ValueError("invalid round")
            current = {}
            rounds.append(current)
        elif current is not None and ":" in line:
            label, value = line.split(":", 1)
            if label == "Server measurement" and lease is not None:
                match = re.fullmatch(r" ([0-9a-f]{32}) ([0-9]+\.[0-9]{6}) ([0-9]{1,6})((?: [0-9]+\.[0-9]{4}){4})", value)
                if not match or match[1] != lease or "server" in current:
                    raise ValueError("invalid server measurement")
                elapsed, samples = float(match[2]), int(match[3])
                cpu_max, cpu_avg, memory_max, memory_avg = map(float, match[4].split())
                current["server"] = dict(elapsedSeconds=elapsed, samples=samples, maxCpuPercent=cpu_max,
                                         avgCpuPercent=cpu_avg, maxMemoryMb=memory_max, avgMemoryMb=memory_avg)
                continue
            if label == "Broadcast measurement" and lease is not None:
                match = re.fullmatch(r" ([0-9a-f]{32}) ([0-9]{1,12}) ([0-9]{1,12}) ([0-9]{1,12})", value)
                if not match or match[1] != lease or "broadcast" in current:
                    raise ValueError("invalid broadcast measurement")
                messages, sends, received = map(int, match.groups()[1:])
                if not 0 < messages <= sends or received <= 0:
                    raise ValueError("incomplete broadcast measurement")
                current["broadcast"] = dict(serverMessages=messages, serverEstimatedSends=sends, clientReceived=received)
                continue
            if label == "Server windows" and lease is not None:
                encoded = value.strip()
                server = current.get("server")
                if server is None or "windows" in server or len(encoded) > 840:
                    raise ValueError("invalid server windows")
                packed = base64.b64decode(encoded, validate=True)
                if len(packed) < 18 or len(packed) > 628 or (len(packed) - 8) % 10:
                    raise ValueError("invalid server windows")
                server["windows"] = encoded
                continue
            if label.strip() not in fields:
                continue
            key, unit = fields[label.strip()]
            match = re.fullmatch(r" ([0-9]+(?:\.[0-9]+)?) " + re.escape(unit), value)
            if not match or key in current:
                raise ValueError("invalid metric")
            number = float(match[1])
            if not math.isfinite(number) or not 0 <= number <= 1e12:
                raise ValueError("invalid metric")
            current[key] = number
    if len(rounds) != iterations or not 1 <= iterations <= 5 or any(not {key for key, _ in fields.values()} <= item.keys() for item in rounds):
        raise ValueError("incomplete results")
    return rounds


class LinuxOperations:
    unit = "benchmark-workload.service"
    workspace = Path("/run/benchmark-workload")
    runtime_path = None
    cache = Path("/var/cache/benchmark-guest")
    artifacts = Path("/opt/benchmark-artifacts")

    @staticmethod
    def unpack(archive, destination):
        # Bound decompression and metadata reads before tarfile parses extended headers.
        with tempfile.TemporaryFile() as raw:
            with gzip.open(archive, "rb") as compressed:
                length = 0
                while chunk := compressed.read(1024 * 1024):
                    length += len(chunk)
                    if length > 1024**3 + 20 * 1024**2:
                        raise ValueError("archive too large")
                    raw.write(chunk)
            raw.seek(0)
            class BoundedReader:
                def read(self, size):
                    if size < 0 or size > 1024 * 1024:
                        raise ValueError("archive too large")
                    return raw.read(size)

                def seek(self, *args):
                    return raw.seek(*args)

                def tell(self):
                    return raw.tell()

            with tarfile.open(fileobj=BoundedReader(), mode="r:") as source:
                LinuxOperations.extract(source, destination)

    @staticmethod
    def extract(source, destination):
        seen = set()
        total = 0
        for item in source:
            total += item.size
            if len(seen) >= 20000 or total > 1024**3:
                raise ValueError("archive too large")
            target = (destination / item.name).resolve()
            if (target != destination and destination not in target.parents) or target in seen or item.issparse() or not (item.isfile() or item.isdir()):
                raise ValueError("unsafe archive member")
            seen.add(target)
            if item.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(item) as input_file, target.open("xb") as output:
                    shutil.copyfileobj(input_file, output)
                target.chmod(0o755 if item.mode & 0o111 else 0o644)

    def archive(self, url, digest, algorithm):
        self.cache.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self.cache / (digest + ".tar.gz")
        if not path.exists():
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *args, **kwargs):
                    raise ValueError("redirect rejected")
            temporary = path.with_suffix(".partial")
            try:
                with urllib.request.build_opener(NoRedirect).open(url, timeout=45) as response, temporary.open("xb") as output:
                    count = 0
                    while chunk := response.read(1024 * 1024):
                        count += len(chunk)
                        if count > 256 * 1024**2:
                            raise ValueError("download too large")
                        output.write(chunk)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        if path.is_symlink() or path.stat().st_size > 256 * 1024**2:
            raise ValueError("unsafe archive")
        with path.open("rb") as stream:
            actual = hashlib.file_digest(stream, algorithm).hexdigest()
        if actual != digest:
            raise ValueError("archive digest mismatch")
        return path

    def install_runtime(self, runtime):
        destination = Path("/opt/benchmark-runtime") / runtime["sha512"]
        if not destination.exists():
            if shutil.which("cloud-init"):
                self.wait_for_cloud_init()
            archive = self.archive(runtime["url"], runtime["sha512"], "sha512")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
                root = Path(staging)
                self.unpack(archive, root)
                versions = self.command(str(root / "dotnet"), "--list-runtimes").stdout
                for name in ("Microsoft.NETCore.App", "Microsoft.AspNetCore.App"):
                    if not any(line.startswith(name + " " + runtime["version"] + " [") for line in versions.splitlines()):
                        raise ValueError("runtime version mismatch")
                root.chmod(0o755)
                root.rename(destination)
        self.runtime_path = destination / "dotnet"

    def wait_for_cloud_init(self):
        # First-boot package installation can take minutes on a slow mirror.
        result = self.command("cloud-init", "status", "--wait", check=False, timeout=420)
        # Exit code 2 means that cloud-init finished and only recorded recoverable warnings.
        if result.returncode not in (0, 2):
            raise ValueError(f"cloud-init exited {result.returncode}")

    def stage(self, lease, role, launch):
        self.artifacts.mkdir(parents=True, exist_ok=True, mode=0o755)
        destination = self.artifacts / lease
        digest = launch["artifact"]["sha256"]
        if destination.exists():
            if (destination / ".digest").read_text() != digest:
                raise ValueError("artifact conflict")
            return
        archive = self.archive(launch["artifact"]["url"], digest, "sha256")
        with tempfile.TemporaryDirectory(dir=self.artifacts) as staging:
            root = Path(staging)
            self.unpack(archive, root)
            entry = "PerformanceTest." + role.capitalize() + ".dll"
            if not (root / entry).is_file():
                raise ValueError("entry point missing")
            (root / ".digest").write_text(digest)
            root.chmod(0o755)
            root.rename(destination)

    def remove_artifact(self, lease):
        destination = self.artifacts / lease
        if destination.is_symlink():
            raise ValueError("unsafe artifact directory")
        if destination.exists():
            shutil.rmtree(destination)

    def run(self, lease, role, launch):
        destination = self.artifacts / lease
        if (destination / ".digest").read_text() != launch["artifact"]["sha256"] or not self.runtime_path:
            raise ValueError("artifact not prepared")
        intent = destination / ".started"
        # An uncertain launch must not execute the workload a second time.
        with intent.open("x") as stream:
            stream.write(lease)
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(destination, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        self.clean(None)
        benchmark = launch["benchmark"]
        arguments = [str(self.runtime_path), str(destination / ("PerformanceTest." + role.capitalize() + ".dll"))]
        protocol = benchmark["protocol"]
        scheme = "http" if protocol == "h2c" else "https"
        endpoint = f"{scheme}://10.42.0.4:5000"
        if role == "server":
            arguments += ["--protocol", protocol, "--serialization", benchmark["serialization"]]
        else:
            deadline = time.monotonic() + 60
            while True:
                try:
                    with socket.create_connection(("10.42.0.4", 5000), timeout=1):
                        break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("server unavailable")
                    time.sleep(0.2)
            arguments += ["--scenario", benchmark["scenario"], "--url", endpoint,
                          "--protocol", protocol, "--serialization", benchmark["serialization"],
                          "--warmup", str(benchmark["warmupSeconds"]), "--duration", str(benchmark["measurementSeconds"]),
                          "--streams", str(benchmark["streams"]), "--channels", str(benchmark["channels"]),
                          "--rounds", str(benchmark["iterations"])]
            arguments += ["--report", "/run/benchmark-workload/result.txt"]
        group = self.prepare(lease, arguments, launch["maximumSeconds"] + 30)
        if role == "client":
            deadline = time.monotonic() + launch["maximumSeconds"]
            while time.monotonic() < deadline:
                values = self.command("systemctl", "show", self.unit, "--property=ActiveState,Result,ExecMainStatus").stdout
                props = dict(line.split("=", 1) for line in values.splitlines() if "=" in line)
                if props.get("ActiveState") == "active" and props.get("Result") == "success" and props.get("ExecMainStatus") == "0":
                    substate = self.command("systemctl", "show", self.unit, "--property=SubState", "--value").stdout.strip()
                    if substate == "exited":
                        return group
                if props.get("ActiveState") in ("failed", "inactive"):
                    raise ValueError("benchmark failed")
                time.sleep(0.2)
            raise TimeoutError("benchmark deadline")
        return group

    def measurements(self, iterations, lease):
        descriptor = os.open(self.workspace / "result.txt", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("invalid result file")
            data = source.read(65537)
        if len(data) > 65536:
            raise ValueError("result too large")
        return parse_measurements(data.decode("utf-8"), iterations, lease)

    @staticmethod
    def command(*args, check=True, timeout=45):
        return subprocess.run(args, check=check, capture_output=True, text=True, timeout=timeout, env={**os.environ, "LC_ALL": "C"})

    @staticmethod
    def accelerated_networking(devices=Path("/sys/class/net")):
        # The vendor ID cannot be used because MANA and the synthetic adapters are both Microsoft devices.
        return any((device / "device/driver").resolve().name in ("mana", "mlx4_core", "mlx5_core")
                   for device in devices.iterdir() if (device / "device/driver").exists())

    def inspect(self):
        rows = json.loads(self.command("lscpu", "--json").stdout)["lscpu"]
        cpu = {x["field"].rstrip(":"): x["data"] for x in rows}
        os_info = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
        memory = int(re.search(r"^MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1]) // 1024
        runtimes = [" ".join(line.split()[:2]) for line in self.command(str(self.runtime_path or "dotnet"), "--list-runtimes").stdout.splitlines()]
        return {"cpuModel": cpu["Model name"], "cpuFamily": cpu["CPU family"], "cpuModelNumber": cpu["Model"],
                "cpuStepping": cpu["Stepping"], "logicalProcessors": int(cpu["CPU(s)"]), "memoryMiB": memory,
                "architecture": platform.machine(), "os": os_info["ID"].strip('"'), "osVersion": os_info["VERSION_ID"].strip('"'),
                "kernel": platform.release(), "runtimes": runtimes,
                "acceleratedNetworking": self.accelerated_networking()}

    def probe(self, role, environment):
        token = environment.encode("ascii")
        # The two VMs finish cloud-init and the runtime installation at different times.
        deadline = time.monotonic() + 300
        if role == "server":
            with socket.socket() as listener:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind(("10.42.0.4", 5000))
                listener.listen(1)
                listener.settimeout(300)
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(5)
                    data = connection.makefile("rb").read(len(token))
                    if data != token:
                        raise ValueError("probe mismatch")
                    connection.sendall(token)
            return True
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("10.42.0.4", 5000), timeout=5) as connection:
                    connection.sendall(token)
                    if connection.makefile("rb").read(len(token)) != token:
                        raise ValueError("probe mismatch")
                    return True
            except (OSError, TimeoutError):
                time.sleep(1)
        raise TimeoutError("peer unavailable")

    def properties(self):
        result = self.command("systemctl", "show", self.unit, "--property=LoadState,ActiveState,ControlGroup,Description,DynamicUser,NoNewPrivileges,KillMode", check=False)
        if result.returncode not in (0, 1, 4):
            raise ValueError("unit status unavailable")
        return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)

    def prepare(self, lease, arguments=None, maximum_seconds=1800):
        props = self.properties()
        description = "Benchmark session " + lease
        if props.get("LoadState") == "not-found":
            if self.workspace.exists() or self.workspace.is_symlink():
                raise ValueError("workspace remains")
            self.command("systemd-run", "--unit=" + self.unit, "--description=" + description,
                         "--property=Type=exec", "--property=RemainAfterExit=yes",
                         "--property=RuntimeMaxSec=" + str(maximum_seconds),
                         "--setenv=DOTNET_ROLL_FORWARD=Disable", "--setenv=DOTNET_CLI_TELEMETRY_OPTOUT=1",
                         "--setenv=DOTNET_EnableDiagnostics=0",
                         # .NET TLS resolves the per-user certificate store even for the bundled certificate.
                         "--setenv=HOME=/run/benchmark-workload",
                         "--setenv=BENCHMARK_MEASUREMENT_ID=" + lease,
                         "--property=DynamicUser=yes", "--property=RuntimeDirectory=benchmark-workload",
                         "--property=RuntimeDirectoryMode=0700", "--property=RuntimeDirectoryPreserve=no",
                         "--property=WorkingDirectory=/run/benchmark-workload", "--property=NoNewPrivileges=yes",
                         "--property=ProtectSystem=strict", "--property=ProtectHome=yes", "--property=PrivateTmp=yes",
                         "--property=PrivateDevices=yes", "--property=ProtectControlGroups=yes",
                         "--property=ProtectKernelTunables=yes", "--property=ProtectKernelModules=yes",
                         "--property=RestrictNamespaces=yes", "--property=RestrictSUIDSGID=yes",
                         "--property=CapabilityBoundingSet=", "--property=InaccessiblePaths=/run/dbus /run/systemd/private /run/user",
                         "--property=KillMode=control-group", "--property=TimeoutStopSec=20",
                         "--property=Restart=no", "--property=Delegate=no", "--",
                         *(arguments or ["/usr/bin/sleep", "infinity"]))
            props = self.properties()
        if props.get("Description") != description or props.get("ActiveState") != "active" or props.get("DynamicUser") != "yes" \
                or props.get("NoNewPrivileges") != "yes" or props.get("KillMode") != "control-group" or not props.get("ControlGroup"):
            raise ValueError("session not isolated")
        return props["ControlGroup"]

    def clean(self, cgroup):
        props = self.properties()
        cgroup = cgroup or props.get("ControlGroup")
        if props.get("LoadState") != "not-found":
            self.command("systemctl", "stop", self.unit)
        props = self.properties()
        if props.get("LoadState") != "not-found" and props.get("ActiveState") not in ("inactive", "failed"):
            raise ValueError("session still active")
        if self.workspace.exists() or self.workspace.is_symlink():
            raise ValueError("workspace remains")
        if cgroup:
            root = Path("/sys/fs/cgroup")
            group = (root / cgroup.lstrip("/")).resolve()
            if group == root or root not in group.parents:
                raise ValueError("invalid cgroup")
            if group.exists() and "populated 0" not in (group / "cgroup.events").read_text().splitlines():
                raise ValueError("processes remain")
        return True


def main():
    import fcntl
    if os.geteuid() != 0 or len(sys.argv) != 2 or len(sys.argv[1]) > 8192:
        raise ValueError("invalid invocation")
    request = json.loads(base64.b64decode(sys.argv[1], validate=True))
    validate_request(request)
    root = Path("/var/lib/benchmark-guest")
    root.mkdir(mode=0o700, exist_ok=True)
    metadata = root.lstat()
    if root.is_symlink() or metadata.st_uid != 0 or metadata.st_mode & 0o077:
        raise ValueError("unsafe control directory")
    lock = os.open(root / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "w"):
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = root / "state.json"
        state = json.loads(path.read_text()) if path.exists() else None

        def save(value):
            temporary = root / "state.tmp"
            with open(temporary, "w", encoding="utf-8") as stream:
                json.dump(value, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

        result = execute(request, state, LinuxOperations(), save)
        print(encode_report(result))


def describe_error(error):
    # Only fixed text leaves the VM. Command output, paths and URLs can contain values that do not belong in a report.
    if isinstance(error, subprocess.CalledProcessError):
        return f"{Path(str(error.cmd[0])).name} exited {error.returncode}"
    if isinstance(error, subprocess.TimeoutExpired):
        return f"{Path(str(error.cmd[0])).name} timed out"
    text = str(error)
    if type(error) in (ValueError, TimeoutError) and re.fullmatch(r"[a-z][a-z0-9 -]{0,99}", text):
        return text
    return type(error).__name__


def encode_report(result):
    output = json.dumps(result, separators=(",", ":"))
    if len(output) > 3500:
        output = "G1:" + base64.b64encode(gzip.compress(output.encode(), mtime=0)).decode("ascii")
    if len(output) > 4096:
        raise ValueError("report too large")
    return output


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("GuestOperationFailed: " + describe_error(error), file=sys.stderr)
        sys.exit(1)
