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
