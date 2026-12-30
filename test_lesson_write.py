"""A review may land after the last automatic inbox read but before POST."""

import json
import sqlite3
from urllib.error import HTTPError

import pytest

import coordinator
import evolution
from test_access import api
from test_evolution import complete
from test_review_signals import review


@pytest.mark.parametrize(
    "change", ["changes", "triage", "damaged", "scope", "full", "stale"]
)
def test_automatic_lesson_rechecked_in_write_transaction(
    api, tmp_path, monkeypatch, change
):
    post, client, team = api
    monkeypatch.setattr(evolution, "LIMIT", 1)

    def submit(path, actor="owner", **body):
        if path == "result" and body["model"] == "develop":
            body["report"] = "LESSON: first lesson"
        return post(path, actor, **body)

    run = complete(submit)["run"]
    manual = dict(run=run, kind="knowledge", n=1, summary="first lesson")
    codes = []

    def intervene():
        if change in ("scope", "full"):
            other = manual | dict(scope="Login")
            if change == "full":
                other["summary"] = "another idea"
            post("evolution/propose", "member", **other)
            return
        with sqlite3.connect(tmp_path / "state.db") as db:
            history = json.loads(
                db.execute("select history from runs where id=?", (run,)).fetchone()[0]
            )
            if change == "stale":
                history[0]["report"] = "LESSON: changed"
            else:
                stage = review("PASS") if change == "triage" else review()
                history.append(stage)
                evolution.capture(db.execute, run, len(history), stage)
                if change == "damaged":
                    db.execute(
                        "update captures set digest='bad' where run=? and n=?",
                        (run, len(history)),
                    )
            db.execute(
                "update runs set history=? where id=?", (json.dumps(history), run)
            )

    def call(path, body=None):
        if path != "evolution/propose":
            return post(path, "coordinator", **(body or {}))
        intervene()
        response = client.post(
            "/api/" + path,
            json=body,
            headers={"Authorization": "Bearer " + team["coordinator"]},
        )
        codes.append(response.status_code)
        if response.is_error:
            raise HTTPError(
                path, response.status_code, "rejected", response.headers, None
            )
        return response.json()

    coordinator.cycle(call)
    expected = 200 if change == "damaged" else 409
    assert codes == [expected]
    rows = post("state")["evolution"]["proposals"]
    assert len(rows) == int(change in ("damaged", "scope", "full"))
    if change in ("scope", "full"):
        assert rows[0]["scope"] == "Login"
    if change in ("changes", "triage"):
        key = post("evolution/propose", "coordinator", **manual)
        assert post("evolution/propose", "member", **manual) == key
    assert not post("queue")


@pytest.mark.parametrize("damage", ["foreign-task", "duplicate-forward", "missing-run"])
@pytest.mark.parametrize("existing", [False, True])
def test_automatic_provenance_requires_matching_current_task(api, tmp_path, damage, existing):
    post, _, _ = api

    def submit(path, actor="owner", **body):
        if path == "result" and body["model"] == "develop":
            body["report"] = "LESSON: original lesson"
        return post(path, actor, **body)

    run = complete(submit)["run"]
    other = complete(post)["run"]
    idea = dict(
        kind="knowledge", run=run, n=1, summary="original lesson", automatic_lesson=True
    )
    if existing:
        key = post("evolution/propose", "coordinator", **idea)
        assert post("evolution/propose", "coordinator", **idea) == key
    before = post("state")["evolution"]["proposals"]
    with sqlite3.connect(tmp_path / "state.db") as db:
        if damage in ("foreign-task", "duplicate-forward"):
            other_task = db.execute("select id from tasks where run=?", (other,)).fetchone()[0]
            db.execute("update tasks set project='foreign' where id=?", (other_task,))
            db.execute("update runs set task=? where id=?", (other_task, run))
            if damage == "duplicate-forward":
                db.execute("update tasks set run=? where id=?", (run, other_task))
                # The initial lookup still selects the original project's row.
                assert db.execute(
                    "select project from tasks where run=?", (run,)
                ).fetchone()[0] == "core"
        else:
            db.execute("delete from runs where id=?", (run,))
    post("evolution/propose", "coordinator", 409, **idea)
    assert post("state")["evolution"]["proposals"] == before
    if existing:
        # Manual/MCP retries intentionally keep the existing contract.
        manual = {k: v for k, v in idea.items() if k != "automatic_lesson"}
        assert post("evolution/propose", "coordinator", **manual) == key
        post(f"runs/{run}/proposals/{key}", status=404, method="GET")


def test_automatic_retry_rejects_existing_proposal_from_stale_project(api, tmp_path):
    post, _, _ = api

    def submit(path, actor="owner", **body):
        if path == "result" and body["model"] == "develop":
            body["report"] = "LESSON: original lesson"
        return post(path, actor, **body)

    run = complete(submit)["run"]
    idea = dict(
        kind="knowledge", run=run, n=1, summary="original lesson", automatic_lesson=True
    )
    key = post("evolution/propose", "coordinator", **idea)
    assert post("evolution/propose", "coordinator", **idea) == key
    before = post("state")["evolution"]["proposals"]
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update tasks set project='foreign' where run=?", (run,))
    post("evolution/propose", "coordinator", 409, **idea)
    assert post("state")["evolution"]["proposals"] == before
    manual = {k: v for k, v in idea.items() if k != "automatic_lesson"}
    assert post("evolution/propose", "coordinator", **manual) == key
    post(f"runs/{run}/proposals/{key}", status=404, method="GET")
