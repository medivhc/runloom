"""Shared report contract for workers, server, and learning signals."""

import json
import re

from ledger import verdicts

ACCEPTED = frozenset(("APPROVED", "APPROVED_WITH_NOTES", "PASS"))
_COUNT_PREFIX = re.compile(r"(?:OPEN|开放项)(?=\s|[=:：]|$)", re.IGNORECASE)
_COUNT = re.compile(r"(?:OPEN|开放项) *[=:：] *([0-9]{1,8})", re.IGNORECASE)
_TRIAGE = re.compile(r"TRIAGE(?=\s|[:：]|$) *(?:[:：] *)?(.*)", re.IGNORECASE)
_HEADING = re.compile(r"#{1,6} +(.*)")
_SEPARATOR = re.compile(r"(?:- *){3,}|(?:\* *){3,}|(?:_ *){3,}")
_ITEM = re.compile(r"(?:[-+*]|[0-9]+[.)、]) +(.+)")
_OPEN = {"[ ]", "open", "pending", "开放", "开放项", "待处理", "待决策", "未关闭"}
_CLOSED = {
    "[x]", "closed", "resolved", "done", "关闭", "已关闭", "已解决", "已处理", "已完成",
}


def valid(value: object) -> bool:
    return isinstance(value, str) and value in verdicts


def _count_candidate(text):
    # "OPEN discussion continues" is prose. A bare label, a separator or
    # a numeric attempt still has to pass the strict count grammar.
    match = _COUNT_PREFIX.match(text)
    if not match:
        return False
    rest = text[match.end():].lstrip()
    return not rest or not rest[0].isalpha()


def _review_lines(report):
    """Ignore quoted examples and top-level fenced/indented code."""
    fence = ""
    for raw in report.splitlines():
        raw = raw.expandtabs(4)
        line = re.sub(r"[ \t]+", " ", raw.strip())
        if fence:
            if (
                len(raw) - len(raw.lstrip()) <= 3
                and re.fullmatch(re.escape(fence[0]) + "{" + str(len(fence)) + ",}", line)
            ):
                fence = ""
        elif len(raw) - len(raw.lstrip()) >= 4:
            pass
        elif marker := re.match(r"`{3,}|~{3,}", line):
            fence = marker[0]
        elif not line.startswith(">"):
            yield line
            continue
        yield ""


def _heading_text(line):
    if heading := _HEADING.fullmatch(line):
        return re.sub(r" +#+$", "", heading[1]), True
    return line, False


def _table_cells(line):
    """Split on unescaped pipes; backslash parity matters."""
    cells, cell = [], []
    slashes = 0
    for char in line:
        if char == "|" and not slashes % 2:
            cells.append("".join(cell).strip())
            cell = []
        else:
            cell.append(char)
        slashes = slashes + 1 if char == "\\" else 0
    cells.append("".join(cell).strip())
    if line.startswith("|"):
        cells = cells[1:]
    if line.endswith("|") and not (len(line[:-1]) - len(line[:-1].rstrip("\\"))) % 2:
        cells = cells[:-1]
    return cells


def _unwrap(value):
    value = value.strip()
    for marker in ("**", "__", "*", "_", "`"):
        if value.startswith(marker) and value.endswith(marker) and len(value) > len(marker) * 2:
            return value[len(marker):-len(marker)].strip()
    return value


def _status(value):
    value = _unwrap(value).rstrip(":：").strip().casefold()
    if value.startswith("[") and value.endswith("]") and value not in ("[ ]", "[x]"):
        value = value[1:-1].strip()
    if value in _OPEN:
        return True
    if value in _CLOSED:
        return False
    return None


def _list_status(line):
    if not (item := _ITEM.fullmatch(line)):
        return None
    body = item[1]
    # Explicit checkbox, bracketed status, or colon-tag; emphasis is allowed
    # around the tag, but links and prose mentioning "open" are not tags.
    if match := re.match(r"(\*\*|__|\*|_|`)(.+?)\1(?![\[(])", body):
        tag = match[2]
        if tag.startswith("[") or tag.endswith((":","：")) or body[match.end():].startswith((":","：")):
            return _status(tag)
    if match := re.match(r"\[[^\]]{1,16}\](?![\[(])", body):
        return _status(match[0])
    if match := re.match(r"[^ :：]{1,16} *[:：]", body):
        return _status(match[0])
    return None


