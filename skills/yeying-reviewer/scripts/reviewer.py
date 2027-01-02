#!/usr/bin/env python3
"""One scheduler tick, preview, reconciliation or local audit."""

import argparse
import ipaddress
import json
import os
import re
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

from contracts import validate_contracts
from controller import run_pr
from gates import preflight
from github_api import GitHub, RateLimit, current, private
from ledger import Ledger
from model_client import Client
from review_core import Stop, positive, require, sha, valid_path

ERRORS = (Stop, OSError, ValueError, TypeError, LookupError, sqlite3.Error, subprocess.SubprocessError)
DEFAULT = "~/.config/yeying-reviewer/reviewer.toml"


def validate_client(repo):
    require(
        repo["engine"] in ("codex", "claude")
        and positive(repo["gateway_port"])
        and 0 < repo["gateway_port"] <= 65535
        and ipaddress.IPv4Address(repo["gateway_ip"]).is_private
        and re.fullmatch(r"sha256:[0-9a-f]{64}", repo["image"])
        and all(
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}", repo[k])
            for k in ("model", "policy", "network", "gateway_name")
        ),
        "模型、规则或隔离配置无效",
    )


def repositories(path):
    data = tomllib.loads(private(path).read_text())
    require(
        set(data) == {"repositories"} and isinstance(data["repositories"], list) and data["repositories"],
        "没有授权的仓库",
    )
    ids = set()
    names = set()
    for item in data["repositories"]:
        require(isinstance(item, dict), "仓库配置格式错误")
        defaults = {
            "mode": "dry_run",
            "auth": "app",
            "read_protection": False,
            "rules": [],
            "max_bytes": 96000,
            "merge_method": "squash",
            "checks": {},
            "contracts": [],
            "batch_bytes": 0,
            "verifier": None,
            "trial": None,
        }
        required = {
            "name",
            "id",
            "base_branch",
            "engine",
            "model",
            "image",
            "network",
            "gateway_name",
            "gateway_ip",
            "gateway_port",
            "policy",
        }
        public = item.get("auth") == "public"
        if not public:
            required.update({"app_id", "installation_id", "bot_id", "key"})
        require(required <= set(item) <= required | set(defaults), "仓库配置有缺项或未知项")
        repo = defaults | item
        require(repo["auth"] in ("app", "public"), "GitHub 身份类型无效")
        if public:
            require(
                repo["mode"] == "dry_run" and repo["read_protection"] is False,
                "公开仓库匿名访问仅支持只读预览",
            )
            repo.update(app_id=None, bot_id=None)
        numeric = ("id", "max_bytes", "gateway_port")
        if not public:
            numeric += ("app_id", "installation_id", "bot_id")
        require(
            all(positive(repo[k]) for k in numeric)
            and repo["id"] not in ids
            and repo["name"] not in names
            and re.fullmatch(r"[\w.-]+/[\w.-]+", repo["name"], re.ASCII)
            and valid_path(repo["name"])
            and valid_path(repo["base_branch"]),
            "目标仓库、身份或分支无效或重复",
        )
        ids.add(repo["id"])
        names.add(repo["name"])
        require(
            repo["mode"] in ("dry_run", "review", "merge")
            and type(repo["read_protection"]) is bool
            and repo["merge_method"] in ("merge", "rebase", "squash")
            and isinstance(repo["checks"], dict)
            and "yeying-reviewer" not in repo["checks"]
            and all(name.strip() and positive(app) for name, app in repo["checks"].items())
            and (repo["mode"] != "merge" or (repo["checks"] and repo["read_protection"])),
            "模式或合并保护配置不足",
        )
        require(
            isinstance(repo["rules"], list)
            and all(valid_path(v) for v in repo["rules"])
            and 1024 <= repo["max_bytes"] <= 500000,
            "规则路径或输入限额无效",
        )
        trial = repo["trial"]
        if trial is not None:
            require(
                isinstance(trial, dict)
                and trial.keys() == {"number", "base", "head"}
                and positive(trial["number"])
                and sha(trial["base"]) != sha(trial["head"]),
                "试运行必须指定 PR 正整数编号与不同的完整 base 和 head SHA",
            )
        validate_client(repo)
        require(
            type(repo["batch_bytes"]) is int and 0 <= repo["batch_bytes"] <= repo["max_bytes"],
            "文件分组上限不合法",
        )
        validate_contracts(repo["contracts"])
        verifier = repo["verifier"]
        if verifier is not None:
            require(
                isinstance(verifier, dict)
                and verifier.keys()
                == {"engine", "model", "image", "network", "gateway_name", "gateway_ip", "gateway_port"},
                "独立复核必须显式指定客户端、模型、镜像和隔离网关",
            )
            validate_client(repo | verifier)
        yield repo


