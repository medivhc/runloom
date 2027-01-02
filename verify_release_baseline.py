"""Reproducible offline checks for the single-instance release baseline."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent


def verify(root=ROOT):
    root = Path(root)
    compose = (root / "compose.yaml").read_text(encoding="utf-8")
    caddy = (root / "deploy" / "Caddyfile.example").read_text(encoding="utf-8")
    checks = {
        "loopback_only": 'ports: ["127.0.0.1:8080:8000"]' in compose
        and "0.0.0.0" not in compose,
        "read_only": "read_only: true" in compose,
        "cap_drop": "cap_drop: [ALL]" in compose,
        "no_new_privileges": "no-new-privileges:true" in compose,
        "tls_proxy": "reverse_proxy 127.0.0.1:8080" in caddy and "tls " in caddy,
        "admission_gate": (root / "release_admission.py").is_file()
        and "release_admission" in (root / "release_pilot.py").read_text(encoding="utf-8"),
        "rollback_drill": (root / "verify_rollback.py").is_file(),
        "endurance_24h_72h": "--hours" in (root / "verify_endurance.py").read_text(encoding="utf-8")
        and "72" in (root / "RELEASE.md").read_text(encoding="utf-8"),
    }
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        raise AssertionError("发布基线检查失败：" + ", ".join(failed))
    return checks


if __name__ == "__main__":
    import json

    print(json.dumps(verify(), ensure_ascii=False, indent=2))
