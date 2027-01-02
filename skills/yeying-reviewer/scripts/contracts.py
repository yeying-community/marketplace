"""Replay operator-defined data invariants on GitHub blobs. No code execution."""

import json
import tomllib

from review_core import Stop, clean, digest, locations, require, valid_path


def validate_contracts(items):
    require(isinstance(items, list) and len(items) <= 20, "最多允许 20 条本地配置约束")
    for rule in items:
        require(
            isinstance(rule, dict)
            and rule.keys() == {"path", "key", "equals", "severity"}
            and valid_path(rule["path"])
            and rule["path"].endswith((".json", ".toml"))
            and isinstance(rule["key"], list)
            and 1 <= len(rule["key"]) <= 12
            and all(isinstance(k, str) and k.strip() and k.isprintable() for k in rule["key"])
            and type(rule["equals"]) in (int, bool, str)
            and rule["severity"] in ("P0", "P1"),
            "配置约束必须指定 JSON/TOML 文件、键路径、标量期望值和阻断级别",
        )


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "JSON 存在重复键，需人工核实")
    return dict(pairs)


def matches(text, rule):
    try:
        value = (
            json.loads(text, object_pairs_hook=unique)
            if rule["path"].endswith(".json")
            else tomllib.loads(text)
        )
    except (RecursionError, ValueError) as exc:
        raise Stop("无法解析配置约束中的文件，需人工核实") from exc
    for key in rule["key"]:
        if not isinstance(value, dict) or key not in value:
            return False
        value = value[key]
    return type(value) is type(rule["equals"]) and value == rule["equals"]


def reproduce(api, report, files):
    """Report only transitions from passing at merge base to failing at reviewed head."""
    results = {}
    blobs = {}

    def read(ref, path):
        if (ref, path) not in blobs:
            blobs[ref, path] = api.file(ref, path)
        return blobs[ref, path]

    for rule in api.repo.get("contracts", []):
        path = rule["path"]
        relevant = [f for f in files if path in (f["filename"], f.get("previous_filename"))]
        if not relevant:
            continue
        require(len(relevant) == 1, "约束文件路径有歧义")
        item = relevant[0]
        if item["status"] == "added" or (item["status"] == "renamed" and item["filename"] == path):
            continue
        before = read(report["ancestor"], path)
        if not matches(before, rule):
            continue
        removed = item["status"] in ("removed", "renamed")
        if not removed and matches(read(report["head"], path), rule):
            continue
        field = clean(" / ".join(rule["key"]))
        side, line = "FILE", 0
        # Only an unambiguous, original single-line edit can be attributed to a field.
        if (
            not removed
            and not item.get("rebuilt")
            and (item.get("additions"), item.get("deletions")) in {(1, 0), (0, 1), (1, 1)}
        ):
            points = locations(item["patch"], item["additions"], item["deletions"])
            if len({n for _, n in points}) == 1:
                side, line = max(points)  # Prefer the new line for a replacement.
        finding = {
            "path": item["filename"],
            "severity": rule["severity"],
            "side": side,
            "line": line,
            "title": "本地配置约束失效",
            "trigger": f"读取 {clean(path)} 的 {field}",
            "evidence": "共同祖先中的字段符合约束，当前提交"
            + ("已移除该路径" if removed else "字段缺失、类型或值不符合约束"),
            "impact": "读取方无法再获得约定的配置值",
            "suggestion": "恢复约定的路径、字段类型和值，或请维护者审核契约变更",
        }
        results[digest(finding)] = finding
    return results
