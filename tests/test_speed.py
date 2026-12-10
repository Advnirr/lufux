"""The drive benchmark, run against a file instead of a stick.

It is destructive by design, so these tests point it at a temporary file: what
is checked is the arithmetic and the refusals, not the numbers a real drive
would produce.
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import speed_logic as S


class Measure(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lufux-test-")
        self.addCleanup(self.tmp.cleanup)

    def measure(self, size, stopped=None):
        path = os.path.join(self.tmp.name, "target.img")
        with open(path, "wb") as f:
            f.truncate(size)
        fd = os.open(path, os.O_WRONLY | os.O_SYNC)
        try:
            return S.measure_fd(fd, False, stopped=stopped), os.path.getsize(path)
        finally:
            os.close(fd)

    def test_it_reports_two_positive_numbers(self):
        (seq_mbps, rand_iops), _ = self.measure(16 << 20)
        self.assertGreater(seq_mbps, 0)
        self.assertGreater(rand_iops, 0)

    def test_it_writes_only_within_the_target(self):
        _, size = self.measure(16 << 20)
        self.assertEqual(size, 16 << 20)

    def test_non_aligned_size_does_not_write_past_eof(self):
        target_size = (16 << 20) + 12345
        (seq_mbps, rand_iops), size = self.measure(target_size)
        self.assertEqual(size, target_size)
        self.assertGreater(seq_mbps, 0)
        self.assertGreater(rand_iops, 0)

    def test_stopped_interrupts_measure_fd(self):
        with self.assertRaises(InterruptedError):
            self.measure(16 << 20, stopped=lambda: True)

        # also interrupt during the random phase after sequential finishes
        calls = []

        def stop_later():
            calls.append(1)
            return len(calls) > 4

        with self.assertRaises(InterruptedError):
            self.measure(16 << 20, stopped=stop_later)

    def test_non_direct_calls_fsync(self):
        with mock.patch.object(S.os, "fsync", wraps=os.fsync) as fsync:
            self.measure(16 << 20)
        self.assertGreaterEqual(fsync.call_count, 2)

    def test_a_target_too_small_to_measure_is_refused(self):
        # a drive that cannot hold two sequential chunks would produce a figure
        # from one truncated write
        with self.assertRaises(ValueError):
            self.measure(S.SEQ_CHUNK)


if __name__ == "__main__":
    unittest.main()
