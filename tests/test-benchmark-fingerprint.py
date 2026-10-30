#!/usr/bin/env python3
"""Test benchmark bookkeeping without accessing a fingerprint reader."""
import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import subprocess

spec = importlib.util.spec_from_file_location(
    "benchmark", Path(__file__).resolve().parents[1] / "scripts/benchmark-fingerprint.py")
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


class BenchmarkTests(unittest.TestCase):
    def test_schedule_groups_placements_and_wrong_fingers(self):
        genuine = benchmark.trial_schedule("genuine", 50, "right-index-finger", ["left-thumb"])
        placements = [p for p, _ in genuine]
        self.assertEqual(placements, ["right-index-finger: normal"] * 30 +
                         ["right-index-finger: slightly shifted"] * 10 +
                         ["right-index-finger: slightly rotated"] * 10)
        wrong = benchmark.trial_schedule("impostor", 5, "right-index-finger",
                                         ["left-thumb", "right-thumb"])
        self.assertEqual([p for p, _ in wrong], ["left-thumb"] * 3 + ["right-thumb"] * 2)

    def test_library_status_observes_system_mapping(self):
        info = subprocess.CompletedProcess([], 0, "MainPID=123\nEnvironment=LD_LIBRARY_PATH=/opt/test\n")
        maps = "1000-2000 r-xp 0000 00:00 1 /usr/lib/libfprint-2.so.2.0.0\n"
        with patch.object(benchmark.subprocess, "run", return_value=info), \
                patch.object(Path, "read_text", return_value=maps), \
                patch.object(Path, "is_file", return_value=False), \
                patch.object(Path, "read_bytes", return_value=b"system-library"):
            result = benchmark.library_status()
        self.assertEqual(result["loaded"][0]["source"], "system library location")
        self.assertIsNone(result["error"])

    def test_stopped_daemon_does_not_claim_configured_library_is_loaded(self):
        info = subprocess.CompletedProcess([], 0, "MainPID=0\nEnvironment=LD_LIBRARY_PATH=/opt/test\n")
        with patch.object(benchmark.subprocess, "run", return_value=info):
            result = benchmark.library_status()
        self.assertEqual(result["loaded"], [])
        self.assertIn("idle/stopped", result["error"])

    def test_denied_maps_does_not_guess_library(self):
        info = subprocess.CompletedProcess([], 0, "MainPID=123\nEnvironment=\n")
        with patch.object(benchmark.subprocess, "run", return_value=info), \
                patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            result = benchmark.library_status()
        self.assertEqual(result["loaded"], [])
        self.assertIn("status --sudo", result["error"])

    def session(self, source, timeout=3):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            return benchmark.verify([sys.executable, "-u", "-c", source], timeout,
                                    Path(directory) / "trial.log")

    def test_retry_then_match_is_one_decision(self):
        result = self.session("print('Verify result: verify-retry-scan (not done)'); "
                              "print('Verify result: verify-match (done)')")
        self.assertEqual(result["outcome"], "match")
        self.assertEqual(result["retries"], 1)

    def test_nonmatch_is_a_decision_even_with_nonzero_exit(self):
        result = self.session("print('Verify result: verify-no-match (done)'); exit(1)")
        self.assertEqual(result["outcome"], "no-match")

    def test_zero_exit_without_status_is_not_a_match(self):
        self.assertEqual(self.session("print('No devices available')")["outcome"], "error")

    def test_device_failure_is_not_a_false_reject(self):
        result = self.session("print('Verify result: verify-disconnected (done)')")
        self.assertEqual(result["outcome"], "error")

    def test_timeout_after_retry_is_not_a_nonmatch(self):
        result = self.session("import time; print('Verify result: verify-retry-scan (not done)'); "
                              "time.sleep(10)", timeout=0.1)
        self.assertEqual(result["outcome"], "timeout")
        self.assertEqual(result["retries"], 1)

    def test_summary_denominators_exclude_incomplete_sessions(self):
        def row(kind, outcome):
            return dict(kind=kind, outcome=outcome, retries=0, seconds=1)
        summary = benchmark.summarize([
            row("genuine", "match"), row("genuine", "no-match"),
            row("genuine", "timeout"), row("genuine", "error"),
            row("impostor", "match"), row("impostor", "no-match")])
        self.assertEqual(summary["genuine"]["error_rate"], 0.5)
        self.assertEqual(summary["impostor"]["error_rate"], 0.5)
        self.assertEqual(summary["genuine"]["timeouts"], 1)
        self.assertIsNone(benchmark.summarize([])["genuine"]["error_rate"])


if __name__ == "__main__":
    unittest.main()
