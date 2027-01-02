"""Offline replay of six real model receipts on a synthetic product; no network or model calls."""

import os
import pathlib
import tempfile
import json
import hashlib
import importlib.util
import ast
from fastapi.testclient import TestClient

sha = "bbd74b3f1399476e8668494dfcea7386e653c6f6"
route = "opencode-go/deepseek-v4.1-flash"
reqs = [
    "Calculate an item subtotal in integer cents from unit price and quantity; reject negative inputs.",
    "Calculate a shipping-inclusive total: add 500 cents below 5000 cents, otherwise add zero; reject negative subtotal.",
]
names = ["subtotal", "shipping_total"]
doc = "# Pocket Shop (synthetic, no repository)\n" + "\n".join(reqs)


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


RECEIPTS = {
    r["prompt_digest"]: r
    for r in json.loads(
        pathlib.Path(__file__)
        .with_name("model_evolution_receipts.json")
        .read_text(encoding="utf-8")
    )
}


def model(prompt, cwd, beat=None, selected=route):
    r = RECEIPTS[digest(prompt)]
    assert r["model"] == selected
    if beat:
        beat()
    print("REPLAY", selected, digest(prompt), flush=True)
    return r["answer"], r["session"]


def check_code(source, name, idx, root):
    assert (
        digest(source)
        == "95c1af0774855d177fbb5d9bdf8bd6c035ae22bc3e83e6f6ee3aebaa474b767a"
    )
    assert len(source) < 2048
    tree = ast.parse(source)
    allowed = (
        ast.Module,
        ast.FunctionDef,
        ast.arguments,
        ast.arg,
        ast.If,
        ast.Return,
        ast.Raise,
        ast.Call,
        ast.Name,
        ast.Load,
        ast.Constant,
        ast.Compare,
        ast.Lt,
        ast.LtE,
        ast.Gt,
        ast.GtE,
        ast.Eq,
        ast.NotEq,
        ast.BoolOp,
        ast.Or,
        ast.And,
        ast.BinOp,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.UnaryOp,
        ast.USub,
        ast.IfExp,
        ast.Assign,
        ast.Store,
        ast.Expr,
        ast.Pass,
    )
    assert len(tree.body) == 1 and isinstance(tree.body[0], ast.FunctionDef)
    f = tree.body[0]
    assert (
        f.name == name
        and not f.decorator_list
        and f.returns is None
        and not f.args.defaults
        and not f.args.kw_defaults
        and f.args.vararg is None
        and f.args.kwarg is None
        and not f.args.kwonlyargs
    )
    ids = {x.arg for x in f.args.args}
    assert len(ids) == (2 if idx == 0 else 1) and all(
        x.isidentifier() and not x.startswith("_") for x in ids
    )
    for node in ast.walk(tree):
        assert isinstance(node, allowed), type(node).__name__
        if isinstance(node, ast.Call):
            assert (
                isinstance(node.func, ast.Name)
                and node.func.id == "ValueError"
                and not node.keywords
            )
        if isinstance(node, ast.Name):
            assert node.id == "ValueError" or (
                node.id.isidentifier() and not node.id.startswith("_")
            )
        if isinstance(node, ast.Constant):
            assert (
                (type(node.value) is int and abs(node.value) <= 10**6)
                or isinstance(node.value, str)
                and len(node.value) < 200
            )
    # Only a small finite non-I/O language; no imports, attributes, loops, unrestricted calls.
    out = root / "implementation.py"
    out.write_text(source, encoding="utf-8", newline="\n")
    ns = {"__builtins__": {"ValueError": ValueError}}
    exec(compile(tree, str(out), "exec"), ns)
    fn = ns[name]
    cases = (
        [
            ((0, 5), 0),
            ((199, 3), 597),
            ((5000, 0), 0),
            ((123456, 100), 12345600),
            ((-1, 2), None),
            ((1, -2), None),
        ]
        if idx == 0
        else [
            ((0,), 500),
            ((4999,), 5499),
            ((5000,), 5000),
            ((5001,), 5001),
            ((15000,), 15000),
            ((-1,), None),
        ]
    )
    for args, expected in cases:
        if expected is None:
            try:
                fn(*args)
            except ValueError:
                pass
            else:
                raise AssertionError("missing negative input rejection")
        else:
            assert type(fn(*args)) is int and fn(*args) == expected, (args, expected)
    return len(cases), digest(source)