def _triage_marker(title):
    marker = _TRIAGE.fullmatch(title)
    return marker if marker and (not marker[1] or _count_candidate(marker[1])) else None


def requires_triage(phase, report, *, rework=False):
    """Plain legacy rechecks are compatible until the owner requests a fix."""
    return phase == "review" or (
        phase == "re-verify"
        and (rework or any(_triage_marker(_heading_text(line)[0]) for line in _review_lines(report)))
    )


def triage_open(report: str) -> int | None:
    """One count and consistent explicit dispositions; never infer free-text intent."""
    lines = list(_review_lines(report))
    declared = []
    items = []
    inside = False
    waiting = False
    table = None  # (status column, width, separator seen)
    for line in lines:
        title, heading = _heading_text(line)
        marker = _triage_marker(title)
        if marker:
            if table is not None and not table[2]:
                return None
            inside = True
            table = None
            waiting = not marker[1]
            if not waiting:
                count = _COUNT.fullmatch(marker[1])
                if not count:
                    return None
                declared.append(int(count[1]))
            continue
        if waiting:
            waiting = False
            if _count_candidate(line):
                count = _COUNT.fullmatch(line)
                if not count:
                    return None
                declared.append(int(count[1]))
                continue
        if not inside:
            continue
        if heading or _SEPARATOR.fullmatch(line):
            if table is not None and not table[2]:
                return None
            inside = False
            table = None
            continue
        if table is not None:
            column, width, separator_seen = table
            if "|" not in line:
                if not separator_seen:
                    return None
                table = None
            else:
                cells = _table_cells(line)
                if len(cells) != width:
                    return None
                if not separator_seen:
                    if not all(re.fullmatch(r":?-+:?", cell) for cell in cells):
                        return None
                    table = (column, width, True)
                else:
                    state = _status(cells[column])
                    if state is None:
                        return None
                    items.append(state)
                continue
        if (state := _list_status(line)) is not None:
            items.append(state)
        elif "|" in line:
            cells = _table_cells(line)
            columns = [
                i for i, cell in enumerate(cells)
                if _unwrap(cell).casefold() in ("status", "state", "状态")
            ]
            if len(columns) > 1:
                return None
            if columns:
                table = (columns[0], len(cells), False)
    if table is not None and not table[2]:
        return None
    if len(declared) != 1:
        return None
    return declared[0] if not items or sum(items) == declared[0] else None


def gate_summary_only(report: str) -> bool:
    """Only labels, digests or gate receipts. Keep any accompanying prose."""
    parts = re.split(r"\n[ \t]*执行机(?:验收记录|门禁摘要)[ \t]+", report.strip())
    for part in parts:
        body = (
            part.strip()
            .removeprefix("执行机验收记录 ")
            .removeprefix("执行机门禁摘要 ")
            .strip()
        )
        # Unwrap only a whole block. A fenced receipt followed by review text
        # must not hide that text from the classification.
        fence = re.fullmatch(
            r"(```|~~~)(?:json|text)?[ \t]*\r?\n(.*)\n[ \t]*\1",
            body,
            re.IGNORECASE | re.DOTALL,
        )
        body = _unwrap(fence[2] if fence else body)
        if body.upper() in ACCEPTED:
            continue
        if re.fullmatch(r"(?:sha-?256: *)?[a-f0-9]{64}", body, re.IGNORECASE):
            continue
        if not body.startswith("{"):
            return False
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            return False
        if not isinstance(data, dict):
            return False
        if "suite_sha256" in data and data.keys() <= {
            "suite_sha256",
            "log_sha256",
            "log",
        }:
            continue
        if not (
            data.keys() <= {"revision", "policy", "files", "regression", "acceptance"}
            and any(
                isinstance(data.get(role), dict) and "suite_sha256" in data[role]
                for role in ("regression", "acceptance")
            )
        ):
            return False
    return True
