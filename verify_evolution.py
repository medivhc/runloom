"""Export isolated test traces. All identities and phase results here are fixtures."""

from pathlib import Path
import tempfile
import json
import pytest
from test_evolution import board, test_real_experiment, test_knowledge_release


def trace(case):
    with tempfile.TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as env:
        env.setenv("RUNLOOM_OPERATOR", "0")
        env.setenv("RUNLOOM_WEB_ONLY", "0")
        root = Path(tmp)
        post = board.__wrapped__(root, env)
        transitions = []
        def tracked(path, *args, **kwargs):
            result = post(path, *args, **kwargs)
            if path == "state":
                for proposal in result["evolution"]["proposals"]:
                    if proposal["kind"] != "experiment":
                        continue
                    point = {k: proposal.get(k) for k in ("status", "baseline", "observed", "excluded", "reason")}
                    if not transitions or transitions[-1] != point:
                        transitions.append(point)
            return result

        if case == "knowledge":
            test_knowledge_release(post, root)
            release = json.loads(
                (root / "repo/docs/knowledge/runloom.json").read_text()
            )
        else:
            test_real_experiment(tracked, case == "reverted", case)
            release = None
        state = tracked("state")
        data = state["evolution"]
        return dict(
            case=case,
            kind="simulated",
            transitions=transitions,
            release=release,
            proposals=data["proposals"],
            versions=data["versions"],
            feedback=data["counts"],
            diagnostics=data["diagnostics"],
            audit=[
                e
                for e in reversed(state["events"])
                if "知识" in e["event"] or "提案" in e["event"]
            ],
        )


if __name__ == "__main__":
    print(
        json.dumps(
            [trace(c) for c in ("reverted", "retained", "knowledge")],
            ensure_ascii=False,
            indent=2,
        )
    )
