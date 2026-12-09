import copy
import hashlib
import gzip
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from benchmark_guest import LinuxOperations, execute, validate_request
from test_benchmark_guest import FakeOperations, request


def workload(action="bind"):
    value = request(action, operation="d" if action == "bind" else "f")
    value["runtime"] = json.loads((Path(__file__).parent / "runtime.json").read_text())
    value["launch"] = dict(artifact=dict(url="https://test.blob.core.windows.net/benchmarks/" + "b" * 64 + ".tar.gz", sha256="b" * 64),
                          benchmark=dict(scenario="unary", serialization="messagepack", protocol="h2c", streams=1, channels=1,
                                         warmupSeconds=1, measurementSeconds=1, iterations=1), maximumSeconds=60)
    return value


class WorkloadTests(unittest.TestCase):
    def test_oversized_tar_stops_before_reading_declared_payload(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / "large.tar.gz"
            with gzip.open(archive, "wb") as output:
                member = tarfile.TarInfo("huge")
                member.size = 2 * 1024**3
                output.write(member.tobuf() + b"\0" * 1024)
            destination = root / "out"
            destination.mkdir()
            with self.assertRaisesRegex(ValueError, "archive too large"):
                LinuxOperations.unpack(archive, destination)

    def test_launch_waits_for_durable_intent(self):
        with tempfile.TemporaryDirectory() as folder:
            ops = LinuxOperations()
            ops.artifacts = Path(folder)
            ops.runtime_path = Path("/test/dotnet")
            lease = "a" * 32
            directory = ops.artifacts / lease
            directory.mkdir()
            (directory / ".digest").write_text("b" * 64)
            with patch("benchmark_guest.os.fsync", side_effect=OSError("cannot persist")), patch.object(ops, "clean") as clean:
                with self.assertRaises(OSError):
                    ops.run(lease, "server", workload()["launch"])
                clean.assert_not_called()

    def test_docker_start_failure_cleans_attempted_container(self):
        import docker_workload
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "runtime.json").write_text("{}")
            for role in ("server", "client"):
                directory = root / ".work" / role
                directory.mkdir(parents=True)
                (directory / "test.txt").write_text("fixture")
            calls = []
            def docker(*args, **kwargs):
                calls.append(args)
                if args[0] == "run":
                    raise RuntimeError("created but failed to start")
                return ""
            def diagnostics(*args, **kwargs):
                self.assertGreater(kwargs.get("timeout", 0), 0)
                raise docker_workload.subprocess.TimeoutExpired("docker", 10)
            with patch.object(docker_workload, "root", root), patch.object(docker_workload, "docker", docker), patch("artifact_manifest.load", return_value={"server": {}, "client": {}}), patch.object(docker_workload.subprocess, "run", diagnostics):
                with self.assertRaises(RuntimeError):
                    docker_workload.main()
            attempted = next(args[args.index("--name") + 1] for args in calls if args[0] == "run")
            self.assertIn(("rm", "-f", attempted), calls)

    def test_invalid_sources_and_limits_are_rejected(self):
        valid = workload()
        invalid = []
        for url in ("http://localhost/private", "https://test.blob.core.windows.net/benchmarks/x?sig=secret", "https://test.blob.core.windows.net.evil/benchmarks/x"):
            value = copy.deepcopy(valid)
            value["launch"]["artifact"]["url"] = url
            invalid.append(value)
        for key, value in (("maximumSeconds", True), ("maximumSeconds", 1801)):
            item = copy.deepcopy(valid)
            item["launch"][key] = value
            invalid.append(item)
        for scenario in ("../../program", "ci"):
            value = copy.deepcopy(valid)
            value["launch"]["benchmark"]["scenario"] = scenario
            invalid.append(value)
        value = copy.deepcopy(valid)
        value["runtime"]["url"] = "https://example.com/install"
        invalid.append(value)
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_request(value)

    def test_stale_execute_and_changed_payload_cannot_run(self):
        class Ops(FakeOperations):
            runs = 0
            def install_runtime(self, runtime): pass
            def stage(self, lease, role, launch): pass
            def remove_artifact(self, lease): pass
            def run(self, lease, role, launch):
                self.runs += 1
                return "/system.slice/benchmark-workload.service"
        ops = Ops()
        state = None
        def save(value):
            nonlocal state
            state = copy.deepcopy(value)
        execute(request(), state, ops, save)
        execute(workload(), state, ops, save)
        altered = workload("execute")
        altered["launch"]["benchmark"]["streams"] = 2
        with self.assertRaises(ValueError):
            execute(altered, state, ops, save)
        value = workload("execute")
        report = execute(value, state, ops, save)
        self.assertTrue(report["executionSucceeded"])
        self.assertEqual(report, execute(value, state, ops, save))
        self.assertEqual(1, ops.runs)
        execute(request("clean", 2, "e"), state, ops, save)
        with self.assertRaises(ValueError):
            execute(value, state, ops, save)

    def test_unsafe_archive_members_are_rejected(self):
        for name, kind in (("../escape", tarfile.REGTYPE), ("/absolute", tarfile.REGTYPE), ("link", tarfile.SYMTYPE), ("device", tarfile.CHRTYPE)):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                archive = root / "test.tar.gz"
                with tarfile.open(archive, "w:gz") as output:
                    member = tarfile.TarInfo(name)
                    member.type = kind
                    member.linkname = "/etc"
                    output.addfile(member, io.BytesIO(b""))
                destination = root / "out"
                destination.mkdir()
                with self.assertRaises(ValueError):
                    LinuxOperations.unpack(archive, destination)
                self.assertEqual([], list(destination.iterdir()))

    def test_cached_archive_is_hashed_before_use(self):
        with tempfile.TemporaryDirectory() as folder:
            ops = LinuxOperations()
            ops.cache = Path(folder)
            digest = hashlib.sha256(b"expected").hexdigest()
            (ops.cache / (digest + ".tar.gz")).write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                ops.archive("https://unused.example", digest, "sha256")


if __name__ == "__main__":
    unittest.main()
