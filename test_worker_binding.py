"""The live worker must not execute a route different from its claim."""

import json
import sys
import urllib.error

import pytest

import worker
from test_route_policy import open_api, task, write_policy


def config(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()
    worker.git(repo, "init", "-q")
    worker.git(repo, "config", "user.name", "Fixture")
    worker.git(repo, "config", "user.email", "fixture@example.org")
    worker.git(repo, "commit", "--allow-empty", "-qm", "base")
    stub = tmp_path / "fixture.py"
    marker = tmp_path / "adapter-called"
    stub.write_text(
        "import sys,json\n"
        "from pathlib import Path\n"
        "Path(sys.argv[1]).write_text(sys.argv[2])\n"
        "Path('change.txt').write_text('fixture')\n"
        "print(json.dumps({'verdict':'PASS','report':'synthetic execution'}))\n"
    )
    cfg = dict(
        url="fixture",
        token="fixture",
        projects={"demo": repo},
        routes={
            "default": dict(
                model="dev", command=[sys.executable, str(stub), str(marker), "{model}"]
            )
        },
    )
    return cfg, repo, marker


@pytest.mark.parametrize("authority", ["server-pinned", "worker-reported"])
@pytest.mark.parametrize("drift", ["none", "local", "heartbeat"])
def test_serve_claim_binding_before_execution(tmp_path, monkeypatch, authority, drift):
    cfg, repo, marker = config(tmp_path)
    policy = tmp_path / "state"
    policy.mkdir()
    original_routes = {"default": "dev"}
    write_policy(
        policy,
        {"worker": original_routes} if authority == "server-pinned" else {},
        mode=authority,
    )
    post = open_api(policy, monkeypatch)
    task(post)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(worker, "cfg", cfg, raising=False)
    claims, progress, delivered = [], [], []
    rejected = authority == "worker-reported" and drift == "heartbeat"

    def call(op, body):
        if op == "claim":
            if claims:
                raise StopIteration
            job = post(op, **body)
            assert job["model"] == "dev" and job["route_authority"] == authority
            claims.append(job)
            if drift != "none":
                # The configuration changes only after the real server has
                # pinned and leased the phase.
                cfg["routes"]["default"]["model"] = "wrong-route"
                if drift == "heartbeat":
                    post(
                        "heartbeat",
                        code=409 if authority == "server-pinned" else 200,
                        projects=["demo"],
                        routes={"default": "wrong-route"},
                        run=job["run"],
                        lease=job["lease"],
                    )
            return job
        if op == "progress":
            progress.append(body["step"])
        if op == "result":
            delivered.append(body)
            result = post(op, code=409 if rejected else 200, **body)
            if rejected:
                raise urllib.error.HTTPError("fixture", 409, "rejected", None, None)
            return result
        return post(op, **body)

    monkeypatch.setattr(worker, "call", call)
    with pytest.raises(StopIteration):
        worker.serve()
    assert len(delivered) == len(claims) == 1
    body, job = delivered[0], claims[0]
    assert (body["run"], body["lease"], body["model"]) == (job["run"], job["lease"], "dev")
    folder = tmp_path / "runs" / job["run"]
    state = post("state", "owner")
    history = state["runs"][0]["history"]
    assert not (repo / "change.txt").exists()
    if drift == "none":
        assert body["verdict"] == "PASS" and marker.read_text() == "dev"
        assert (folder / "src/change.txt").read_text() == "fixture"
        assert history[-1]["verdict"] == "PASS" and history[-1]["model"] == "dev"
        assert {"workspace", "execute", "deliver"} <= set(progress)
        assert state["runs"][0]["phase"] == "review"
    else:
        assert body["verdict"] == "BLOCKED"
        assert "未执行模型或工作区操作" in body["report"] and "预期路由" in body["report"]
        assert "wrong-route" not in body["report"] and "usage" not in body
        assert not marker.exists()
        assert "workflow/" + job["run"] not in worker.git(repo, "branch", "--list")
        assert progress == ["deliver"]
        assert (folder / "1-develop-report.md").read_text() == body["report"]
        if rejected:
            # A changed accepted heartbeat cannot be bypassed by a blocked
            # result. Delivery isolates the exact original receipt.
            assert history == []
            (receipt,) = folder.glob("unconfirmed-*.json")
            assert json.loads(receipt.read_text())["body"] == body
            assert any("模型路由不符" in e["event"] for e in state["events"])
            assert {f.name for f in folder.iterdir()} == {"1-develop-report.md", receipt.name}
        else:
            assert len(history) == 1 and history[0]["verdict"] == "BLOCKED"
            assert history[0]["model"] == "dev" and history[0]["usage"] is None
            assert state["decisions"][0]["target"] == "develop"
            assert {f.name for f in folder.iterdir()} == {"1-develop-report.md"}
    assert not (folder / "pending.json").exists()


@pytest.mark.parametrize(
    "binding",
    [
        {},
        {"model": "dev"},
        {"route_authority": "server-pinned"},
        {"route_authority": "unknown", "model": "dev"},
        {"route_authority": ["server-pinned"], "model": "dev"},
        {"route_authority": "server-pinned", "model": ""},
        {"route_authority": "server-pinned", "model": " dev "},
        {"route_authority": "server-pinned", "model": ["dev"]},
        {"route_authority": "server-pinned", "model": "sk-invalid-fixture"},
        {"route_authority": "server-pinned", "model": "dev\nother"},
    ],
)
def test_malformed_binding_never_runs(tmp_path, monkeypatch, binding):
    job = dict(
        run="r",
        lease="lease",
        phase="review",
        history=[],
        task=dict(project="demo", title="fixture", grade="S"),
        **binding,
    )
    calls = []
    job["_progress"] = lambda *args: calls.append(args)
    cfg = dict(projects={}, routes={"default": {"model": "dev"}})
    monkeypatch.setattr(worker, "git", lambda *args: pytest.fail("unexpected Git"))
    monkeypatch.setattr(worker, "credential", lambda: pytest.fail("unexpected credential"))
    result = worker.execute(job, cfg, tmp_path / "runs")
    assert result["verdict"] == "BLOCKED" and result["model"] is None
    assert result["run"] == "r" and result["lease"] == "lease" and "usage" not in result
    assert worker.triage_open(result["report"]) == 1 and not calls
    assert "授权缺失或无效" in result["report"] and "sk-invalid" not in result["report"]
    assert {f.name for f in (tmp_path / "runs/r").iterdir()} == {"1-review.md"}


def test_phase_override_and_evidence_grant_are_not_bypassed(tmp_path, monkeypatch):
    job = dict(
        run="r", lease="lease", phase="evidence", history=[],
        task=dict(project="demo", title="fixture", grade="S"),
        route_authority="server-pinned", model="dev",
    )
    grant = {"r": {"opaque": "fixture"}}
    cfg = dict(
        projects={},
        routes={"default": {"model": "dev"}, "evidence": {"model": "wrong-route"}},
        evidence_retry_grants=grant,
        self_scope={},
    )
    monkeypatch.setattr(worker, "git", lambda *args: pytest.fail("unexpected Git"))
    monkeypatch.setattr(worker, "credential", lambda: pytest.fail("unexpected credential"))
    result = worker.execute(job, cfg, tmp_path / "runs")
    assert result["verdict"] == "BLOCKED" and result["model"] == "dev"
    assert "预期路由" in result["report"] and "usage" not in result
    assert cfg["evidence_retry_grants"] == {"r": {"opaque": "fixture"}}
    assert {f.name for f in (tmp_path / "runs/r").iterdir()} == {"1-evidence.md"}
