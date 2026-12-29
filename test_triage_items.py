"""Cross-check explicit review dispositions using synthetic reports and a temporary API."""

import json
from urllib.error import HTTPError

import pytest

import delivery
import go_review
import worker
from test_evolution import board
from test_submissions import claim, prepare, submit
from verdicts import triage_open


@pytest.mark.parametrize(
    "items,opened",
    [
        ("- [ ] check retry\n- [x] verified\n- [ ] second", 2),
        ("* [X] fixed\n+ [closed] resolved", 0),
        ("1. OPEN: A\n2. CLOSED: B\n3. [OPEN] C", 2),
        ("- 开放项：重试失败\n- 已关闭：空值", 1),
        (
            "| Id | Status | Finding |\n|---|---|---|\n|1|OPEN|retry|\n|2|CLOSED|open file|",
            1,
        ),
        ("编号 | 状态 | 建议\n---|---|---\n一 | 已处理 | 核对\n二 | 待决策 | 说明", 1),
        ("- [ ] A\n\n|状态|问题|\n|---|---|\n|开放|B|", 2),
    ],
)
def test_review_count_matches_structured_items(items, opened):
    assert triage_open(f"TRIAGE: open={opened}\n{items}") == opened
    assert triage_open(f"## TRIAGE\r\n开放项：{opened}\r\n{items}") == opened
    assert triage_open(f"TRIAGE: open={opened + 1}\n{items}") is None
    if opened:
        assert triage_open(f"TRIAGE: open=0\n{items}") is None


@pytest.mark.parametrize(
    "report,expected",
    [
        ("TRIAGE: open=0", 0),
        ("TRIAGE: open=0\n- [OPEN](docs/issue.md)\n- [OPEN][link]", 0),
        ("TRIAGE: open=0\n---\n- [ ] next section", 0),
        ("TRIAGE: open=0\n| id | Status |\n|--|--|\n| A\\|B | OPEN |", None),
        ("TRIAGE: open=0\n~~~md\n- [ ] ignored\n~~~\n- [ ] real", None),
        ("## TRIAGE\nOPEN: 2\nSee pending follow-up.", 2),
        ("## TRIAGE：\r\n开放项：3", 3),
        ("- [ ] outside\nTRIAGE: open=0\n## Tests\n- [ ] outside", 0),
        ("TRIAGE: open=0\n- Open file safely.\n- No OPEN items.\n讨论开放项。", 0),
        ("TRIAGE: open=0\n> - OPEN: quoted\n~~~md\n- [ ] example\n~~~", 0),
        ("TRIAGE: open=0\n```md\nTRIAGE: open=1\n- [ ] demo\n```", 0),
        ("TRIAGE: open=0\n| Path | Notes |\n|---|---|\n|OPEN|not a state|", 0),
        ("## TRIAGE\n- [ ] issue\nTRIAGE: open=0", None),
        ("TRIAGE: open=1\n- [x] done", None),
        ("TRIAGE: open=0\n- [ ] item\n## Tests\n- [x] unrelated", None),
        ("TRIAGE: open=0\nTRIAGE: open=1", None),
        ("```md\nTRIAGE: open=0\n```", None),
    ],
)
def test_only_explicit_triage_entries_count(report, expected):
    assert triage_open(report) == expected


def test_api_rejects_conflict_without_consuming_lease_or_receipt(board):
    submit(board, prepare(board), "dev")
    job = claim(board, "review")
    receipt = "a" * 32
    bad = "TRIAGE: open=0\n- [ ] unresolved"
    for _ in range(2):
        submit(board, job, "peer", report=bad, delivery=receipt, code=422)
    state = board("state")
    assert not state["decisions"] and len(state["runs"][0]["history"]) == 1
    fixed = "TRIAGE: open=1\n- [ ] unresolved"
    for _ in range(2):
        submit(board, job, "peer", report=fixed, delivery=receipt)
    state = board("state")
    assert len(state["runs"][0]["history"]) == 2
    assert len(state["decisions"]) == 1
    assert "1 个开放项" in state["decisions"][0]["reason"]


def test_worker_replaces_mismatch_before_staging(board, tmp_path, monkeypatch):
    submit(board, prepare(board), "dev")
    job = claim(board, "review")
    cfg = dict(
        projects={"demo": tmp_path},
        routes={"default": dict(adapter="go-review", model="peer")},
        public_review_projects=["demo"],
    )
    monkeypatch.setattr(worker, "git", lambda *args: "fixture")
    monkeypatch.setattr(worker, "credential", lambda: "")
    monkeypatch.setattr(
        go_review,
        "review",
        lambda *args: (
            dict(verdict="PASS", report="TRIAGE: open=0\n- [ ] disputed"),
            "review",
        ),
    )
    result = worker.execute(job, cfg, tmp_path)
    assert result["verdict"] == "BLOCKED" and "与条目一致" in result["report"]
    assert "disputed" not in result["report"] and triage_open(result["report"]) == 1
    (rejected,) = (tmp_path / job["run"]).glob("*.triage-rejected-*.json")
    assert rejected.stat().st_mode & 0o777 == 0o600
    assert json.loads(rejected.read_text()) == {
        "verdict": "PASS", "report": "TRIAGE: open=0\n- [ ] disputed"
    }
    staged = delivery.stage(tmp_path / job["run"], job, result, "fixture")
    delivery.send(
        staged, "fixture", worker.files, lambda op, b: board(op, "worker", **b)
    )
    assert not staged.exists()
    assert board("state")["decisions"][0]["target"] == "review"


