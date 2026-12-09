import base64
import gzip
import json
import random
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmark_guest import encode_report, parse_measurements
from docker_workload import save_result


REPORT = '''Round              : 0
Requests per Second: 1000.000 rps
Mean latency       : 0.7 ms
p99 latency        : 1.2 ms
Max CPU Usage      : 60.00 %
Max Memory Usage   : 160 MB
'''


class ResultTests(unittest.TestCase):
    def test_rounds_are_collected_without_raw_metadata(self):
        result = parse_measurements('Private metadata: ignored\n' + REPORT, 1)
        self.assertEqual([dict(requestsPerSecond=1000, meanLatencyMs=.7, p99LatencyMs=1.2, maxCpuPercent=60, maxMemoryMb=160)], result)

    def test_missing_duplicate_nonfinite_and_wrong_round_are_rejected(self):
        for text in ('', REPORT.replace('p99 latency', 'other'), REPORT + 'Max Memory Usage: 160 MB',
                     REPORT.replace('1000.000', 'NaN'), REPORT.replace('1000.000', '-1'), REPORT.replace(': 0\n', ': 1\n')):
            with self.subTest(text=text), self.assertRaises(ValueError): parse_measurements(text, 1)

    def test_server_samples_match_the_current_lease_and_round(self):
        lease = "a" * 32
        server = f"Server measurement: {lease} 5.010000 50 82.0000 69.0000 256.0000 225.0000\n"
        rounds = parse_measurements(REPORT + server + REPORT.replace(": 0\n", ": 1\n"), 2, lease)
        self.assertEqual(50, rounds[0]["server"]["samples"])
        self.assertNotIn("server", rounds[1])
        for invalid in (server + server, server.replace(lease, "b" * 32)):
            with self.assertRaises(ValueError):
                parse_measurements(REPORT + invalid, 1, lease)

    def test_broadcast_counters_are_lease_bound_and_distinct(self):
        lease = "a" * 32
        line = f"Broadcast measurement: {lease} 150 1500000 1480000\n"
        report, = parse_measurements(REPORT + line, 1, lease)
        self.assertEqual(dict(serverMessages=150, serverEstimatedSends=1500000, clientReceived=1480000), report["broadcast"])
        for invalid in (line + line, line.replace(lease, "b" * 32), line.replace("1500000", "149")):
            with self.assertRaises(ValueError):
                parse_measurements(REPORT + invalid, 1, lease)

    def test_maximum_timeline_fits_guest_output(self):
        random_values = random.Random(0)
        rows = []
        for _ in range(5):
            row = parse_measurements(REPORT, 1)[0]
            row["server"] = dict(elapsedSeconds=300.5, samples=3005, maxCpuPercent=99.9977,
                                 avgCpuPercent=55.5555, maxMemoryMb=16535.1234, avgMemoryMb=12354.6543,
                                 windows=base64.b64encode(random_values.randbytes(8 + 31 * 10)).decode())
            rows.append(row)
        report = dict(measurements=rows, request="request" * 120, facts="facts" * 100)
        encoded = encode_report(report)
        self.assertLessEqual(len(encoded), 4096)
        self.assertTrue(encoded.startswith("G1:"))
        self.assertEqual(report, json.loads(gzip.decompress(base64.b64decode(encoded[3:]))))

    def test_failed_save_can_retry_without_changing_existing_result(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            result = dict(runId='a' * 32, measurements=parse_measurements(REPORT, 1))
            with patch('docker_workload.os.fsync', side_effect=OSError('disk unavailable')):
                with self.assertRaises(OSError): save_result(directory, result)
            self.assertEqual([], list(directory.iterdir()))
            save_result(directory, result)
            save_result(directory, result)
            with self.assertRaises(ValueError): save_result(directory, dict(runId='a' * 32, measurements=[]))
            self.assertEqual(1, len(list(directory.iterdir())))
