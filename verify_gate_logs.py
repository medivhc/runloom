"""Actual Docker regression for gate #9, using only synthetic pinned-image test fixtures."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time

from gate_logs import MAX_BYTES, read as read_log
import project_edit
import web_cases


def known_owned_containers():
    # Test runner is isolated; only compare presence of this tool's named gates.
    out = subprocess.check_output(
        ["docker", "ps", "-aq", "--filter", "name=runloom-project-",
         "--filter", "name=runloom-check-"], timeout=10, text=True
    )
    return set(out.splitlines())


def confirm_cleanup(before):
    # Docker --rm destruction is observable asynchronously.
    deadline = time.monotonic() + 5
    while known_owned_containers() != before:
        if time.monotonic() >= deadline:
            raise AssertionError("Owned gate container remains after bounded cleanup")
        time.sleep(.1)


def main():
    image = web_cases.IMAGE
    assert "@sha256:" in image
    before = known_owned_containers()
    receipts = []
    marker = b"ACCEPTANCE_OK\n"
    with tempfile.TemporaryDirectory(prefix="runloom-gate-limit-") as td:
        root = Path(td)
        for mode, suite, expected in (
            ("exact_limit", b"process.stdout.write('x'.repeat(1048576-15)+'\\nACCEPTANCE_OK\\n');", True),
            ("one_extra_byte", b"process.stdout.write('x'.repeat(1048577));", False),
            # Wait for every actual write: a tight async loop can OOM before
            # delivering bytes; synchronous writes can hit a nonblocking pipe.
            ("infinite_stderr", b"const chunk=Buffer.alloc(65536,120); for (;;) await new Promise((ok,bad)=>process.stderr.write(chunk,e=>e?bad(e):ok()));", False),
        ):
            log = root / (mode+".log")
            start = time.monotonic()
            try:
                proof = project_edit.gate({"module.mjs": "export const x=1;"}, image, suite, log)
            except ValueError as error:
                assert not expected and "Gate log exceeds" in str(error)
                assert "cleanup unconfirmed" not in str(error)
                proof = None
            else:
                assert expected and proof["log_sha256"] == hashlib.sha256(read_log(log)).hexdigest()
                assert read_log(log).endswith(marker)
            assert log.stat().st_size == (MAX_BYTES if expected else 0)
            confirm_cleanup(before)
            receipts.append({"mode": mode, "accepted": proof is not None,
                             "file_bytes": log.stat().st_size, "elapsed_s": time.monotonic()-start})
        work = root / "web-work"
        web = work / "web"
        web.mkdir(parents=True)
        root.chmod(0o755)
        work.chmod(0o755)
        web.chmod(0o755)
        test = web / "hello.test.mjs"
        test.write_text("import test from 'node:test'; test('hello',()=>{});\n")
        assert web_cases.gate(work, root/"normal.tap") == 1
        confirm_cleanup(before)
        test.write_text("import test from 'node:test'; test('too much',()=>{console.log('x'.repeat(1048577))});\n")
        try:
            web_cases.gate(work, root/"overflow.tap")
        except ValueError as error:
            assert "Gate log exceeds" in str(error) and "cleanup unconfirmed" not in str(error)
            assert (root/"overflow.tap").stat().st_size == 0
        else:
            raise AssertionError("oversized TAP was accepted")
        confirm_cleanup(before)
        receipts.append({"mode": "web_normal_then_overflow", "accepted": False,
                         "file_bytes": (root/"overflow.tap").stat().st_size})
    print(json.dumps({"image": image, "receipts": receipts, "no_new_containers": True}, sort_keys=True))


if __name__ == "__main__":
    main()
