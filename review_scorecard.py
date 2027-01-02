"""Ordinal review feedback. Scores never replace verdicts or independent gates."""
import hashlib
import json
import math

VERSION = 1
PHASES = ("contract-review", "review", "re-verify", "product-review")
DIMENSIONS = ("goal", "correctness", "maintainability", "safety", "performance", "evidence")
FIELDS = {"score", "basis", "evidence", "next", "metric"}


def plain(value, limit, *, empty=False):
    return (
        isinstance(value, str) and len(value) <= limit and
        (empty and value == "" or bool(value.strip()) and value.isprintable())
    )


def validate(card):
    def require(ok):
        if not ok:
            raise ValueError("Invalid review scorecard")

    require(isinstance(card, dict) and set(card) == {"version", "dimensions"}
            and type(card["version"]) is int and card["version"] == VERSION)
    dimensions = card["dimensions"]
    require(isinstance(dimensions, dict) and set(dimensions) == set(DIMENSIONS))
    for item in dimensions.values():
        require(isinstance(item, dict) and set(item) == FIELDS)
        score, basis, metric = item["score"], item["basis"], item["metric"]
        require(basis in ("measured", "reviewed", "not_run", "not_applicable"))
        require(plain(item["evidence"], 400) and plain(item["next"], 400, empty=True))
        if basis in ("not_run", "not_applicable"):
            require(score is None and metric is None)
        else:
            require(type(score) is int and 0 <= score <= 4)
        if basis == "measured":
            require(isinstance(metric, dict) and set(metric) == {"value", "unit", "source"})
            value = metric["value"]
            require(type(value) in (int, float) and -1e12 <= value <= 1e12
                    and math.isfinite(value) and plain(metric["unit"], 40)
                    and plain(metric["source"], 240))
        else:
            require(metric is None)
        if basis == "not_run" or (score is not None and score < 3):
            require(bool(item["next"].strip()))
    return card


def prompt():
    item = {"score": None, "basis": "not_run", "evidence": "缺少此维度的实际证据",
            "next": "补对应验证", "metric": None}
    shape = {"version": VERSION, "dimensions": {name: item for name in DIMENSIONS}}
    return (
        "\n在评审 JSON 中另加 review_scores，严格使用如下结构（示例全为未知，不要照抄评分）："
        + json.dumps(shape, ensure_ascii=False)
        + "\n维度 goal=目标满足度，correctness=功能正确性，maintainability=架构维护性，"
        "safety=安全可靠性，performance=性能资源，evidence=证据充分性。"
        "0明确不满足，1部分满足，2基本满足但存在证据或完整性缺口，"
        "3满足且独立验证，4有证据超出预设目标；未验证或不适用都写 null。"
        "basis 仅可 measured (实际提供测量), reviewed (证据审阅), not_run, not_applicable。"
        "measured 的 metric 必须是 {value:数值,unit:单位,source:证据位置}，其他 basis 为 null。"
        "引用真实证据而非声称运行过未知测试；低于3或未验证须写下一步 next，"
        "高分或不适用可为空。只用本轮材料，不输出凭据。"
        "这是评审诊断，不可替代原 verdict、开放项、独立验收和硬门禁。\n"
    )


def safe_text(card, clean):
    """Guard coordinator-facing text, including persisted historical input."""
    for item in card["dimensions"].values():
        if not clean(item["evidence"], 400) or (item["next"] and not clean(item["next"], 400)):
            return False
        metric = item["metric"]
        if metric and (not clean(metric["unit"], 40) or not clean(metric["source"], 240)):
            return False
    return True


def digest(card):
    return hashlib.sha256(json.dumps(card, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verified(card, expected):
    try:
        return validate(card) if digest(card) == expected else None
    except (ValueError, TypeError, RecursionError):
        return None


def gaps(q, clean):
    """Bounded recent diagnostic hints. Never auto-publish or change verdicts."""
    result = []
    rows = q("""select r.id,t.project,r.history from runs r
                join tasks t on t.id=r.task order by r.rowid desc limit 60""")
    for row in rows:
        try:
            history = json.loads(row["history"])
        except (TypeError, ValueError):
            continue
        if not isinstance(history, list) or any(not isinstance(h, dict) for h in history):
            continue
        seen = set()
        for n in range(len(history), 0, -1):
            h = history[n - 1]
            phase = h.get("phase")
            if phase not in PHASES or phase in seen:
                continue
            seen.add(phase)
            card = verified(h.get("review_scores"), h.get("review_scores_digest"))
            if card is None or not safe_text(card, clean):
                continue
            report = h.get("report")
            if not isinstance(report, str):
                continue
            try:
                report_digest = hashlib.sha256(report.encode()).hexdigest()
            except UnicodeError:
                continue
            capture = q("select digest,phase from captures where run=? and n=?",
                        (row["id"], n)).fetchone()
            if not capture or capture["digest"] != report_digest or capture["phase"] != phase:
                continue
            findings = []
            for name, item in card["dimensions"].items():
                score = item["score"]
                if item["basis"] == "not_run" or (score is not None and score < 3):
                    findings.append(dict(dimension=name, **item))
            if findings:
                result.append(dict(run=row["id"], project=row["project"], n=n,
                    phase=phase, reviewer=h.get("by"), model=h.get("model"),
                    weak=bool(h.get("weak")), version=VERSION,
                    report_digest=report_digest,
                    findings=findings))
                if len(result) >= 20:
                    return result
    return result

LABELS = dict(goal="目标满足度", correctness="功能正确性",
              maintainability="架构维护性", safety="安全可靠性",
              performance="性能资源", evidence="证据充分性")


def followups(q, clean, recent=None):
    """One conservative review-derived draft per finished run, never a task."""
    result = []
    seen = set()
    for gap in gaps(q, clean) if recent is None else recent:
        run = gap["run"]
        if run in seen or gap["weak"]:
            continue
        row = q("""select r.history,r.phase,t.status from runs r join tasks t
                   on t.run=r.id and t.id=r.task where r.id=?""", (run,)).fetchone()
        if not row or row["phase"] != "done" or row["status"] != "done":
            continue
        try:
            history = json.loads(row["history"])
        except (TypeError, ValueError):
            continue
        if not isinstance(history, list) or any(not isinstance(h, dict) for h in history):
            continue
        latest = next((n for n in range(len(history), 0, -1)
                       if history[n - 1].get("phase") in PHASES), None)
        if latest != gap["n"]:
            continue
        h = history[latest - 1]
        card = verified(h.get("review_scores"), h.get("review_scores_digest"))
        if card is None:
            continue
        # A low rating is only a hypothesis. Prefer explicit critical
        # shortfalls, then missing evidence, then other incomplete evidence.
        # The later owner decision still weighs value, cost and risk.
        priority = ("safety", "goal", "correctness", "evidence", "maintainability", "performance")

        def rank(item):
            score = item["score"]
            return (0 if score in (0, 1) else 1 if score is None else 2,
                    priority.index(item["dimension"]))

        item = min(gap["findings"], key=rank)
        dimension = item["dimension"]
        label = LABELS[dimension]
        grade = "未验证" if item["score"] is None else f'{item["score"]}/4'
        summary = (
            f"评审评分 v1：{label}（{grade}）。核查原评审证据与建议，"
            "先独立验证差距，再评估最小改进；不以提高分数为唯一目标。"
        )
        result.append(dict(project=gap["project"], run=run, n=latest,
                           kind="task", scope="*", summary=summary,
                           automatic_score=dict(version=VERSION, dimension=dimension,
                               card_digest=h["review_scores_digest"],
                               report_digest=gap["report_digest"])))
        seen.add(run)
    return result
