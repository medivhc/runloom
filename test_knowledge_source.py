"""Trace injected knowledge to the exact approved report in an isolated ledger."""

import hashlib
import sqlite3

import pytest

from test_access import api
from test_evolution import approve, complete, start


@pytest.fixture
def trace(api):
    post, client, team = api
    # Two evidence attempts. The approved entry refers to the first, not the last.
    original = complete(post, bad=True)["run"]
    entry = post(
        "evolution/propose",
        "member",
        kind="knowledge",
        run=original,
        n=3,
        summary="核对未执行项",
    )
    approve(post, entry)
    current = start(post)["run"]
    assert post("runs/" + current)["learning"]["knowledge"][0]["id"] == entry
    return post, client, team, original, current, entry


def test_source_is_exact_read_only_and_permission_checked(trace, tmp_path):
    post, client, team, source, run, entry = trace
    path = f"runs/{run}/knowledge/{entry}"
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update lease_clock set renewed=0 where run=?", (run,))
        before = db.execute("select count(*) from audit").fetchone()
    result = client.get(
        "/api/" + path, headers={"Authorization": "Bearer " + team["owner"]}
    )
    assert result.status_code == 200
    assert "no-store" in result.headers["cache-control"]
    proof = result.json()
    assert proof == dict(
        run=run,
        entry=entry,
        source=source,
        title="boundary test",
        n=3,
        phase="evidence",
        report="NOT_RUN",
        digest=hashlib.sha256(b"NOT_RUN").hexdigest(),
    )
    assert post(path, "member", method="GET") == proof
    for actor in ("worker", "coordinator", "viewer"):
        post(path, actor, 403, method="GET")
    post(path, status=405)
    post(path.replace(run, source), status=404, method="GET")
    post(path.replace(entry, "missing"), status=404, method="GET")
    with sqlite3.connect(tmp_path / "state.db") as db:
        assert db.execute("select count(*) from audit").fetchone() == before
        assert db.execute("select lease from runs where id=?", (run,)).fetchone()[0]
        assert db.execute(
            "select feedback from injections where run=?", (run,)
        ).fetchone() == (None,)
    post("viewer-access", allow=True)
    assert post(path, "viewer", method="GET") == proof
    post("viewer-access", allow=False)
    post(path, "viewer", 403, method="GET")


@pytest.mark.parametrize(
    "damage",
    [
        "update proposals set proof='0:evidence:bad'",
        "update proposals set proof=null",
        "update proposals set proof='bad'",
        "update proposals set project='foreign'",
        "update runs set history=json_set(history,'$[2].report','unrelated text') where id=?",
        "update runs set history=json_set(history,'$[2].phase','review') where id=?",
        "update runs set history='[]' where id=?",
        "update runs set history='invalid' where id=?",
        "delete from captures where n=3 and run=?",
        "update captures set digest='bad' where n=3 and run=?",
        "delete from runs where id=?",
    ],
)
def test_missing_or_mismatched_proof_does_not_return_another_report(
    trace, tmp_path, damage
):
    post, client, team, source, run, entry = trace
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute(damage, (source,) if "?" in damage else ())
    response = client.get(
        f"/api/runs/{run}/knowledge/{entry}",
        headers={"Authorization": "Bearer " + team["member"]},
    )
    assert response.status_code in (404, 409)
    assert set(response.json()) == {"detail"}
    assert "unrelated text" not in response.text and "NOT_RUN" not in response.text
    proposal = post(
        f"runs/{source}/proposals/{entry}", status=response.status_code, method="GET"
    )
    assert set(proposal) == {"detail"}
    assert post("runs/" + run)["id"] == run


@pytest.mark.parametrize("kind", ["knowledge", "task", "experiment"])
def test_proposal_source_before_approval_is_the_cited_attempt(api, kind):
    post, client, team = api
    run = complete(post, bad=True)["run"]
    entry = post(
        "evolution/propose",
        "member",
        kind=kind,
        run=run,
        n=3,
        summary="核对原始记录",
        **({"rule": "trace"} if kind == "experiment" else {}),
    )
    path = f"runs/{run}/proposals/{entry}"
    owner = client.get(
        "/api/" + path, headers={"Authorization": "Bearer " + team["owner"]}
    )
    assert owner.status_code == 200 and "no-store" in owner.headers["cache-control"]
    report = owner.json()
    assert report["entry"] == entry and report["source"] == run
    assert report["n"] == 3 and report["phase"] == "evidence"
    assert report["report"] == "NOT_RUN" and "history" not in report
    assert post(path, "member", method="GET") == report
    for role in ("viewer", "worker", "coordinator"):
        post(path, role, 403, method="GET")
    post("viewer-access", allow=True)
    assert post(path, "viewer", method="GET") == report
    post("viewer-access", allow=False)
    post(path, "viewer", 403, method="GET")
    post(path, status=405)
    post(f"runs/unrelated/proposals/{entry}", status=404, method="GET")
    post(f"runs/{run}/knowledge/{entry}", status=404, method="GET")
    assert post("state")["evolution"]["proposals"][0]["status"] == "pending"


@pytest.mark.parametrize("damage", ["missing", "other_task"])
def test_injection_requires_the_current_run_and_task_pair(trace, tmp_path, damage):
    post, client, team, source, run, entry = trace
    path = f"runs/{run}/knowledge/{entry}"
    assert post(path, method="GET")["report"] == "NOT_RUN"
    with sqlite3.connect(tmp_path / "state.db") as db:
        if damage == "missing":
            db.execute("delete from runs where id=?", (run,))
        else:
            # Point at a real task in the same project, keeping the forward link.
            db.execute(
                "update runs set task=(select id from tasks where run=?) where id=?",
                (source, run),
            )
        assert db.execute(
            """select count(*) from tasks t join learning l on l.run=t.run
               join injections i on i.run=t.run where t.run=? and i.entry=?""",
            (run, entry),
        ).fetchone() == (1,)
    response = client.get(
        "/api/" + path, headers={"Authorization": "Bearer " + team["owner"]}
    )
    assert response.status_code == 404
    assert set(response.json()) == {"detail"} and "NOT_RUN" not in response.text
    assert post(f"runs/{source}/proposals/{entry}", method="GET")["n"] == 3
