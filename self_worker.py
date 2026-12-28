"""Dedicated local-only worker. A separate checkout and per-task owner grants are required."""

import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile

import go_review
import project_edit
from self_scope import PROJECT, WORKER
import worker


def configuration(root, token):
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
    main = dict(adapter="go-project", model=go_review.route)
    peer = dict(adapter="go-project", model=go_review.alternate)
    return dict(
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


def main(root):
    os.umask(0o077)
    root = Path(root).resolve()
    with (root / "self-worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        worker.cfg = configuration(root, os.environ.pop("RUNLOOM_SELF_TOKEN", ""))
        bind_runs(root, worker.cfg["url"])
        if not go_review.credential():
            raise ValueError("Missing Go credential")
        for model in (go_review.route, go_review.alternate):
            go_review.preflight(model)
        os.chdir(root)
        worker.serve()


if __name__ == "__main__":
    main(sys.argv[1])
