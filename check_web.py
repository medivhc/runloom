"""Run existing nexus-next Web tests in a detached worktree and record the summary locally."""

import json
import os
import subprocess as sp
import sys
import tempfile
import urllib.request
from pathlib import Path

import gate_logs
from web_policy import policy

repo = Path(sys.argv[1]).resolve()
sha = sp.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
with tempfile.TemporaryDirectory() as tmp:
    src = Path(tmp) / "src"
    sp.run(["git", "-C", repo, "worktree", "add", "--detach", src, sha], check=True)
    try:
        tests = sorted(p.relative_to(src) for p in (src / "web").glob("*.test.mjs"))
        if not tests:
            raise SystemExit("No web tests found")
        out = Path("runs") / ("web-" + sha)
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=out, suffix=".tap", delete=False) as f:
            log = Path(f.name)
        status_code = gate_logs.run(
            ["node", "--test", "--test-reporter=tap", *tests],
            log,
            cwd=src,
            env={"HOME": tmp, "PATH": os.environ["PATH"]},
            timeout=180,
        )
    finally:
        sp.run(["git", "-C", repo, "worktree", "remove", src], check=True)
counts = gate_logs.tap_stats(gate_logs.read(log))
status = (
    "PASS"
    if not status_code
    and int(counts.get("tests", 0)) > 0
    and counts["tests"] == counts.get("pass")
    else "FAIL"
    if status_code
    else "PARTIAL"
)
summary = (
    f"{sha[:10]} · {status} · {counts.get('pass', '?')}/{counts.get('tests', '?')}"
)
print(summary, log)
token = json.loads(
    (Path(os.environ.get("RUNLOOM_DATA", "data")) / "team.json").read_text()
)["collector:web"]
req = urllib.request.Request(
    "http://127.0.0.1:8080/api/" + policy["source"],
    data=json.dumps(
        dict(summary=summary, sha=sha, counts=counts, evidence=log.name)
    ).encode(),
    headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
)
with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
    req, timeout=10
) as response:
    if json.load(response) is not True:
        raise SystemExit("Upload failed")
sys.exit(0 if status == "PASS" else 1)
