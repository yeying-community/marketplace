"""Trusted validation of untrusted patches, model output and inline receipts."""

import hashlib
import json
import re
from urllib.parse import quote


class Stop(Exception):
    """Only constant, report-safe messages may be exposed to operators."""


def require(condition, reason):
    if not condition:
        raise Stop(reason)


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def sha(value):
    require(isinstance(value, str) and re.fullmatch("[a-f0-9]{40}", value), "无效的 Git 版本")
    return value


def positive(value):
    return type(value) is int and value > 0


# Ported from PR-Agent (MIT). See references/upstreams.md for revision and changes.
RE_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@[ ]?(.*)")
NO_NEWLINE_AT_EOF_MARKER = r"\ No newline at end of file"


def split_diff_lines(text: str) -> list[str]:
    """Split on line feeds only, as git does; ``str.splitlines()`` also breaks on U+2028, form feeds, etc."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line.removesuffix("\r") for line in lines]


def extract_hunk_headers(match):
    res = list(match.groups())
    start1 = int(res[0]) if res[0] is not None else 0
    size1 = int(res[1]) if res[1] is not None else 1
    start2 = int(res[2]) if res[2] is not None else 0
    size2 = int(res[3]) if res[3] is not None else 1
    section_header = res[4] if res[4] is not None else ""
    return section_header, size1, size2, start1, start2


def locations(patch, additions, deletions):
    """Parse every row. Only changed lines may be cited as inline evidence."""
    require(isinstance(patch, str) and "\0" not in patch and "\ufffd" not in patch, "非文本或损坏的差异")
    points = set()
    left = right = old = new = plus = minus = 0
    eof_allowed = False
    for row in split_diff_lines(patch):
        header = RE_HUNK_HEADER.fullmatch(row)
        if header:
            require(not old and not new, "差异块截断")
            _, old, new, x, y = extract_hunk_headers(header)
            x += int(old == 0)
            y += int(new == 0)
            require(
                x > 0 and y > 0 and x >= left and y >= right and x - left == y - right and old + new,
                "差异块位置错误",
            )
            left, right, eof_allowed = x, y, False
            continue
        if row == NO_NEWLINE_AT_EOF_MARKER and eof_allowed:
            eof_allowed = False
            continue
        require(row and row[0] in " +-", "无法识别差异行")
        eof_allowed = True
        if row[0] == "+":
            points.add(("RIGHT", right))
            plus += 1
        if row[0] == "-":
            points.add(("LEFT", left))
            minus += 1
        if row[0] != "+":
            left += 1
            old -= 1
        if row[0] != "-":
            right += 1
            new -= 1
        require(old >= 0 and new >= 0, "差异行数越界")
    require(not old and not new and (plus, minus) == (additions, deletions), "差异行数不完整")
    return points


def valid_path(path):
    return (
        isinstance(path, str)
        and path.isprintable()
        and "\ufffd" not in path
        and not set(path.split("/")) & {"", ".", ".."}
    )


def coverage(files, pr):
    require(len(files) == pr["changed_files"] > 0, "文件数不匹配或差异为空")
    changed, plus, minus = {}, 0, 0
    for item in files:
        path = item["filename"]
        require(valid_path(path) and path not in changed, "文件路径缺失或重复")
        kind = item["status"]
        require(kind in {"added", "modified", "removed", "renamed"}, "不支持的文件类型")
        if kind == "renamed":
            require(valid_path(item.get("previous_filename")), "重命名源路径缺失")
        a, d = item["additions"], item["deletions"]
        require(
            all(type(n) is int and n >= 0 for n in (a, d)) and a + d == item["changes"] and a + d > 0,
            "二进制或仅元数据变更需人工核实",
        )
        changed[path] = locations(item.get("patch"), a, d)
        plus += a
        minus += d
    require((plus, minus) == (pr["additions"], pr["deletions"]), "PR 统计与差异不一致")
    return changed


def obj(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def array(item):
    return {"type": "array", "items": item}


TEXT = {"type": "string"}
DETAILS = ("title", "trigger", "evidence", "impact", "suggestion")
FINDING = obj(
    severity={"enum": ["P0", "P1", "P2"], "type": "string"},
    path=TEXT,
    side={"enum": ["LEFT", "RIGHT", "FILE"], "type": "string"},
    line={"type": "integer"},
    **{field: TEXT for field in DETAILS},
)
RESULT = obj(
    version=TEXT,
    chunk_id=TEXT,
    complete={"type": "boolean"},
    reviewed=array(TEXT),
    missing=array(TEXT),
    findings=array(FINDING),
    rechecks=array(
        obj(
            id=TEXT,
            verdict={"type": "string", "enum": ["confirmed", "refuted", "uncertain"]},
            evidence=TEXT,
            counterexample=TEXT,
        )
    ),
)


def validate(value, schema=RESULT):
    kind = schema["type"]
    require(
        type(value) is {"array": list, "object": dict, "integer": int, "string": str, "boolean": bool}[kind],
        "模型字段类型错误",
    )
    if kind == "object":
        require(value.keys() == schema["properties"].keys(), "模型字段缺失或越权")
        for k, sub in schema["properties"].items():
            validate(value[k], sub)
    elif kind == "array":
        for item in value:
            validate(item, schema["items"])
    elif kind == "string":
        require(
            value.strip() and len(value) <= 1000 and ("enum" not in schema or value in schema["enum"]),
            "模型证据或分类无效",
        )


# Adapted from yeying-github/github_review.py. Do not relay active Markdown or mentions.
SECRET = re.compile(
    r"(?i)github_pat_\S+|gh[pousr]_\w{12,}|(?:sk-|AKIA)[\w-]{12,}|"
    r"(?:bearer|token|secret|password|api[_-]?key)\s*[:= ]\s*\S+|"
    r"-----BEGIN .*PRIVATE KEY-----.*",
    re.DOTALL,
)


def clean(value):
    value = " ".join(SECRET.sub("[已脱敏]", value).split())
    return "".join(c if c.isprintable() else " " for c in value).translate(
        str.maketrans("@<>[]!#*_\x60~\\", "＠＜＞［］！＃＊＿｀～＼")
    )


def groups(files, limit):
    """Keep adjacent files together. No truncation or splitting within a file."""
    parts = []
    size = 0
    for index, item in enumerate(files):
        cost = len(json.dumps(item, ensure_ascii=False).encode())
        require(not limit or cost <= limit, "单个文件超过分组上限，需人工核实")
        if not parts or (limit and size + cost > limit):
            parts.append({})
            size = 0
        parts[-1][f"file-{index}"] = item
        size += cost
    require(0 < len(parts) <= 8, "文件分组为空或超过 8 组，需人工核实")
    return parts


def inspect_review(
    call, version, files, changed, rules, previous, *, verify_call=None, reproduced=None, batch_bytes=0
):
    """All groups must complete before a result can be returned."""
    parts = groups(files, batch_bytes)
    inventory = {key: f["filename"] for group in parts for key, f in group.items()}
    require(set(inventory.values()) == set(changed) and len(inventory) == len(changed), "分组文件覆盖不一致")
    findings, checks, manual = {}, {}, {}
    for index, group in enumerate(parts, 1):
        paths = {item["filename"] for item in group.values()}
        scope = {path: changed[path] for path in paths}
        old = {
            k: v
            for k, v in previous.items()
            if v["path"] in paths or (index == 1 and v["path"] not in changed)
        }
        proofs = {k: v for k, v in (reproduced or {}).items() if v["path"] in paths}
        context = {
            "version": version if len(parts) == 1 else digest([version, index, list(group)]),
            "rules": rules,
            "files": group,
            "inventory": inventory,
            "part": index,
            "total_parts": len(parts),
        }
        accepted, decisions, pending = review_part(call, verify_call or call, context, scope, old, proofs)
        require(checks.keys().isdisjoint(decisions), "跨组重复问题")
        findings.update(accepted)
        checks.update(decisions)
        manual.update(pending)
    return findings, checks, manual


def review_part(call, verify_call, context, changed, previous, reproduced):
    version = context["version"]
    ids = list(context["files"])

    def check(client, phase, expected):
        result = client(dict(**context, chunk_id=phase, verify=expected))
        validate(result)
        require(result["version"] == version and result["chunk_id"] == phase, f"{phase} 版本或阶段不匹配")
        require(
            sorted(result["reviewed"]) == sorted(ids), f"{phase} 文件覆盖不完整或重复，预期 {len(ids)} 个文件"
        )
        require(
            result["complete"] and not result["missing"],
            f"第 {context['part']} 组 {phase} 材料不足，需人工核实",
        )
        rechecks = result["rechecks"]
        require(sorted(c["id"] for c in rechecks) == sorted(expected), "复核 ID 缺失、重复或未知")
        return result["findings"], {c["id"]: c for c in rechecks}

    candidates, _ = check(call, "review", {})
    proposed = {}
    for f in candidates:
        path, side, line = f["path"], f["side"], f["line"]
        require(
            path in changed and ((side, line) in changed[path] or (side == "FILE" and line == 0)),
            "问题未定位到本次变更",
        )
        for key in DETAILS:
            f[key] = clean(f[key])
            require(f[key].strip(), "问题证据为空")
        proposed[digest(f)] = f

    expected = {**previous, **proposed, **reproduced}
    if not expected:
        return {}, {}, {}
    extra, verdicts = check(verify_call, "verify", expected)
    require(not extra, "复核发现新问题，需人工确认")
    confirmed, rechecks, manual = {}, {}, {}
    for key, finding in expected.items():
        decision = verdicts[key]
        verdict = decision["verdict"]
        rechecks[key] = {
            "verdict": verdict,
            "evidence": clean(decision["evidence"]),
            "counterexample": clean(decision["counterexample"]),
        }
        if verdict == "uncertain":
            reason = "复核存在疑点"
        elif key in reproduced and verdict != "confirmed":
            reason = "本地复现与模型判断不一致"
        elif verdict == "refuted":
            continue
        elif key in reproduced or finding["severity"] == "P2":
            confirmed[key] = finding
            continue
        elif key not in proposed:
            reason = "旧阻断问题仍存在且未在当前版本定位"
        else:
            reason = "阻断结论缺少独立复现证据"
        manual[key] = {"finding": finding, "reason": reason}
    return confirmed, rechecks, manual


def blockers(findings):
    return {k: f for k, f in findings.items() if f["severity"] != "P2"}


def render(repo, version, report, inline_p2):
    event = "REQUEST_CHANGES" if blockers(report["findings"]) else "APPROVE"
    counts = " · ".join(f"{k} {v}" for k, v in report["counts"].items())
    body = [
        f"<!-- yeying-reviewer:{version} -->",
        f"**yeying-reviewer** · {counts} · 完整检查 {report['files']} 个文件",
        f"{repo['engine']} / {repo['model']} · base {report['base']} · head {report['head']}",
    ]
    comments = []
    for key, f in report["findings"].items():
        text = (
            "**{severity} · {title}**\n\n触发条件　{trigger}\n\n证据　{evidence}\n\n"
            "影响　{impact}\n\n建议　{suggestion}"
        ).format(**f)
        text += f"\n\n<!-- yeying-issue:{key} -->"
        file = report["paths"][f["path"]]
        if f["side"] == "FILE" or file["rebuilt"] or (not inline_p2 and f["severity"] == "P2"):
            old = f["side"] == "LEFT" or file["removed"]
            ref = report["ancestor"] if old else report["head"]
            path = file["old"] if old else f["path"]
            link = f"https://github.com/{repo['name']}/blob/{ref}/{quote(path, safe='/')}"
            if f["line"]:
                link += f"#L{f['line']}"
            body.append(f"[{clean(path)} · {f['line'] or '文件'}]({link})\n\n{text}")
        else:
            comments.append({"path": f["path"], "side": f["side"], "line": f["line"], "body": text})
    message = "\n\n".join(body)
    require(len(message) <= 60000 and len(comments) <= 50, "评审过长，需人工处理")
    return {"body": message, "event": event, "commit_id": report["head"], "comments": comments}


# Python port of Claude Code Action removeBufferedComment (MIT), scoped to a
# verified review ID + author. The body includes a deterministic finding ID.
def remaining_comments(buffer, posted, head, bot_id, review_id):
    keys = ("path", "line", "start_line", "side", "body")
    remaining = list(buffer)
    for match in posted:
        if (match["user"]["id"], match["commit_id"], match["pull_request_review_id"]) != (
            bot_id,
            head,
            review_id,
        ):
            continue
        remaining = [entry for entry in remaining if not all(entry.get(k) == match.get(k) for k in keys)]
    return remaining
