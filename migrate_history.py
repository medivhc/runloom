"""Verified, desensitized legacy history import.

Workflow: sanitized export (JSON) -> deterministic id mapping -> read-only
replica reconciliation of counts, time ranges and references -> manifest ->
optional import into a fresh Runloom SQLite ledger after owner approval.
"""

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import redaction

TABLES = ("projects", "tasks", "runs", "captures")


class MigrationError(ValueError):
    pass


def digest(data):
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _clean_text(value, name, limit=2000):
    if not isinstance(value, str) or not 0 < len(value) <= limit or not value.isprintable():
        raise MigrationError(f"{name} 无效")
    if redaction.redact(value) != value:
        raise MigrationError(f"{name} 含未脱敏的敏感内容")


def _time(value, name):
    if not isinstance(value, str):
        raise MigrationError(f"{name} 时间无效")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise MigrationError(f"{name} 时间无效") from None
    if parsed.tzinfo is None:
        raise MigrationError(f"{name} 时间缺少时区")
    return value


def _mapped(prefix, old):
    _clean_text(old, prefix + " 编号", 128)
    return hashlib.sha256((prefix + ":" + old).encode()).hexdigest()[:12]


def normalize(export):
    if not isinstance(export, dict) or export.get("desensitized") is not True:
        raise MigrationError("仅接受已脱敏的迁移样本")
    if set(export) - {"desensitized", "projects", "tasks", "runs", "evidence"}:
        raise MigrationError("迁移样本含未知字段")
    projects = export.get("projects", [])
    tasks = export.get("tasks", [])
    runs = export.get("runs", [])
    evidence = export.get("evidence", [])
    for name, items in (("projects", projects), ("tasks", tasks), ("runs", runs), ("evidence", evidence)):
        if not isinstance(items, list):
            raise MigrationError(name + " 须为列表")

    project_rows, task_rows, run_rows, capture_rows = {}, {}, {}, {}
    for item in projects:
        if not isinstance(item, dict) or set(item) - {"name", "paused", "worker", "version"}:
            raise MigrationError("项目条目无效")
        name = item.get("name")
        _clean_text(name, "项目名", 80)
        paused = item.get("paused", False)
        version = item.get("version", 1)
        worker = item.get("worker")
        if type(paused) is not bool or type(version) is not int or version < 0:
            raise MigrationError("项目配置无效")
        if worker is not None:
            _clean_text(worker, "执行机", 80)
        if name in project_rows:
            raise MigrationError("项目编号重复")
        project_rows[name] = dict(name=name, paused=int(paused), worker=worker, version=version)

    id_map = {"projects": {}, "tasks": {}, "runs": {}}
    for item in tasks:
        if not isinstance(item, dict) or set(item) - {
            "id", "title", "project", "grade", "eta", "dep", "status", "created"
        }:
            raise MigrationError("任务条目无效")
        old = item.get("id")
        new = _mapped("task", old)
        if new in task_rows:
            raise MigrationError("任务编号冲突")
        title = item.get("title")
        project = item.get("project")
        _clean_text(title, "任务标题")
        _clean_text(project, "任务项目", 80)
        if project not in project_rows:
            raise MigrationError("任务引用了不存在的项目")
        grade = item.get("grade")
        eta = item.get("eta")
        status = item.get("status")
        if grade not in ("S", "M", "L") or type(eta) is not int or not 0 < eta <= 43200:
            raise MigrationError("任务等级或估时无效")
        if status not in ("queued", "running", "done", "dropped"):
            raise MigrationError("任务状态无效")
        created = _time(item.get("created"), "任务创建时间")
        task_rows[new] = dict(
            id=new, title=title, project=project, grade=grade, eta=eta,
            dep=None, status=status, created=created, run=None,
        )
        id_map["tasks"][old] = new

    run_history = {}
    for item in runs:
        if not isinstance(item, dict) or set(item) - {
            "id", "task", "phase", "worker", "started", "history"
        }:
            raise MigrationError("运行条目无效")
        old = item.get("id")
        new = _mapped("run", old)
        if new in run_rows:
            raise MigrationError("运行编号冲突")
        task_old = item.get("task")
        task_new = id_map["tasks"].get(task_old)
        if not task_new or task_rows[task_new]["run"] is not None:
            raise MigrationError("运行引用了不存在或重复的任务")
        worker = item.get("worker")
        phase = item.get("phase")
        _clean_text(worker, "执行机", 80)
        _clean_text(phase, "阶段", 32)
        started = _time(item.get("started"), "运行开始时间")
        history = item.get("history")
        if not isinstance(history, list) or len(history) > 200:
            raise MigrationError("运行历史无效")
        stages = []
        for stage in history:
            if not isinstance(stage, dict) or not {
                "phase", "verdict", "started", "at", "model", "report"
            }.issubset(stage):
                raise MigrationError("阶段记录无效")
            _clean_text(stage["phase"], "阶段", 32)
            _clean_text(stage["verdict"], "结论", 32)
            _clean_text(stage["model"], "模型", 100)
            stage_started = _time(stage["started"], "阶段开始时间")
            stage_at = _time(stage["at"], "阶段结束时间")
            if datetime.fromisoformat(stage_at) < datetime.fromisoformat(stage_started):
                raise MigrationError("阶段结束早于开始")
            _clean_text(stage["report"], "报告", 256 * 1024)
            stages.append(
                dict(
                    phase=stage["phase"], verdict=stage["verdict"],
                    started=stage_started, at=stage_at, model=stage["model"],
                    report=stage["report"],
                )
            )
        run_rows[new] = dict(
            id=new, task=task_new, phase=phase, worker=worker,
            lease=None, started=started, history=stages,
        )
        task_rows[task_new]["run"] = new
        run_history[new] = stages
        id_map["runs"][old] = new

    for item in evidence:
        if not isinstance(item, dict) or set(item) != {
            "run", "n", "phase", "signal", "at", "digest"
        }:
            raise MigrationError("证据条目无效")
        run_new = id_map["runs"].get(item.get("run"))
        if not run_new:
            raise MigrationError("证据引用了不存在的运行")
        n = item.get("n")
        if type(n) is not int or not 1 <= n <= len(run_history[run_new]):
            raise MigrationError("证据序号无效")
        stage = run_history[run_new][n - 1]
        _clean_text(item.get("phase"), "证据阶段", 32)
        _clean_text(item.get("signal"), "证据信号", 32)
        _time(item.get("at"), "证据时间")
        expected = hashlib.sha256(stage["report"].encode()).hexdigest()
        if item.get("digest") != expected:
            raise MigrationError("证据摘要与报告不一致")
        key = (run_new, n)
        if key in capture_rows:
            raise MigrationError("证据序号重复")
        capture_rows[key] = dict(
            run=run_new, n=n, phase=item["phase"], signal=item["signal"],
            at=item["at"], digest=expected,
        )
    return dict(
        projects=project_rows, tasks=task_rows, runs=run_rows,
        captures=capture_rows, id_map=id_map,
    )