def run(root):
    source = pathlib.Path(__file__).parent.resolve()
    fixture = pathlib.Path(root) / "fixture"
    fixture.mkdir()
    os.environ["DATA"] = str(pathlib.Path(root) / "data")
    spec = importlib.util.spec_from_file_location("runloom_lab", source / "app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import review_scorecard
    import verdicts

    client = TestClient(module.app)

    def post(op, actor="owner", **body):
        r = client.post(
            "/api/" + op,
            headers={"Authorization": "Bearer " + module.team[actor]},
            json=body,
        )
        assert r.status_code == 200, (op, r.status_code, r.text[:160])
        return r.json()

    project = "pocket-shop-synthetic"
    base = post("product/revise", project=project, base=None, document=doc)
    proposal, sid = model(
        "Product intent only, no code exists. Choose highest-priority exact requirement. JSON keys target (exact sentence), replacement (one-line acceptance), rationale, evidence (explicitly no code/test), plan (one concrete action).\n"
        + doc,
        fixture,
    )
    idx = reqs.index(proposal["target"])
    print("DISCOVERED", idx, proposal["target"], flush=True)
    prop = post(
        "product/propose",
        "coordinator",
        project=project,
        base=base,
        kind="goal",
        **{k: proposal[k] for k in ("target", "replacement", "rationale", "evidence")},
    )
    loop = post(
        "loop/open",
        project=project,
        name="First product cycle",
        objective="Deliver highest value feature from initial intent",
    )["id"]
    goal = post("product/resolve", project=project, id=prop, action="approve")["result"]
    tracked = next(
        g for g in post("agent/inbox", "coordinator")["goals"] if g["id"] == goal
    )
    post(
        "agent/plan",
        "coordinator",
        id=goal,
        revision=tracked["revision"],
        steps=[dict(title=proposal["plan"], grade="S", eta=1)],
    )
    post("goals/resolve", id=goal, action="approve")
    post("reviews/policy", project=project, required=True)
    post(
        "heartbeat",
        "worker",
        projects=[project],
        routes={
            "default": route,
            "review": route,
            "evidence": "local-fixture-verifier",
        },
    )
    beats = 0

    def heartbeat(job):
        nonlocal beats
        post(
            "heartbeat",
            "worker",
            projects=[project],
            routes={
                "default": route,
                "review": route,
                "evidence": "local-fixture-verifier",
            },
            run=job["run"],
            lease=job["lease"],
        )
        beats += 1

    def claim(phase):
        j = post("claim", "worker", projects=[project])
        assert j["phase"] == phase, j["phase"]
        return j

    def submit(job, session, report, verdict="PASS", model_id=route, **kw):
        learning = job["learning"]
        post(
            "result",
            "worker",
            run=job["run"],
            lease=job["lease"],
            session=session,
            model=model_id,
            verdict=verdict,
            report=report,
            context_ack=dict(
                version=learning["version"], rules=[r["id"] for r in learning["rules"]]
            ),
            **kw,
        )

    job = claim("develop")
    fn = names[idx]
    dev, ds = model(
        "Implement this exact approved synthetic goal as a single pure Python function named "
        + fn
        + ". Use only integer expressions, if, return, raise ValueError; no attributes, imports, loops, I/O, annotations, decorators, or calls other than ValueError. JSON {code:string, explanation:string}.\n"
        + reqs[idx]
        + "\n"
        + proposal["replacement"],
        fixture,
        beat=lambda: heartbeat(job),
    )
    num, codehash = check_code(dev["code"], fn, idx, fixture)
    print("ACTUAL_TESTS", num, "code_sha256", codehash, flush=True)
    submit(
        job,
        ds,
        "Actual synthetic generated source "
        + codehash
        + "; independent local test vectors passed "
        + str(num)
        + "/"
        + str(num)
        + ".",
    )
    rev = claim("review")
    evidence = (
        "Actual generated code SHA256 "
        + codehash
        + "; independent local tests passed "
        + str(num)
        + "/"
        + str(num)
        + ". No performance benchmark.\n"
        + dev["code"]
        + "\nRequirement: "
        + reqs[idx]
    )
    review_prompt = (
        "Review this implementation and independent test evidence. Verdict PASS only if satisfied; otherwise CHANGES_REQUESTED. Return JSON report, verdict, review_scores. For PASS, the report must be plain prose and exactly one separate final line containing TRIAGE: open=0 (write a JSON newline escape before it). Do not use quotes, Markdown fences, bold, inline marker, headings or other TRIAGE lines. Performance not measured; do not fabricate.\n"
        + evidence
        + review_scorecard.prompt()
    )
    for attempt in range(2):
        review, rs = model(review_prompt, fixture, beat=lambda: heartbeat(rev))
        review_scorecard.validate(review["review_scores"])
        if review["verdict"] != "PASS":
            raise RuntimeError("model review did not pass")
        if verdicts.triage_open(review["report"]) == 0:
            break
        print(
            "Actual model report format did not pass strict TRIAGE parser; retry review only",
            flush=True,
        )
        review_prompt += "\nYour prior report failed the exact server parser; use exactly one last line: TRIAGE: open=0. No other markers."
    else:
        raise RuntimeError("model review triage format did not validate")
    submit(
        rev,
        rs,
        review["report"],
        review["verdict"],
        review_scores=review["review_scores"],
    )
    state = post("state")
    weak = next(
        d
        for d in state["decisions"]
        if d["target"] == "evidence" and d["run"] == rev["run"]
    )
    print("WEAK_GATE", weak["reason"], flush=True)
    independent_route = "opencode-go/iceman-contributor-free"
    independent_review, _ = model(
        "Independently review this same-model review result and exact code/test material. Return strict JSON verdict PASS or FAIL, report. Do not claim running tests yourself.\n"
        + evidence,
        fixture,
        selected=independent_route,
    )
    assert independent_review["verdict"] == "PASS", "independent reviewer declined"
    post(
        "reviews/submit",
        "reviewer",
        run=rev["run"],
        phase="review",
        verdict=independent_review["verdict"],
        report=independent_review["report"],
        model=independent_route,
    )
    post(f"decisions/{weak['id']}/resolve", choice="approve")
    ev = claim("evidence")
    independent, es = model(
        "Independent acceptance reviewer. Review only the synthetic code and actual test evidence. Return JSON {verdict:PASS or FAIL,report:string}. Do not claim to have run tests yourself.\n"
        + evidence,
        fixture,
        beat=lambda: heartbeat(ev),
        selected=independent_route,
    )
    if independent["verdict"] != "PASS":
        raise RuntimeError("independent review declined")
    post(
        "reviews/submit",
        "reviewer",
        run=ev["run"],
        phase="evidence",
        verdict=independent["verdict"],
        report=independent["report"],
        model=independent_route,
    )
    verified_num, verified_hash = check_code(dev["code"], fn, idx, fixture)
    assert (verified_num, verified_hash) == (num, codehash)
    submit(
        ev,
        "fixture-" + codehash[:12],
        "Actual six-vector acceptance evidence, source SHA256 "
        + codehash
        + "; result "
        + str(num)
        + "/"
        + str(num)
        + " PASS. Independent reviewer returned PASS.",
        model_id="local-fixture-verifier",
    )
    decision = next(d for d in post("state")["decisions"] if d["target"] == "done")
    post(f"decisions/{decision['id']}/resolve", choice="approve")
    progress = next(
        g for g in post("agent/inbox", "coordinator")["tracking"] if g["id"] == goal
    )
    post("goals/accept", id=goal, revision=progress["revision"])
    for kind, ref in (
        ("gap", prop),
        ("proposal", prop),
        ("decision", prop),
        ("goal", goal),
    ):
        post(
            "loop/link",
            "coordinator",
            loop=loop,
            kind=kind,
            ref=ref,
            note="Synthetic real-model trace",
        )
    check = post("loop/view", loop=loop)["loops"][0]
    assert check["ready_to_close"], check["missing"]
    nxt, ns = model(
        "Initial product intent follows. Actual completed requirement: "
        + reqs[idx]
        + ". Independent tests passed and review accepted. Choose next unimplemented requirement (exact target), acceptance replacement, rationale, evidence explaining remaining gap. JSON target,replacement,rationale,evidence.\n"
        + doc,
        fixture,
    )
    assert nxt["target"] == reqs[1 - idx]
    next_prop = post(
        "product/propose",
        "coordinator",
        project=project,
        base=base,
        kind="goal",
        **{k: nxt[k] for k in ("target", "replacement", "rationale", "evidence")},
    )
    post(
        "loop/link",
        "coordinator",
        loop=loop,
        kind="next",
        ref=next_prop,
        note="Next model-produced pending proposal",
    )
    post("loop/close", loop=loop, outcome="delivered", next_action=nxt["target"])
    closed = post("loop/view", loop=loop)["loops"][0]
    assert (
        closed["outcome"] == "delivered"
        and closed["metrics"]["scorecards"] == 1
        and closed["metrics"]["independent_reviews"] >= 2
    )
    return dict(
        ok=True,
        model=route,
        source_commit=sha,
        first_requirement=reqs[idx],
        code_sha256=codehash,
        actual_tests=num,
        heartbeats=beats,
        evidence_worker="local-fixture-verifier",
        mode="real model receipt replay and actual local tests",
        independent_model=independent_route,
        scorecard=review["review_scores"],
        loop=loop,
        goal=goal,
        metrics=closed["metrics"],
        next_requirement=nxt["target"],
        next_proposal=next_prop,
    )


def verify():
    previous = os.environ.get("DATA")
    try:
        with tempfile.TemporaryDirectory(prefix="runloom-model-cycle-") as tmp:
            return run(pathlib.Path(tmp))
    finally:
        if previous is None:
            os.environ.pop("DATA", None)
        else:
            os.environ["DATA"] = previous


if __name__ == "__main__":
    print(json.dumps(verify(), ensure_ascii=False, indent=2))
