"""Race the real API on one disposable SQLite ledger, not a simulated lock."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from test_access import api
from test_proposal_followup import followup, pending_followup


def race(api, key, requests):
    _, client, team = api
    gate = Barrier(len(requests))

    def send(request):
        op, body = request
        gate.wait(timeout=10)
        return client.post(
            f"/api/decisions/{key}/{op}",
            json=body,
            headers={"Authorization": "Bearer " + team["owner"]},
        )

    with ThreadPoolExecutor(len(requests)) as pool:
        responses = list(pool.map(send, requests))
    assert sorted(r.status_code for r in responses) == [200, 409]
    return next(i for i, r in enumerate(responses) if r.status_code == 200)


def test_one_reservation_wins_and_blocks_direct_and_mismatched_writes(
    api, pending_followup
):
    post, focus, key, run = pending_followup
    path = f"decisions/{key}/"
    lookup = f"runs/{run}/decision-status/{key}"
    choices = ("approve", "drop")
    winner = race(
        api, key, [("reserve", dict(choice=c, run=run, version="")) for c in choices]
    )
    guard = post(lookup, method="GET")["guard"]
    version = guard["version"]
    assert guard["choice"] == choices[winner] and guard["actor"] == "owner"
    assert post(focus, method="GET")["decision_page"]["item"]["guard"] == guard
    for suffix in ("", "?limit=10"):
        assert (
            next(d for d in post("state" + suffix)["decisions"] if d["id"] == key)[
                "guard"
            ]
            == guard
        )
        viewer = post("state" + suffix, "viewer")
        assert all("guard" not in d for d in viewer["decisions"])
        assert not any(
            e["event"] == path + "reserve" and e["detail"] in choices
            for e in viewer["events"]
        )
    api[2]["owner:other"] = "isolated-other"
    body = dict(choice=choices[winner], version=version)
    post(path + "resolve", "owner:other", 409, **body)
    post(path + "resolve", status=409, choice=choices[winner])
    post(path + "resolve", status=409, choice=choices[1 - winner], version=version)
    post(path + "resolve", status=409, choice=choices[winner], version="invalid")
    assert post(lookup, method="GET")["choice"] is None
    race(api, key, [("resolve", body), ("resolve", body)])
    post(path + "cancel", status=409, run=run, version=version, confirm=True)
    assert post(lookup, method="GET")["choice"] == choices[winner]
    assert sum(e["event"] == path + "resolve" for e in post("state")["events"]) == 1


def test_cancel_invalidates_delayed_requests_and_stale_cancel(pending_followup):
    post, _, key, run = pending_followup
    path = f"decisions/{key}/"
    old = post(path + "reserve", run=run, version="", choice="approve")["version"]
    cancel = dict(run=run, version=old, confirm=True)
    post(path + "cancel", **cancel)
    receipt = post(f"runs/{run}/decision-status/{key}", method="GET")
    assert receipt["choice"] is None and receipt["guard"]["actor"] is None
    post(path + "resolve", status=409, version=old, choice="approve")
    post(path + "resolve", status=409, choice="approve")
    post(path + "reserve", status=409, run=run, version="", choice="approve")
    new = post(
        path + "reserve", run=run, version=receipt["guard"]["version"], choice="drop"
    )
    post(path + "cancel", status=409, **cancel)
    post(path + "resolve", status=409, version=old, choice="approve")
    assert post("runs/" + run)["status"] == "awaiting_decision"
    post(path + "resolve", version=new["version"], choice="drop")
    assert post(f"runs/{run}/decision-status/{key}", method="GET")["choice"] == "drop"


def test_cancel_and_commit_are_mutually_exclusive(api, pending_followup):
    post, _, key, run = pending_followup
    path = f"decisions/{key}/"
    version = post(path + "reserve", run=run, version="", choice="approve")["version"]
    winner = race(
        api,
        key,
        [
            ("cancel", dict(version=version, run=run, confirm=True)),
            ("resolve", dict(version=version, choice="approve")),
        ],
    )
    receipt = post(f"runs/{run}/decision-status/{key}", method="GET")
    assert receipt["choice"] == (None if winner == 0 else "approve")
    events = [
        e
        for e in post("state")["events"]
        if e["event"] in (path + "cancel", path + "resolve")
    ]
    assert [e["event"] for e in events] == [
        path + ("cancel" if winner == 0 else "resolve")
    ]


def test_owner_only_exact_run_and_explicit_cancellation(pending_followup):
    post, _, key, run = pending_followup
    path = f"decisions/{key}/"
    for actor in ("member", "viewer", "worker", "coordinator"):
        post(path + "reserve", actor, 403, run=run, version="", choice="drop")
        post(path + "cancel", actor, 403, run=run, version="", confirm=True)
    post(path + "reserve", status=409, run="other", version="", choice="drop")
    post(path + "reserve", status=409, run=run, version="", choice="request_fix")
    guard = post(path + "reserve", run=run, version="", choice="approve")
    post(
        path + "cancel", status=409, run="other", version=guard["version"], confirm=True
    )
    for confirm in (False, 1, "yes", None):
        post(
            path + "cancel",
            status=409,
            run=run,
            version=guard["version"],
            confirm=confirm,
        )
    assert post(f"runs/{run}/decision-status/{key}", method="GET")["guard"] == guard


def test_worker_can_lose_capability_before_commit(pending_followup):
    post, _, key, run = pending_followup
    path = f"decisions/{key}/"
    guard = post(path + "reserve", run=run, version="", choice="approve")
    post(
        "heartbeat",
        "worker",
        projects=["core"],
        phases=["evidence"],
        routes={"default": "develop"},
    )
    post(path + "resolve", status=409, choice="approve", version=guard["version"])
    receipt = post(f"runs/{run}/decision-status/{key}", method="GET")
    assert receipt["choice"] is None and receipt["guard"] == guard
    assert post("runs/" + run)["status"] == "awaiting_decision"
    post(path + "cancel", run=run, version=guard["version"], confirm=True)
