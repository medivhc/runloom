"""Two-module proof with a disposable Git repo, API, independent tests and no pilot writes."""

import argparse
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from fastapi.testclient import TestClient
import go_review
import worker


def setup(root, image):
    repo = root / "demo"
    repo.mkdir()
    worker.git(repo, "init", "-q")
    worker.git(repo, "config", "user.name", "Demo")
    worker.git(repo, "config", "user.email", "demo@example.org")
    pkg = repo / "pricing"
    pkg.mkdir()
    (pkg / "money.py").write_text("def format_amount(value):\n    return str(value)\n")
    (pkg / "invoice.py").write_text(
        'from pricing.money import format_amount\n\ndef invoice(value):\n    return "Total " + format_amount(value)\n'
    )
    worker.git(repo, "add", "pricing")
    worker.git(repo, "commit", "-qm", "fixture")
    regression = root / "regression.py"
    acceptance = root / "acceptance.py"
    regression.write_text(
        'from pricing.money import format_amount\nfrom pricing.invoice import invoice\nassert format_amount(3) == "3" and invoice(3) == "Total 3"\nprint("ACCEPTANCE_OK")\n'
    )
    acceptance.write_text(
        'from pricing.money import format_amount\nfrom pricing.invoice import invoice\nfor n in [1.5,0.0,-3.25,4.995]:\n    assert format_amount(n) == f"{n:.2f}"\n    assert invoice(n) == f"USD {n:.2f}"\nprint("ACCEPTANCE_OK")\n'
    )
    policy = dict(
        files=["pricing/money.py", "pricing/invoice.py"],
        image=image,
        regression=str(regression),
        acceptance=str(acceptance),
        revision=worker.git(repo, "rev-parse", "HEAD").strip(),
    )
    route = dict(adapter="go-project", model=go_review.route)
    peer = dict(adapter="go-project", model=go_review.alternate)
    return dict(
        projects=dict(demo=repo),
        public_review_projects=["demo"],
        project_edits=dict(demo=policy),
        routes={
            "default": route,
            "review": peer,
            "re-verify": peer,
            "contract-review": peer,
        },
    )


def generate(*args):
    return json.dumps(
        {
            "pricing/money.py": {
                "before": "return str(value)",
                "after": 'return f"{value:.2f}" if isinstance(value, float) else str(value)',
            },
            "pricing/invoice.py": {
                "before": 'return "Total " + format_amount(value)',
                "after": 'return ("USD " if isinstance(value, float) else "Total ") + format_amount(value)',
            },
        }
    ), "dev"


def review(phase, *args):
    return dict(verdict="PASS", report="Fixture\nTRIAGE: open=0"), phase


def verify(image, live):
    if live:
        for model in (go_review.route, go_review.alternate):
            go_review.preflight(model)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = setup(root, image)
        os.environ.update(
            DATA=str(root / "service"),
            RUNLOOM_OPERATOR="0",
            RUNLOOM_WEB_ONLY="0",
            RUNLOOM_LEASE_TTL="900",
        )
        import app

        with TestClient(app.app) as client:

            def post(op, role="worker", **data):
                r = client.post(
                    "/api/" + op,
                    json=data,
                    headers={"Authorization": "Bearer " + app.team[role]},
                )
                r.raise_for_status()
                return r.json()

            post("heartbeat", **worker.capabilities(cfg))
            post(
                "tasks",
                "owner",
                project="demo",
                grade="S",
                eta=10,
                title='修改 pricing/money.py 中的 format_amount，float 类型使用 Python 的 .2f 格式，int 保持 str(value)。修改 pricing/invoice.py 的 invoice，float 前缀改为 "USD "，int 保留 "Total "。两者均调用 format_amount。支持负值与零。',
            )
            for phase in ["develop", "review", "evidence"]:
                job = post("claim", projects=["demo"])
                assert job and job["phase"] == phase
                result = worker.execute(job, cfg, root / "runs")
                post("result", **result)
                print(
                    json.dumps(
                        dict(
                            phase=phase,
                            verdict=result["verdict"],
                            model=result["model"],
                            usage=result.get("usage"),
                        )
                    ),
                    flush=True,
                )
                if result["verdict"] == "BLOCKED":
                    raise RuntimeError(result["report"][:240])
            folder = root / "runs" / job["run"]
            report = post("runs/" + job["run"], "owner")
            assert report["pending"][0]["target"] == "done"
            assert not any(h["weak"] for h in report["history"])
            proofs = [
                json.loads(f.read_text()) for f in sorted(folder.glob("*.proof.json"))
            ]
            assert len(proofs) == 3 and all(
                x["files"] == proofs[0]["files"] for x in proofs
            )
            assert not worker.git(cfg["projects"]["demo"], "status", "--porcelain")
            assert (
                len(
                    worker.git(
                        folder / "src",
                        "diff",
                        "--name-only",
                        (folder / "base").read_text(),
                    ).splitlines()
                )
                == 2
            )
            print(
                json.dumps(
                    dict(
                        mode="live" if live else "fixtures",
                        proof=proofs[-1],
                        pending="done",
                    )
                )
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    if args.live:
        verify(args.image, True)
    else:
        with patch("go_review.run", generate), patch("go_review.review", review):
            verify(args.image, False)
