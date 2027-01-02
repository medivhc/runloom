"""Dedicated local-only worker. A separate checkout and per-task owner grants are required."""

import argparse
import fcntl
import re
import json
import os
from pathlib import Path
import sys
import tempfile

import gate_logs
import go_review
import project_edit
from self_scope import PROJECT, WORKER
import worker


def configuration(root, token, subscription=None):
    root = Path(root).resolve()
    repo = root / "repo"
    runs = root / "runs"
    if (
        not token
        or repo.is_symlink()
        or runs.is_symlink()
        or not (repo / ".git").is_dir()
        or (repo / ".git").is_symlink()
        or repo.samefile(Path(__file__).resolve().parent)
    ):
        raise ValueError("Require an independent repo checkout and worker token")
    policy = json.loads((root / "policy.json").read_text())
    if set(policy) != {"revision", "files", "image", "regression", "acceptance"}:
        raise ValueError("Only local regression and acceptance suites are supported")
    revision = worker.git(repo, "rev-parse", "HEAD").strip()
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        (folder / "base").write_text(revision)
        _, _, stamp = project_edit.inputs(repo, policy, folder, worker.git)
    if subscription is None:
        main = dict(adapter="go-project", model=go_review.route)
        peer = dict(adapter="go-project", model=go_review.alternate)
    else:
        subscription = project_edit.subscription_configuration(subscription)
        main = dict(adapter="opencode-project-subscription", model=subscription["developer"])
        peer = dict(adapter="opencode-project-subscription", model=subscription["reviewer"])
    cfg = dict(
        url="http://127.0.0.1:8080",
        token=token,
        projects={PROJECT: str(repo)},
        public_review_projects=[PROJECT],
        project_edits={PROJECT: policy},
        self_scope=dict(stamp=stamp, revision=revision, files=policy["files"]),
        routes={
            "default": main,
            "review": peer,
            "re-verify": peer,
            "contract-review": peer,
        },
    )
    if subscription is not None:
        cfg["project_subscriptions"] = {PROJECT: subscription}
        cfg["routes"].update(evidence=peer, **{"product-review": peer})
    return cfg


def bind_runs(root, url):
    """Never replay another worker's outbox, including on first launch."""
    runs = root / "runs"
    if (
        runs.is_symlink()
        or runs.resolve() == (Path(__file__).resolve().parent / "runs").resolve()
    ):
        raise ValueError("Use a separate runs directory")
    runs.mkdir(mode=0o700, exist_ok=True)
    marker = runs / ".self-worker"
    identity = json.dumps([WORKER, PROJECT, url, str(root.resolve())])
    if not marker.exists():
        if any(runs.iterdir()):
            raise ValueError("Refusing an existing unbound runs directory")
        with marker.open("x") as stream:
            stream.write(identity)
    if marker.is_symlink() or marker.read_text() != identity:
        raise ValueError("Worker directory binding changed")
    for folder in runs.iterdir():
        if folder != marker and (
            folder.is_symlink()
            or not folder.is_dir()
            or (folder / "pending.json").is_symlink()
        ):
            raise ValueError("Unexpected worker directory entry")


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate evidence grant field")
    return result


def attach_grant(root, config, stream):
    """Attach one local, non-persistent permission to disclose named test bytes."""
    raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError("Evidence grant too large")
    try:
        grant = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("Invalid evidence grant JSON") from None
    if config.get("evidence_retry_grants"):
        raise ValueError("An evidence grant is already loaded")
    report, files = _check_grant(root, config, grant)
    config["self_retry_digest"] = report
    config["self_retry_files"] = files
    config["evidence_retry_grants"] = {grant["run"]: grant}


