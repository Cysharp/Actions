"""Public Linux guest control protocol. No cloud credentials or policy belong here."""

import base64
import glob
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import time


def validate_request(request):
    if set(request) != {"environmentId", "operationId", "epoch", "role", "action", "runId", "leaseId"}:
        raise ValueError("invalid request")
    for key in ("environmentId", "operationId", "runId", "leaseId"):
        if not isinstance(request[key], str) or not re.fullmatch("[0-9a-f]{32}", request[key]):
            raise ValueError("invalid identifier")
    if type(request["epoch"]) is not int or not 1 <= request["epoch"] <= 2**63 - 1:
        raise ValueError("invalid epoch")
    if request["role"] not in ("server", "client") or request["action"] not in ("validate", "bind", "clean"):
        raise ValueError("invalid operation")


def execute(request, state, ops, save):
    validate_request(request)
    rank = {"validate": 0, "bind": 1, "clean": 2}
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
    elif request["action"] != "validate":
        raise ValueError("inspection required")
    next_state = {"request": request, "cgroup": state.get("cgroup") if state else None}
    save(next_state)
    facts = ops.inspect()
    network = ready = clean = False
    if request["action"] == "validate":
        network = ops.probe(request["role"], request["environmentId"])
    elif request["action"] == "bind":
        next_state["cgroup"] = ops.prepare(request["leaseId"])
        ready = True
    else:
        clean = ops.clean(next_state["cgroup"])
    report = {"schemaVersion": 1, "request": request, "facts": facts,
              "networkVerified": network, "sessionReady": ready, "clean": clean}
    next_state["report"] = report
    save(next_state)
    return report


class LinuxOperations:
    unit = "benchmark-workload.service"
    workspace = Path("/run/benchmark-workload")

    @staticmethod
    def command(*args, check=True):
        return subprocess.run(args, check=check, capture_output=True, text=True, timeout=45, env={**os.environ, "LC_ALL": "C"})

    def inspect(self):
        rows = json.loads(self.command("lscpu", "--json").stdout)["lscpu"]
        cpu = {x["field"].rstrip(":"): x["data"] for x in rows}
        os_info = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
        memory = int(re.search(r"^MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1]) // 1024
        runtimes = [" ".join(line.split()[:2]) for line in self.command("dotnet", "--list-runtimes").stdout.splitlines()]
        return {"cpuModel": cpu["Model name"], "cpuFamily": cpu["CPU family"], "cpuModelNumber": cpu["Model"],
                "cpuStepping": cpu["Stepping"], "logicalProcessors": int(cpu["CPU(s)"]), "memoryMiB": memory,
                "architecture": platform.machine(), "os": os_info["ID"].strip('"'), "osVersion": os_info["VERSION_ID"].strip('"'),
                "kernel": platform.release(), "runtimes": runtimes,
                "acceleratedNetworking": any(Path(p).read_text().strip() == "0x15b3" for p in glob.glob("/sys/class/net/*/device/vendor"))}

    def probe(self, role, environment):
        token = environment.encode("ascii")
        deadline = time.monotonic() + 90
        if role == "server":
            with socket.socket() as listener:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind(("10.42.0.4", 5000))
                listener.listen(1)
                listener.settimeout(90)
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

    def prepare(self, lease):
        props = self.properties()
        description = "Benchmark session " + lease
        if props.get("LoadState") == "not-found":
            if self.workspace.exists() or self.workspace.is_symlink():
                raise ValueError("workspace remains")
            self.command("systemd-run", "--unit=" + self.unit, "--description=" + description,
                         "--property=DynamicUser=yes", "--property=RuntimeDirectory=benchmark-workload",
                         "--property=RuntimeDirectoryMode=0700", "--property=RuntimeDirectoryPreserve=no",
                         "--property=WorkingDirectory=/run/benchmark-workload", "--property=NoNewPrivileges=yes",
                         "--property=ProtectSystem=strict", "--property=ProtectHome=yes", "--property=PrivateTmp=yes",
                         "--property=PrivateDevices=yes", "--property=ProtectControlGroups=yes",
                         "--property=ProtectKernelTunables=yes", "--property=ProtectKernelModules=yes",
                         "--property=RestrictNamespaces=yes", "--property=RestrictSUIDSGID=yes",
                         "--property=CapabilityBoundingSet=", "--property=InaccessiblePaths=/run/dbus /run/systemd/private /run/user",
                         "--property=KillMode=control-group", "--property=TimeoutStopSec=20",
                         "--property=Restart=no", "--property=Delegate=no", "/usr/bin/sleep", "infinity")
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
    if os.geteuid() != 0 or len(sys.argv) != 2 or len(sys.argv[1]) > 2048:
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
        output = json.dumps(result, separators=(",", ":"))
        if len(output) > 3500:
            raise ValueError("report too large")
        print(output)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("GuestOperationFailed", file=sys.stderr)
        sys.exit(1)
