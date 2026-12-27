"""Read-only localhost concurrency and authorization checks for the ten-seat pilot."""

from concurrent.futures import ThreadPoolExecutor
import json
import urllib.request
import urllib.error
from pathlib import Path

team = json.loads(Path("data/team.json").read_text())
people = [a for a in team if a.split(":")[0] in ("owner", "member", "viewer")]
assert len(people) == 10 and len(set(team.values())) == len(team)


def probe(a):
    r = urllib.request.Request(
        "http://127.0.0.1:8080/api/state",
        headers={"Authorization": "Bearer " + team.get(a, "invalid")},
    )
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            r, timeout=10
        ) as response:
            d = json.load(response)
            assert a in people and d["actor"] == a
            return d["sources"]
    except urllib.error.HTTPError as e:
        assert e.code == (401 if a not in team else 403) and a not in people


with ThreadPoolExecutor(10) as pool:
    results = list(pool.map(probe, people * 3))
for a in ["coordinator", "worker", "collector:web", "invalid"]:
    probe(a)
print(len(results), "authenticated reads; restricted identities rejected;", results[0])
