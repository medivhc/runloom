import json
from pathlib import Path
import subprocess
import sys


def test_two_worker_fault_and_restore_drill():
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("verify_fault_recovery.py"))],
        capture_output=True, text=True, check=False, timeout=60,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    receipt = json.loads(result.stdout)
    assert receipt["ok"] and receipt["lease_fenced"]
    assert receipt["restore"]["ok"] and receipt["restore"]["reports"] == 0