def _replica_check(replica_path, data):
    if not Path(replica_path).is_file():
        raise MigrationError("只读副本不存在")
    uri = "file:" + str(Path(replica_path).resolve()) + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        for table in TABLES:
            exists = conn.execute(
                "select 1 from sqlite_master where type='table' and name=?", (table,)
            ).fetchone()
            if not exists:
                raise MigrationError("只读副本缺少表：" + table)
        counts = {
            "projects": conn.execute("select count(*) from projects").fetchone()[0],
            "tasks": conn.execute("select count(*) from tasks").fetchone()[0],
            "runs": conn.execute("select count(*) from runs").fetchone()[0],
            "captures": conn.execute("select count(*) from captures").fetchone()[0],
        }
        expected = {
            "projects": len(data["projects"]),
            "tasks": len(data["tasks"]),
            "runs": len(data["runs"]),
            "captures": len(data["captures"]),
        }
        if counts != expected:
            raise MigrationError("只读副本数量与导出样本不一致")
        # Reference checks in the replica.
        if conn.execute(
            "select 1 from tasks t left join projects p on p.name=t.project where p.name is null limit 1"
        ).fetchone():
            raise MigrationError("只读副本存在无项目任务")
        if conn.execute(
            "select 1 from runs r left join tasks t on t.id=r.task where t.id is null limit 1"
        ).fetchone():
            raise MigrationError("只读副本存在无任务运行")
        if conn.execute(
            "select 1 from captures c left join runs r on r.id=c.run where r.id is null limit 1"
        ).fetchone():
            raise MigrationError("只读副本存在无运行证据")
        # Time range and digest checks against the replica.
        replica_times = {
            "tasks": (
                conn.execute("select min(created) from tasks").fetchone()[0],
                conn.execute("select max(created) from tasks").fetchone()[0],
            ),
            "runs": (
                conn.execute("select min(started) from runs").fetchone()[0],
                conn.execute("select max(started) from runs").fetchone()[0],
            ),
            "captures": (
                conn.execute("select min(at) from captures").fetchone()[0],
                conn.execute("select max(at) from captures").fetchone()[0],
            ),
        }
        export_times = {
            "tasks": (
                min((x["created"] for x in data["tasks"].values()), default=None),
                max((x["created"] for x in data["tasks"].values()), default=None),
            ),
            "runs": (
                min((x["started"] for x in data["runs"].values()), default=None),
                max((x["started"] for x in data["runs"].values()), default=None),
            ),
            "captures": (
                min((x["at"] for x in data["captures"].values()), default=None),
                max((x["at"] for x in data["captures"].values()), default=None),
            ),
        }
        if replica_times != export_times:
            raise MigrationError("只读副本时间范围与导出样本不一致")
        # Verify each replica run history report digest for mapped captures.
        for (run_id, n, digest) in conn.execute(
            "select run,n,digest from captures"
        ):
            row = conn.execute("select history from runs where id=?", (run_id,)).fetchone()
            if not row:
                raise MigrationError("只读副本证据缺少运行")
            try:
                history = json.loads(row[0])
                report = history[n - 1]["report"]
            except (ValueError, IndexError, KeyError, TypeError):
                raise MigrationError("只读副本运行历史无效") from None
            if hashlib.sha256(str(report).encode()).hexdigest() != digest:
                raise MigrationError("只读副本证据摘要不一致")
        return dict(counts=counts, times={k: list(v) for k, v in replica_times.items()})
    finally:
        conn.close()


