"""OpenCode Go input-only reviewer for explicitly enabled, public test repos."""

import json
import os
import tempfile
import urllib.request
from pathlib import Path
from contextvars import ContextVar
import math
import re
import adapter_io
from verdicts import valid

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
    version = adapter_io.run([str(cli), "--version"], input="", timeout=10)
    if version.returncode or version.stdout.split()[-1:] != ["v2.6.7"]:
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
    if result.returncode or (key and key in result.stdout):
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
        result = adapter_io.run(
            [
                str(cli),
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
            timeout=90,
        )

        return parse_events(result, key)


def _report_object(pairs):
    obj = {}
    for name, value in pairs:
        if name in obj:
            raise ValueError("duplicate key")
        obj[name] = value
    return obj


def _finite_number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite number")
    return number


# Bounds the final Web JSON before decoding, not the CLI event stream.
WEB_RESPONSE_BYTES = 256 * 1024


def run_web(prompt, key):
    """Web writes have no review receipt to filter transport error details."""
    try:
        return run(prompt, key)
    except ValueError:
        raise ValueError("Web model request failed") from None


def parse_response(text, *, web=False):
    """Parse once. Only fixed diagnostics and numeric positions go to the ledger."""
    label = "Web response" if web else "Go report"
    if not isinstance(text, str):
        raise ValueError(f"Invalid {label} text")
    size = len(text)
    try:
        if web and (
            size > WEB_RESPONSE_BYTES or len(text.encode()) > WEB_RESPONSE_BYTES
        ):
            raise ValueError(f"Web response exceeds {WEB_RESPONSE_BYTES} bytes")
    except UnicodeError:
        raise ValueError(f"Invalid {label} Unicode, {size} characters") from None
    try:
        obj = json.loads(
            text,
            object_pairs_hook=_report_object,
            parse_float=_finite_number,
            parse_constant=_finite_number,
        )
        # Check keys and ignored fields too. Valid escaped pairs decode as one scalar.
        json.dumps(obj, ensure_ascii=False).encode("utf-8")
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid {label} JSON syntax, line {exc.lineno}, column {exc.colno}, "
            f"{size} characters"
        ) from None
    except UnicodeError:
        raise ValueError(f"Invalid {label} Unicode, {size} characters") from None
    except (ValueError, RecursionError, OverflowError) as exc:
        reason = str(exc)
        if reason not in ("duplicate key", "non-finite number"):
            reason = "invalid value or nesting"
        raise ValueError(f"Invalid {label} JSON, {reason}, {size} characters") from None
    return obj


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
    obj = parse_response(text)
    if (
        not isinstance(obj, dict)
        or not isinstance(obj.get("report"), str)
        or not obj["report"].strip()
        or not valid(obj.get("verdict"))
    ):
        raise ValueError("Invalid Go report")
    result = {"report": obj["report"], "verdict": obj["verdict"]}
    if "review_scores" in obj:
        result["review_scores"] = obj["review_scores"]
    return result, session

def subscription_endpoint(model, cli_path, version):
    """Validate the pinned existing subscription endpoint without credentials."""
    if (
        not isinstance(model, str)
        or not re.fullmatch(r"opencode-go/[a-zA-Z0-9._-]+", model)
        or not isinstance(version, str)
        or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version)
        or not isinstance(cli_path, (str, Path))
    ):
        raise ValueError("Invalid OpenCode subscription review route")
    executable = Path(cli_path)
    if not executable.is_absolute() or not executable.is_file():
        raise ValueError("OpenCode subscription CLI path must be an existing absolute file")
    return executable


def subscription_configuration(config):
    if (
        not isinstance(config, dict)
        or set(config) != {"cli", "version", "developer", "reviewer"}
        or not isinstance(config["cli"], str)
        or config["developer"] == config["reviewer"]
    ):
        raise ValueError("Require pinned distinct OpenCode Go subscription models")
    for role in ("developer", "reviewer"):
        subscription_endpoint(config[role], config["cli"], config["version"])
    return config


def subscription_environment(model):
    # Preserve the existing signed-in application's configuration, not an
    # API key injected by Runloom. Windows needs its normal user/OS paths.
    env = {k: os.environ[k] for k in (
        "HOME", "PATH", "LANG", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
        "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
        "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "USERPROFILE", "APPDATA",
        "LOCALAPPDATA", "SystemRoot", "SYSTEMROOT", "WINDIR", "TEMP", "TMP",
        "COMSPEC", "PATHEXT"
    ) if k in os.environ}
    env["OPENCODE_DISABLE_AUTOUPDATE"] = "true"
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(dict(
        permission="deny", model=model, small_model=model
    ))
    return env


def subscription_preflight(model, cli_path, version):
    executable = subscription_endpoint(model, cli_path, version)
    env = subscription_environment(model)
    with tempfile.TemporaryDirectory() as work:
        installed = adapter_io.run([str(executable), "--version"], cwd=work, input="",
                                   env=env, timeout=10)
        if installed.returncode or installed.stdout.split()[-1:] != [version]:
            raise ValueError("OpenCode subscription CLI version mismatch")
    return executable, env


def subscription_text(model, prompt, cli_path, version):
    """Return an input-only answer from the existing subscription, no fallback."""
    from evolution import SENSITIVE

    if not isinstance(prompt, str) or SENSITIVE.search(prompt):
        raise ValueError("Unsafe subscription input")
    executable, env = subscription_preflight(model, cli_path, version)
    with tempfile.TemporaryDirectory() as work:
        result = adapter_io.run(
            [str(executable), "run", "--standalone", "--archived", "--agent", "plan",
             "--model", model, "--format", "json", "--title", "Runloom subscription review"],
            cwd=work,
            input="Use only supplied public material. Never use tools. Return strict JSON.\n" + prompt,
            env=env, timeout=120,
        )
        answer, session = parse_events(result, None)
    if SENSITIVE.search(answer):
        raise ValueError("Unsafe subscription review output")
    return answer, session


def subscription_report(model, prompt, cli_path, version):
    answer, session = subscription_text(model, prompt, cli_path, version)
    obj = parse_response(answer)
    if not isinstance(obj, dict) or not isinstance(obj.get("report"), str) or not obj["report"].strip() or not valid(obj.get("verdict")):
        raise ValueError("Invalid subscription review report")
    data = {"report": obj["report"], "verdict": obj["verdict"]}
    if "review_scores" in obj:
        data["review_scores"] = obj["review_scores"]
    return data, session


def subscription_review(phase, model, prompt, cli_path, version):
    """Use an existing OpenCode Go subscription for an authorized review."""
    from review_scorecard import PHASES
    if phase not in PHASES:
        raise ValueError("Invalid OpenCode subscription review route")
    return subscription_report(model, prompt, cli_path, version)