def failure(exc, ledger):
    if isinstance(exc, RateLimit):
        ledger.defer(exc.until)
    return str(exc) if isinstance(exc, Stop) else f"未完成，检查配置、依赖和响应格式（{type(exc).__name__}）"


def tick(repo, args, ledger):
    ledger.ready()
    if args.action == "preflight":
        report = {"number": args.number, "target": args.target}
        try:
            preflight(GitHub(repo, probe=report), report)
        except ERRORS as exc:
            print(ledger.log(repo, failure(exc, ledger), report))
            return 1
        print(ledger.log(repo, "试运行只读预检通过，未执行写入", report))
        return 0
    api = GitHub(repo)
    if args.action == "doctor":
        Client(repo).doctor()
        if repo.get("verifier"):
            Client(repo | repo["verifier"]).doctor()
        numbers = api.discover()
        if repo["trial"]:
            current(api, numbers[0])
        print(ledger.log(repo, f"客户端与仓库检查通过，发现 {len(numbers)} 个候选 PR", {}))
        return 0
    if args.number:
        numbers = [args.number]
    else:
        numbers = api.discover()
        if repo["mode"] != "dry_run" and not repo.get("trial"):
            numbers.extend(r["number"] for r, _ in ledger.pending(repo["id"]))
    if not numbers:
        print(ledger.log(repo, "没有待处理的 PR", {}))
    rc = 0
    for number in dict.fromkeys(numbers):
        ledger.ready()
        report = {"number": number}
        try:
            status = run_pr(api, ledger, report, recover=args.action == "recover")
            if args.action == "preview":
                print(
                    json.dumps(
                        report.get("payload") or {"manual": report.get("manual")},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
        except ERRORS as exc:
            status = failure(exc, ledger)
            rc = 1
        print(ledger.log(repo, status, report))
    return rc


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=DEFAULT)
    parser.add_argument(
        "action", choices=["preflight", "doctor", "preview", "run", "status", "recover", "explain"]
    )
    parser.add_argument("--repo")
    parser.add_argument("--target", choices=["review", "merge"])
    parser.add_argument("--version")
    parser.add_argument("--number", type=int)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.action == "preflight":
        if not (args.repo and args.number and args.target):
            parser.error("preflight 需要 --repo、--number 和 --target review|merge")
    elif args.target:
        parser.error("--target 仅用于 preflight")
    if args.action in ("preview", "recover") and not (args.repo and args.number):
        parser.error("preview/recover 需要 --repo 和 --number")
    if args.number is not None and not (args.repo and args.number > 0):
        parser.error("--number 必须与 --repo 一起使用且为正整数")
    path = Path(args.config).expanduser()
    repos = [r for r in list(repositories(path)) if not args.repo or args.repo == r["name"]]
    require(repos, "目标不在授权清单")
    ledger = Ledger(path.parent / "state")
    if args.action == "explain":
        if not (args.repo and args.number and args.version):
            parser.error("explain 需要 --repo、--number 和 --version")
        saved = ledger.fetch(args.version) or ledger.diagnostic(args.version)
        require(
            saved and saved["id"] == repos[0]["id"] and saved["number"] == args.number, "无匹配的本地回执"
        )
        fields = (
            "version",
            "base",
            "head",
            "event",
            "conclusion",
            "counts",
            "findings",
            "manual",
            "missing",
            "rechecks",
            "passes",
            "reproduced",
        )
        print(json.dumps({k: saved.get(k) for k in fields}, ensure_ascii=False, indent=2))
        return 0
    if args.action == "status":
        for (row,) in ledger.db.execute("SELECT data FROM audit ORDER BY rowid DESC LIMIT 100"):
            record = json.loads(row)
            if (not args.repo or record["repository"] == args.repo) and (
                not args.number or record.get("number") == args.number
            ):
                print(row)
        return 0
    rc = 0
    for repo in repos:
        if args.dry_run or args.action in ("preview", "recover", "preflight"):
            repo["mode"] = "dry_run"
        try:
            rc |= tick(repo, args, ledger)
        except ERRORS as exc:
            print(ledger.log(repo, failure(exc, ledger), {}))
            rc = 1
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ERRORS as error:
        print(
            str(error) if isinstance(error, Stop) else f"初始化失败（{type(error).__name__}）",
            file=sys.stderr,
        )
        sys.exit(2)
