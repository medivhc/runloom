"""OpenCode Go input-only reviewer for explicitly enabled, public test repos."""

import json, os, subprocess, tempfile, urllib.request
from pathlib import Path
from contextvars import ContextVar
import math

usage = ContextVar("usage", default=None)

cli = Path(__file__).resolve().parent / "node_modules/.bin/opencode2"
model = "iceman-contributor-free"
route = "opencode-go/" + model


def credential():
    for name in ("RUNLOOM_GO_KEY", "OPENCODE_GO", "OPNECODE_GO"):
        value = os.getenv(name, "").strip()
        if value:
            return value
    return ""


alternate = "opencode-go/beam-contributor"


def preflight(selected=route):
    if selected not in (route, alternate):
        raise ValueError("Unsupported Go route")
    model = selected.split("/")[1]
    if (
        "v2.6.7"
        != subprocess.check_output([cli, "--version"], text=True).strip().split()[-1]
    ):
        raise ValueError("Run npm ci for the pinned OpenCode version")
    with urllib.request.urlopen(
        urllib.request.Request(
            "https://opencode.ai/zen/go/v1/models",
            headers={"User-Agent": "Runloom/0.1"},
        ),
        timeout=15,
    ) as f:
        item = next(x for x in json.load(f)["data"] if x["id"] == model)
    cost = item["cost"]["text"]
    if (
        cost["input"]["price"] != 0
        or cost["output"]["price"] != 0
        or cost["input"]["cache"]["read"] != 0
    ):
        raise ValueError("Free pricing not confirmed")


def parse_events(result, key):
    if result.returncode or key in result.stdout:
        raise ValueError("OpenCode failed or unsafe output")
    events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    if any(e.get("type") in ("error", "tool_use", "tool_call") for e in events):
        raise ValueError("OpenCode error or tool use")
    ids = {e.get("sessionID") for e in events}
    if len(ids) != 1 or not all(ids):
        raise ValueError("Expected one session")
    answer = "".join(
        e["part"]["text"] for e in events if e.get("type") == "text"
    ).strip()
    if not answer:
        raise ValueError("Missing final text")
    usage.set(None)
    parts = [e.get("part", {}) for e in events if e.get("type") == "step_finish"]
    if parts:
        tokens = [x.get("tokens") for x in parts]
        if all(
            isinstance(t, dict)
            and all(
                type(t.get(k)) is int and 0 <= t[k] < 10**10
                for k in ("input", "output")
            )
            for t in tokens
        ):
            counts = {k: sum(t[k] for t in tokens) for k in ("input", "output")}
            costs = [x.get("cost") for x in parts]
            if all(
                type(c) in (float, int) and 0 <= c < 10**6 and math.isfinite(c)
                for c in costs
            ):
                counts["usd"] = sum(costs)
            usage.set(counts)
    return answer, ids.pop()


def run(prompt, key, selected=route):
    preflight(selected)
    route = selected
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(
            HOME=tmp,
            PATH=os.environ["PATH"],
            LANG="C.UTF-8",
            OPENCODE_DISABLE_AUTOUPDATE="true",
        )
        for k in (
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "NO_PROXY",
            "NODE_EXTRA_CA_CERTS",
            "SSL_CERT_FILE",
            "https_proxy",
            "http_proxy",
            "no_proxy",
        ):
            if k in os.environ:
                env[k] = os.environ[k]

        if not key:
            raise ValueError("Missing credential")
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(
            dict(
                model=route,
                small_model=route,
                permission="deny",
                provider={"opencode-go": {"options": {"apiKey": key}}},
            )
        )
        result = subprocess.run(
            [
                cli,
                "run",
                "--standalone",
                "--log-level",
                "none",
                "--title",
                "Runloom isolated review",
                "-m",
                route,
                "--format",
                "json",
            ],
            cwd=tmp,
            input=prompt,
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
        )

        return parse_events(result, key)


def review(phase, model, prompt, key):
    if phase not in (
        "grill",
        "review",
        "contract-review",
        "re-verify",
        "product-review",
        "evidence",
    ) or model not in (route, alternate):
        raise ValueError("Go requires a supported read-only phase and the free model")
    text, session = run(
        "Use only the supplied material for this stage. Never call tools. Return strict JSON without Markdown fences. Do not claim tests you did not run.\n"
        + prompt,
        key,
        model,
    )
    obj = json.loads(text)
    if (
        not isinstance(obj, dict)
        or not isinstance(obj.get("report"), str)
        or not obj["report"].strip()
        or obj.get("verdict")
        not in ("PASS", "APPROVED", "FAIL", "BLOCKED", "PARTIAL", "CHANGES_REQUESTED")
    ):
        raise ValueError("Invalid Go report")
    return {"report": obj["report"], "verdict": obj["verdict"]}, session
