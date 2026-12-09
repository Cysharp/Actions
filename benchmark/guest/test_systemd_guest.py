"""Integration checks for a disposable container with systemd as PID 1."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import time
import unittest
import sys

from benchmark_guest import LinuxOperations


@unittest.skipUnless(sys.platform == "linux", "Requires Linux with systemd")
class SystemdTests(unittest.TestCase):
    def setUp(self):
        self.ops = LinuxOperations()

    def tearDown(self):
        self.ops.clean(None)

    def test_inspect_real_os_and_runtime(self):
        facts = self.ops.inspect()
        self.assertEqual("ubuntu", facts["os"])
        self.assertEqual("24.04", facts["osVersion"])
        self.assertTrue(facts["cpuModel"])
        self.assertTrue(any(x.startswith("Microsoft.NETCore.App 10.") for x in facts["runtimes"]))

    def test_prepare_is_idempotent_and_clean_allows_next_lease(self):
        group = self.ops.prepare("a" * 32)
        self.assertEqual(group, self.ops.prepare("a" * 32))
        self.assertTrue(self.ops.workspace.is_dir())
        (self.ops.workspace / "result.txt").write_text("old run")
        self.assertTrue(self.ops.clean(group))
        self.assertFalse(self.ops.workspace.exists())
        self.assertTrue(self.ops.prepare("b" * 32))

    def test_clean_stops_all_processes_in_session_cgroup(self):
        group = self.ops.prepare("a" * 32)
        process = subprocess.Popen(["/usr/bin/sleep", "infinity"])
        try:
            # Attach a second process to prove that cleanup covers more than MainPID.
            (Path("/sys/fs/cgroup") / group.lstrip("/") / "cgroup.procs").write_text(str(process.pid))
            self.assertTrue(self.ops.clean(group))
            self.assertIsNotNone(process.wait(timeout=5))
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def test_different_lease_cannot_adopt_active_session(self):
        self.ops.prepare("a" * 32)
        with self.assertRaises(ValueError):
            self.ops.prepare("b" * 32)

    def test_existing_workspace_blocks_preparation(self):
        self.ops.workspace.mkdir()
        try:
            with self.assertRaises(ValueError):
                self.ops.prepare("a" * 32)
        finally:
            self.ops.workspace.rmdir()

    def test_tcp_probe_with_matching_environment(self):
        self.ops.command("ip", "address", "add", "10.42.0.4/32", "dev", "lo")
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                server = executor.submit(self.ops.probe, "server", "e" * 32)
                client = executor.submit(self.ops.probe, "client", "e" * 32)
                self.assertTrue(server.result(timeout=100))
                self.assertTrue(client.result(timeout=100))
        finally:
            self.ops.command("ip", "address", "del", "10.42.0.4/32", "dev", "lo")


if __name__ == "__main__":
    for _ in range(100):
        result = subprocess.run(["systemctl", "is-system-running"], capture_output=True, text=True)
        if result.stdout.strip() in ("running", "degraded"):
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("systemd did not finish starting")
    unittest.main()
