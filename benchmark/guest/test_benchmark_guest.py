import copy
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from benchmark_guest import LinuxOperations, describe_error, execute


def request(action="validate", epoch=1, operation="a", lease="c"):
    return dict(environmentId="e" * 32, operationId=operation * 32, epoch=epoch,
                role="server", action=action, runId="b" * 32, leaseId=lease * 32)


class FakeOperations:
    def __init__(self):
        self.preparations = self.cleanings = self.inspections = 0
        self.clean_ok = True

    def inspect(self):
        self.inspections += 1
        return {"cpuModel": "test"}

    def probe(self, role, environment):
        return True

    def prepare(self, lease):
        self.preparations += 1
        return "/system.slice/benchmark-workload.service"

    def clean(self, group):
        self.cleanings += 1
        return self.clean_ok


class GuestTests(unittest.TestCase):
    def setUp(self):
        self.state = None
        self.ops = FakeOperations()

    def save(self, state):
        self.state = copy.deepcopy(state)

    def run_request(self, value):
        return execute(value, self.state, self.ops, self.save)

    def test_inspect_prepare_clean_and_reuse(self):
        self.assertTrue(self.run_request(request())["networkVerified"])
        self.assertTrue(self.run_request(request("bind", operation="d"))["sessionReady"])
        self.assertTrue(self.run_request(request("clean", 2, "f"))["clean"])
        self.assertTrue(self.run_request(request("bind", 3, "d", "f"))["sessionReady"])

    def test_duplicate_preparation_does_not_start_twice(self):
        self.run_request(request())
        bind = request("bind", operation="d")
        first = self.run_request(bind)
        self.assertEqual(first, self.run_request(bind))
        self.assertEqual(1, self.ops.preparations)

    def test_old_bind_cannot_restart_after_clean(self):
        self.run_request(request())
        bind = request("bind", operation="d")
        self.run_request(bind)
        self.run_request(request("clean", 2, "f"))
        with self.assertRaises(ValueError):
            self.run_request(bind)
        self.assertEqual(1, self.ops.preparations)

    def test_old_validation_does_not_probe_after_binding(self):
        self.run_request(request())
        self.run_request(request("bind", operation="d"))
        with self.assertRaises(ValueError):
            self.run_request(request())

    def test_unclean_session_cannot_rebind(self):
        self.run_request(request())
        self.run_request(request("bind", operation="d"))
        with self.assertRaises(ValueError):
            self.run_request(request("bind", 2, "f"))

    def test_failed_cleanup_cannot_rebind(self):
        self.run_request(request())
        self.run_request(request("bind", operation="d"))
        self.ops.clean_ok = False
        self.assertFalse(self.run_request(request("clean", 2, "f"))["clean"])
        with self.assertRaises(ValueError):
            self.run_request(request("bind", 3, "d"))

    def test_fence_is_saved_before_effects(self):
        self.run_request(request())
        def fail(lease):
            self.assertEqual("bind", self.state["request"]["action"])
            raise RuntimeError("lost response")
        self.ops.prepare = fail
        with self.assertRaises(RuntimeError):
            self.run_request(request("bind", operation="d"))
        with self.assertRaises(ValueError):
            self.run_request(request())

    def test_invalid_identifiers_and_unknown_fields_have_no_effect(self):
        for change in ({"epoch": True}, {"operationId": "../../file"}, {"role": "other"}, {"extra": "private"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.run_request({**request(), **change})
        self.assertIsNone(self.state)

    def test_wrong_environment_and_conflicting_lease_are_rejected(self):
        self.run_request(request())
        for value in ({**request(), "environmentId": "f" * 32}, request("bind", operation="d", lease="f")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.run_request(value)


class MachineTests(unittest.TestCase):
    def test_only_virtual_function_drivers_count_as_accelerated(self):
        for driver, expected in (("mana", True), ("mlx5_core", True), ("mlx4_core", True),
                                 ("hv_netvsc", False), ("virtio_net", False), (None, False)):
            with self.subTest(driver=driver):
                device = mock.MagicMock()
                link = device.__truediv__.return_value
                link.exists.return_value = driver is not None
                link.resolve.return_value = Path("/sys/bus/pci/drivers") / str(driver)
                devices = SimpleNamespace(iterdir=lambda: [device])
                self.assertEqual(expected, LinuxOperations.accelerated_networking(devices))

    def test_cloud_init_warnings_are_accepted_but_errors_are_not(self):
        for code, accepted in ((0, True), (2, True), (1, False), (127, False)):
            operations = LinuxOperations()
            operations.command = mock.Mock(return_value=SimpleNamespace(returncode=code))
            with self.subTest(code=code):
                if accepted:
                    operations.wait_for_cloud_init()
                else:
                    with self.assertRaisesRegex(ValueError, f"^cloud-init exited {code}$"):
                        operations.wait_for_cloud_init()
                self.assertGreater(operations.command.call_args.kwargs["timeout"], 45)

    def test_failure_reason_contains_only_fixed_text(self):
        for error, expected in (
                (ValueError("archive digest mismatch"), "archive digest mismatch"),
                (TimeoutError("peer unavailable"), "peer unavailable"),
                (subprocess.CalledProcessError(3, ["/usr/bin/systemd-run", "secret"], "out", "err"), "systemd-run exited 3"),
                (subprocess.TimeoutExpired(["cloud-init", "status"], 420), "cloud-init timed out"),
                (ValueError("invalid literal for int() with base 10: 'secret'"), "ValueError"),
                (FileNotFoundError(2, "missing", "/private/path"), "FileNotFoundError"),
                (KeyError("secret"), "KeyError")):
            with self.subTest(error=error):
                self.assertEqual(expected, describe_error(error))


if __name__ == "__main__":
    unittest.main()
