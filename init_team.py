"""Provision one owner, eight members and one viewer without rotating existing tokens."""

import json
import os
import secrets
from pathlib import Path

os.umask(0o077)
root = Path(os.getenv("DATA", "data"))
root.mkdir(exist_ok=True)
path = root / "team.json"
team = json.loads(path.read_text()) if path.exists() else {}
for role in ["owner", "member", "viewer", "worker", "collector:web", "coordinator", "reviewer"] + [
    f"member:{i:02d}" for i in range(2, 9)
]:
    team.setdefault(role, secrets.token_urlsafe(32))
tmp = root / "team.json.new"
with tmp.open("x") as f:
    json.dump(team, f, indent=2)
tmp.replace(path)