def verify(export, replica_path):
    data = normalize(export)
    checks = _replica_check(replica_path, data)
    manifest = dict(
        source_digest=digest(export),
        counts={k: len(v) for k, v in (
            ("projects", data["projects"]), ("tasks", data["tasks"]),
            ("runs", data["runs"]), ("captures", data["captures"]),
        )},
        replica=checks,
        mapping={"tasks": data["id_map"]["tasks"], "runs": data["id_map"]["runs"]},
    )
    return manifest, data


def _create_target(conn):
    conn.executescript(
        """
        create table if not exists projects(
            name text primary key, paused integer not null, worker text,
            version integer not null);
        create table if not exists tasks(
            id primary key, title, project, grade, eta, dep, status, created, run);
        create table if not exists runs(
            id primary key, task, phase, worker, lease, started, history);
        create table if not exists captures(
            run text, n integer, phase text, signal text, at text, digest text,
            primary key(run, n));
        """
    )


def apply(export, replica_path, target_path, approve):
    manifest, data = verify(export, replica_path)
    if approve != manifest["source_digest"]:
        raise MigrationError("迁移批准摘要不匹配")
    target = Path(target_path)
    if target.exists() and target.resolve() == Path(replica_path).resolve():
        raise MigrationError("目标库不能是只读副本")
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    try:
        with conn:
            _create_target(conn)
            for table in TABLES:
                if conn.execute(f"select count(*) from {table}").fetchone()[0]:
                    raise MigrationError("目标库非空，拒绝覆盖：" + table)
            for row in data["projects"].values():
                conn.execute(
                    "insert into projects values(:name,:paused,:worker,:version)", row
                )
            for row in data["tasks"].values():
                conn.execute(
                    "insert into tasks values(:id,:title,:project,:grade,:eta,:dep,:status,:created,:run)",
                    row,
                )
            for row in data["runs"].values():
                conn.execute(
                    "insert into runs values(:id,:task,:phase,:worker,:lease,:started,:history)",
                    dict(row, history=json.dumps(row["history"], ensure_ascii=False)),
                )
            for row in data["captures"].values():
                conn.execute(
                    "insert into captures values(:run,:n,:phase,:signal,:at,:digest)", row
                )
            checks = {
                table: conn.execute(f"select count(*) from {table}").fetchone()[0]
                for table in TABLES
            }
            if checks != manifest["counts"]:
                raise MigrationError("导入后数量核对失败")
        return manifest
    finally:
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--replica", required=True)
    parser.add_argument("--target")
    parser.add_argument("--manifest")
    parser.add_argument("--approve")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        export = json.loads(Path(args.source).read_text(encoding="utf-8"))
        if args.apply:
            if not args.target or not args.approve:
                raise MigrationError("导入须指定 --target 与 --approve 摘要")
            manifest = apply(export, args.replica, args.target, args.approve)
        else:
            manifest, _ = verify(export, args.replica)
        if args.manifest:
            Path(args.manifest).write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
    except MigrationError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