def _check_grant(root, config, grant):
    """Validate the same artifacts at load and claim time, before any stage write."""
    if not isinstance(grant, dict) or set(grant) != {
        "run",
        "stage_number",
        "policy",
        "public_suite_sha256",
    }:
        raise ValueError("Invalid evidence grant fields")
    run, stage = grant["run"], grant["stage_number"]
    if (
        not isinstance(run, str)
        or not re.fullmatch(r"[0-9a-f]{12}", run)
        or type(stage) is not int
        or not 2 <= stage <= 10**9
        or not grant["public_suite_sha256"]
        or grant["policy"] != config["self_scope"]["stamp"]
    ):
        raise ValueError("Invalid evidence grant scope")

    folder = root / "runs" / run
    if (
        not folder.is_dir()
        or folder.resolve() != folder.absolute()
        or any(
            f.name == "pending.json" or f.name.startswith((f"{stage}.", f"{stage}-"))
            for f in folder.iterdir()
        )
    ):
        raise ValueError("Expected an idle, unused evidence stage")

    def read(name):
        path = folder / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing local evidence")
        return path.read_bytes().decode()

    if (
        read("project-policy.sha256") != grant["policy"]
        or read("base").strip() != config["self_scope"]["revision"]
        or (folder / "src").is_symlink()
    ):
        raise ValueError("Evidence policy changed")
    policy = config["project_edits"][PROJECT]
    sources, suites, stamp = project_edit.inputs(
        folder / "src", policy, folder, worker.git
    )
    project_edit.public_suites(grant, suites)
    previous = read(f"{stage - 1}-evidence.md")
    receipt = read(f"{stage - 1}.proof.json")
    proof = json.loads(receipt, object_pairs_hook=_unique)
    if (
        stamp != grant["policy"]
        or not previous.endswith("\n执行机验收记录 " + receipt)
        or not isinstance(proof, dict)
        or proof.get("revision") != policy["revision"]
        or proof.get("policy") != stamp
        or proof.get("files")
        != {k: project_edit.digest(v.encode()) for k, v in sources.items()}
        or any(
            not isinstance(proof.get(k), dict)
            or proof[k].get("suite_sha256") != project_edit.digest(v)
            for k, v in suites.items()
        )
    ):
        raise ValueError("Evidence receipt mismatch")
    for role in suites:
        name = f"{stage - 1}.{role}.log"
        path = folder / name
        record = proof[role]
        if (
            record.get("log") != name
            or path.is_symlink()
            or not path.is_file()
            or project_edit.digest(gate_logs.read(path)) != record.get("log_sha256")
        ):
            raise ValueError("Previous gate log mismatch")
    return project_edit.digest(previous.encode()), proof["files"]


def consume_grant(folder, config, job):
    """Never overwrite a previously reserved disclosure attempt on a lease retry."""
    history = job["history"]
    n = len(history) + 1
    marker = folder / f"{n}.disclosure.json"
    if marker.is_symlink() or marker.exists():
        raise ValueError("Evidence disclosure already attempted")
    grant = config.get("evidence_retry_grants", {}).pop(job["run"], None)
    if grant is None:
        return None, None
    old = config.pop("self_retry_digest", None), config.pop("self_retry_files", None)
    if (
        grant.get("run") != job["run"]
        or grant.get("stage_number") != n
        or not history
        or history[-1].get("phase") != "evidence"
        or history[-1].get("by") != WORKER
        or project_edit.digest(history[-1]["report"].encode()) != old[0]
        or _check_grant(folder.parent.parent, config, grant) != old
    ):
        raise ValueError("Prior self evidence changed")
    # Record a reservation, not an assertion that the model received any data.
    with marker.open("x") as stream:
        json.dump(dict(grant=grant, prior=old[0]), stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    return grant, old[1]


def main(root, *, grant_stream=None, subscription=None):
    os.umask(0o077)
    root = Path(root).resolve()
    with (root / "self-worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        token = os.environ.pop("RUNLOOM_SELF_TOKEN", "")
        worker.cfg = (
            configuration(root, token) if subscription is None
            else configuration(root, token, subscription=subscription)
        )
        bind_runs(root, worker.cfg["url"])
        if grant_stream is not None:
            attach_grant(root, worker.cfg, grant_stream)
        if subscription is None:
            if not go_review.credential():
                raise ValueError("Missing Go credential")
            for model in (go_review.route, go_review.alternate):
                go_review.preflight(model)
        else:
            for model in (subscription["developer"], subscription["reviewer"]):
                go_review.subscription_preflight(
                    model, subscription["cli"], subscription["version"]
                )
        os.chdir(root)
        worker.serve()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("root")
    parser.add_argument(
        "--evidence-grant",
        action="store_true",
        help="Read one evidence grant from stdin",
    )
    parser.add_argument(
        "--opencode-subscription", type=Path,
        help="Explicit local route file: cli, version, developer, reviewer; no API key fallback",
    )
    args = parser.parse_args()
    subscription = None
    if args.opencode_subscription is not None:
        path = args.opencode_subscription.absolute()
        if path.resolve() != path or not path.is_file() or path.stat().st_size > 4096:
            raise ValueError("Invalid local subscription route file")
        subscription = project_edit.subscription_configuration(
            json.loads(path.read_text(), object_pairs_hook=_unique)
        )
    main(
        args.root,
        grant_stream=sys.stdin.buffer if args.evidence_grant else None,
        subscription=subscription,
    )
