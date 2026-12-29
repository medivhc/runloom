"""Independent server-side model route configuration.

This pins authorized model labels, not proof of provider invocation. The trusted
operator owns the policy file; workers never write it through the API.
"""

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path

import evolution


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate route policy key")
        result[key] = value
    return result


def valid_model_label(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 128
        and value == value.strip()
        and value.isprintable()
        and evolution.clean(value, 128)
        and not value.startswith(("oc_sk_", "ghp_", "sk-"))
    )


@dataclass(frozen=True)
class RoutePolicy:
    mode: str
    workers: dict
    explicit: bool

    @property
    def digest(self):
        encoded = json.dumps(
            {"mode": self.mode, "workers": self.workers},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        return hashlib.sha256(encoded).hexdigest()

    @property
    def enforced(self):
        return self.mode == "server-pinned"

    def expected(self, actor, phase):
        routes = self.workers.get(actor, {})
        return routes.get(phase, routes.get("default"))

    def allows(self, actor, reported):
        return not self.enforced or self.workers.get(actor) == reported

    def eligible(self, q, actor, ttl):
        if not self.enforced:
            return True
        row = q("select seen,routes from agents where name=?", (actor,)).fetchone()
        return bool(
            row
            and row["seen"] is not None
            and time.time() - row["seen"] < ttl
            and self.allows(actor, json.loads(row["routes"]))
        )


def load(path: Path, actors, phases):
    if not path.exists() and not path.is_symlink():
        return RoutePolicy("worker-reported", {}, False)
    try:
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("route policy too large")
        data = json.loads(raw, object_pairs_hook=_object)
        if (
            not isinstance(data, dict)
            or set(data) != {"version", "mode", "workers"}
            or type(data["version"]) is not int
            or data["version"] != 1
            or not isinstance(data["workers"], dict)
            or data["mode"] not in ("server-pinned", "worker-reported")
        ):
            raise ValueError("invalid route policy")
        workers = data["workers"]
        if data["mode"] == "worker-reported":
            if workers:
                raise ValueError("legacy mode must have no pinned workers")
        elif set(workers) != set(actors) or not all(
            isinstance(routes, dict)
            and "default" in routes
            and set(routes) <= set(phases) | {"default"}
            and all(valid_model_label(model) for model in routes.values())
            for routes in workers.values()
        ):
            raise ValueError("route policy must bind every authenticated worker")
        return RoutePolicy(data["mode"], workers, True)
    except (OSError, ValueError, TypeError):
        # Never include the raw file or labels in error output.
        raise RuntimeError("Invalid trusted-routes.json; check operator configuration") from None


def init(q, policy):
    q(
        """create table if not exists route_policy_state(
           singleton integer primary key check(singleton=1),
           mode text not null,digest text not null)"""
    )
    old = q("select mode,digest from route_policy_state where singleton=1").fetchone()
    if old and old["mode"] == "server-pinned" and not policy.explicit:
        raise RuntimeError("Missing trusted-routes.json; explicit operator downgrade required")
    if old and old["digest"] == policy.digest:
        return
    changed = policy.enforced or bool(old and old["mode"] == "server-pinned")
    if changed:
        if q("select 1 from runs where lease is not null limit 1").fetchone():
            raise RuntimeError("Drain existing leases before changing route authorization")
        # Claiming after a policy change requires fresh matching registration.
        q("update agents set seen=null,projects='[]',routes='{}'")
    q(
        "insert or replace into route_policy_state values(1,?,?)",
        (policy.mode, policy.digest),
    )

def current(q, policy):
    row = q("select digest from route_policy_state where singleton=1").fetchone()
    return bool(row and row["digest"] == policy.digest)