def test_legacy_rejected_packet_is_isolated(board, tmp_path):
    submit(board, prepare(board), "dev")
    job = claim(board, "review")
    folder = tmp_path / job["run"]
    folder.mkdir()
    result = dict(
        run=job["run"],
        lease=job["lease"],
        model="peer",
        session="review",
        verdict="PASS",
        report="TRIAGE: open=0\n- [OPEN] unresolved",
    )
    staged = delivery.stage(folder, job, result, "fixture")

    def rejected(op, body):
        board(op, "worker", 422, **body)
        raise HTTPError("fixture", 422, "rejected", {}, None)

    delivery.send(staged, "fixture", worker.files, rejected)
    assert not staged.exists()
    (rejected_file,) = folder.glob("unconfirmed-*.json")
    assert json.loads(rejected_file.read_bytes())["body"]["report"] == result["report"]
    corrected = delivery.stage(
        folder, job, {**result, "report": "TRIAGE: open=0\n- [x] fixed"}, "fixture"
    )
    delivery.send(
        corrected, "fixture", worker.files, lambda op, b: board(op, "worker", **b)
    )
    assert not corrected.exists()
    assert claim(board, "evidence")["history"][-1]["triage_open"] == 0


@pytest.mark.parametrize(
    "report,expected",
    [
        ("TRIAGE: open=0\n----\n- [ ] next section", 0),
        ("TRIAGE: open=0\n* * * *\n- [ ] next section", 0),
        ("TRIAGE: open=0\n_ _ _\n- [ ] next section", 0),
        ("TRIAGE: open=0\nTRIAGE: open=-1", None),
        ("TRIAGE: open=0\nTRIAGE: open=abc", None),
        ("TRIAGE: open=0\n## TRIAGE\nOPEN: 123456789", None),
        ("TRIAGE: open=0\n## TRIAGE\n开放项：-1", None),
        ("TRIAGE: open=0\nTRIAGE: open", None),
        ("TRIAGE: open=0\n- **OPEN:** unresolved", None),
        ("TRIAGE: open=0\n- **OPEN**: unresolved", None),
        ("TRIAGE: open=1\n- **[ ]** unresolved", 1),
        ("TRIAGE: open=0\n- **[OPEN](docs.md)** link", 0),
        ("TRIAGE: open=0\n- OPEN file is safe\n- **Open file safely**", 0),
        ("TRIAGE: open=0\n    - [ ] indented code\n    TRIAGE: open=1", 0),
        ("TRIAGE: open=0\n\t- [ ] indented code", 0),
        ("TRIAGE: open=0\n   - [ ] explicit entry", None),
        ("TRIAGE: open=0\n````md\n```\n- [ ] code\n````", 0),
        ("## TRIAGE ###\nOPEN: 1\n- [ ] actual", 1),
        ("TRIAGE: open=1\n|ID|**Status**|\n|---|---|\n|A\\|B|**OPEN**|", 1),
        ("TRIAGE: open=1\n|ID|State|\n|---|---|\n|A\\\\|OPEN|", 1),
        ("TRIAGE: open=0\n|ID|Status|\n|---|---|\n|A\\|B|OPEN|", None),
        ("TRIAGE: open=0\n|ID|Status|\n|---|---|\n|A|UNKNOWN|", None),
        ("TRIAGE: open=0\n|ID|Status|\n|---|---|\n|A|OPEN|extra|", None),
        ("TRIAGE: open=0\n|ID|Status|\n|A|OPEN|", None),
        ("TRIAGE: open=0\n|Status|State|\n|---|---|\n|CLOSED|OPEN|", None),
        ("TRIAGE: open=0\n|Path|Note|\n|---|---|\n|OPEN|regular data|", 0),
    ],
)
def test_review_adversarial_markdown(report, expected):
    assert triage_open(report) == expected


def test_api_rejects_invalid_duplicate_without_advancing(board):
    submit(board, prepare(board), "dev")
    job = claim(board, "review")
    submit(board, job, "peer", report="TRIAGE: open=0\nTRIAGE: open=-1", code=422)
    assert len(board("state")["runs"][0]["history"]) == 1
    submit(board, job, "peer", report="TRIAGE: open=0\n- **CLOSED:** fixed")
    assert claim(board, "evidence")["history"][-1]["triage_open"] == 0


@pytest.mark.parametrize(
    "prose",
    [
        "TRIAGE: OPEN discussion continues",
        "## TRIAGE\nOPEN discussion continues",
        "TRIAGE: 开放项 仍在讨论",
        "## TRIAGE\n开放项 仍在讨论",
    ],
)
def test_count_label_in_prose_is_not_a_second_declaration(prose):
    assert triage_open(prose) is None
    assert triage_open(prose + "\nTRIAGE: open=0") == 0
    assert triage_open("TRIAGE: open=0\n" + prose) == 0
    assert triage_open("TRIAGE: open=0\n" + prose + "\n- [ ] pending") is None


def test_prose_does_not_override_review_guards(board):
    submit(board, prepare(board), "dev")
    job = claim(board, "review")
    report = "TRIAGE: OPEN discussion continues\nTRIAGE: open=0"
    for invalid in ("open", "open 2", "open=-1", "open=abc", "开放项：2"):
        submit(board, job, "peer", report=report + "\nTRIAGE: " + invalid, code=422)
    submit(board, job, "peer", report=report)
    assert claim(board, "evidence")["history"][-1]["triage_open"] == 0
