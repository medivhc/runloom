"""Host-process regressions; actual Docker is covered by verify_gate_limits.py."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from gate_limits import MAX_BYTES, GateOutputLimit, capture_gate, read_log


class GateLimitsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.log = self.root / "gate.log"
        self.cleanup = self.root / "cleanup"
        script = self.root / "docker"
        script.write_text(
            '#!' + sys.executable + '\n'
            'import os,sys,time\n'
            'from pathlib import Path\n'
            'args=sys.argv[1:]\n'
            'if args[:2]==["rm","-f"]:\n'
            ' Path(os.environ["FAKE_CLEANUP"]).write_text(args[2]);sys.exit(0)\n'
            'if args[:1]==["ps"]:sys.exit(0)\n'
            'assert args[0]=="run" and "--log-driver=none" in args\n'
            'mode=os.environ["FAKE_GATE_MODE"]\n'
            'if mode=="exact": sys.stdout.buffer.write(b"x"*(1048576-14)+b"ACCEPTANCE_OK\\n")\n'
            'elif mode=="over": sys.stdout.buffer.write(b"x"*1048577)\n'
            'elif mode=="stderr":\n'
            ' while True: os.write(2,b"x"*65536)\n'
            'elif mode=="timeout": time.sleep(30)\n'
            'elif mode=="failure": print("failed");sys.exit(7)\n'
        )
        script.chmod(0o700)
        self.env = patch.dict(os.environ, {"PATH": str(self.root)+os.pathsep+os.environ["PATH"],
                                           "FAKE_CLEANUP": str(self.cleanup)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.cmd = ["docker", "run", "--log-driver=none", "--name", "runloom-test-owned"]

    def run_mode(self, mode, timeout=5):
        with patch.dict(os.environ, {"FAKE_GATE_MODE": mode}):
            return capture_gate(self.cmd, "runloom-test-owned", self.log, timeout)

    def test_exact_limit(self):
        self.assertEqual(self.run_mode("exact"), 0)
        self.assertEqual(len(read_log(self.log)), MAX_BYTES)
        self.assertTrue(read_log(self.log).endswith(b"ACCEPTANCE_OK\n"))
        self.assertFalse(self.cleanup.exists())

    def test_one_extra_byte_is_rejected_and_bounded(self):
        with self.assertRaises(GateOutputLimit):
            self.run_mode("over")
        self.assertEqual(self.log.stat().st_size, MAX_BYTES)
        self.assertEqual(self.cleanup.read_text(), "runloom-test-owned")

    def test_unbounded_stderr_is_rejected_and_bounded(self):
        start = time.monotonic()
        with self.assertRaises(GateOutputLimit):
            self.run_mode("stderr")
        self.assertLess(time.monotonic()-start, 5)
        self.assertEqual(self.log.stat().st_size, MAX_BYTES)
        self.assertEqual(self.cleanup.read_text(), "runloom-test-owned")

    def test_wall_timeout_even_without_output(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_mode("timeout", .2)
        self.assertEqual(self.cleanup.read_text(), "runloom-test-owned")

    def test_nonzero_exit_not_success(self):
        self.assertEqual(self.run_mode("failure"), 7)
        self.assertEqual(read_log(self.log), b"failed\n")

    def test_existing_oversized_output_rejected(self):
        with self.log.open("wb") as stream:
            stream.truncate(MAX_BYTES+1)
        with self.assertRaises(GateOutputLimit):
            read_log(self.log)

    def test_daemon_logging_cannot_be_enabled(self):
        with self.assertRaises(ValueError):
            capture_gate(["docker","run"], "runloom-test-owned", self.log, 1)


if __name__ == "__main__":
    unittest.main()
