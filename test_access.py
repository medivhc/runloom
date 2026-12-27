import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
import api_policy


@pytest.fixture()
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "access_lab", Path(__file__).with_name("app.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = TestClient(module.app)

    def call(op, actor="owner", status=200, method="POST", **body):
        response = client.request(
            method,
            "/api/" + op,
            headers={"Authorization": "Bearer " + module.team[actor]},
            json=body if method == "POST" else None,
        )
        assert response.status_code == status, response.text[:200]
        return response.json()

    return call, client, module.team


def create(post, title="first"):
    return post("tasks", title=title, project="dev", eta=1, grade="S")


def claim(post):
    create(post)
    post("heartbeat", "worker", projects=["dev"], routes={"default": "demo"})
    job = post("claim", "worker", projects=["dev"])
    return dict(
        run=job["run"],
        lease=job["lease"],
        model="demo",
        session="unique",
        verdict="PASS",
    )


def test_limits_and_permissions(api):
    post, client, team = api
    job = claim(post)
    size = api_policy.REPORT_LIMIT
    for report in ("x" * (2 * 1024**2), "界" * (size // 3 + 1)):
        post("result", "worker", 413, report=report, **job)
    text = "private_evidence".ljust(size, "x")
    post("result", "worker", report=text, **job)
    path = "runs/" + job["run"]
    for role in ("viewer", "owner", "member"):
        state = post("state", role, method="GET")
        assert "private_evidence" not in json.dumps(state)
        event = state["runs"][0]["history"][0]
        assert event["report_chars"] == size and "report" not in event
    post(path, "viewer", 403, method="GET")
    post("viewer-access", "member", 403, allow=True)
    post("viewer-access", allow=True)
    assert post(path, "viewer", method="GET")["history"][0]["report"] == text
    post("viewer-access", allow=False)
    post(path, "viewer", 403)
    headers = {
        "Authorization": "Bearer " + team["owner"],
        "Content-Type": "application/json",
    }
    for extra, expected in ((0, 200), (1, 413)):
        payload = b'{"x":""}' + b" " * (api_policy.INGEST_LIMIT - 8 + extra)
        r = client.post(
            "/api/ingest/test",
            headers=headers,
            content=iter([payload[:60], payload[60:]]),
        )
        assert r.status_code == expected


def test_types_auth_and_order(api):
    post, client, _ = api
    assert (
        client.get(
            "/api/state", headers=[(b"authorization", b"Bearer \xc3\xa9")]
        ).status_code
        == 401
    )
    for patch in (
        dict(eta=True),
        dict(title="password=demo"),
        dict(project="token=demo"),
    ):
        post(
            "tasks",
            "owner",
            422,
            **(dict(title="x", project="demo", eta=1, grade="S") | patch),
        )
    a, b = create(post), create(post, "second")
    pin = f"queue/{b}/pin-next"
    post(pin, "owner", 409)
    post(pin, before=[a, b])
    post(f"queue/{a}/pin-next", "owner", 409, before=[a, b])
    assert [t["id"] for t in post("queue")] == [b, a]


@pytest.mark.parametrize("cost", [8, 9.5])
def test_window(api, cost):
    post, _, _ = api
    reset = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    post("quota", "member", 403, limit=10, reset=reset)
    post("quota", "owner", 422, limit=True, reset=reset)
    post("quota", "owner", 422, limit=10, reset="2001-01-01T00:00:00Z")
    post("quota", limit=10, reset=reset)
    job = claim(post)
    for amount, code in [(True, 422), (cost, 200)]:
        post(
            "result",
            "worker",
            code,
            report="ok",
            usage=dict(input=1, output=1, usd=amount),
            **job,
        )
    window = post("state")["quota"]
    assert window["percent"] == cost * 10 and window["missing"] == 0
    post("quota", limit=10, reset=reset)
    assert post("state")["quota"]["used"] == 0
