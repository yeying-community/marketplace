#!/usr/bin/env python3
"""Run the YeYing Deployer analysis and Project audit reconciliation workflow."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import analyze_errors
import ops_notify
import project_workflow


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", choices=("run", "scheduled", "analyze", "sync", "doctor", "status"), default="run")
    parser.add_argument("--config", type=Path, default=analyze_errors.default_config_path())
    parser.add_argument("--date")
    parser.add_argument("--module", action="append")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def doctor(config: dict[str, Any], state_db: Path, lock_file: Path) -> dict[str, Any]:
    """Check local prerequisites without running any configured executable."""
    problems = []
    root = analyze_errors.config_path(config, "deploy_root", Path("deploy"))
    name = str(config.get("error_log_name", "logs/error.log"))
    sources = {}
    for module in analyze_errors.iter_modules(config, None):
        _, status = analyze_errors.log_source(root, module, name)
        sources[module] = status
        if status != "ready":
            problems.append(f"{module}: {status}")
    if not shutil.which(str(config.get("codex_command", "codex"))):
        problems.append("codex_command not executable on this PATH")
    for key, default in (("prompt_file", analyze_errors.DEFAULT_PROMPT), ("schema_file", analyze_errors.DEFAULT_SCHEMA)):
        path = analyze_errors.config_path(config, key, default)
        if not path.is_file() or not os.access(path, os.R_OK):
            problems.append(f"{key} missing or unreadable")
    if analyze_errors.fcntl is None:
        problems.append("Unix file locking unavailable")
    for file in (state_db, lock_file):
        if file.exists() and (not file.is_file() or not os.access(file, os.R_OK | os.W_OK)):
            problems.append(f"cannot read/write {file}")
    runtime = analyze_errors.default_runtime(config)
    for directory in (state_db.parent, lock_file.parent,
                      analyze_errors.config_path(config, "results_dir", runtime / "results"),
                      analyze_errors.config_path(config, "work_dir", runtime / "work")):
        parent = directory
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
            problems.append(f"cannot create or write {directory}")
    project = project_workflow.project_settings(config)
    if project.get("enabled"):
        if not project.get("project_id"):
            problems.append("project.project_id is required")
        try:
            project_workflow.project_client_path(config, project)
        except project_workflow.ProjectWorkflowError as exc:
            problems.append(str(exc))
        auth = project_workflow.resolved_project_config(config, project)
        if auth and (not auth.is_file() or not os.access(auth, os.R_OK) or auth.stat().st_mode & 0o077):
            problems.append("project.config missing, unreadable or not private")
    try:
        ops_notify.settings(config)
    except (OSError, ValueError) as exc:
        problems.append(str(exc))
    return {"status": "blocked" if problems else "ready", "sources": sources, "problems": problems}


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    args = parse_args(argv)
    try:
        config = analyze_errors.load_config(args.config)
        state_db = analyze_errors.config_path(
            config, "state_db", analyze_errors.default_runtime(config) / "state.db"
        )
        lock_file = analyze_errors.config_path(config, "lock_file", state_db.with_suffix(".lock"))
        receipt = state_db.with_name(state_db.name + ".last-run.json")
        if args.command == "status":
            latest = json.loads(receipt.read_text(encoding="utf-8")) if receipt.is_file() else {"status": "no_runs"}
            print(json.dumps(latest, ensure_ascii=False, indent=2))
            return 0
        if args.command == "doctor":
            analyze_errors.get_timezone(config)
            report = doctor(config, state_db, lock_file)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 2 if report["problems"] else 0

        target_date = analyze_errors.local_date(config, args.date)
        output: dict[str, Any] = {"command": args.command, "date": target_date.isoformat(), "started_at": analyze_errors.utc_now()}
        status = 0
        project = project_workflow.project_settings(config)
        with analyze_errors.exclusive_lock(lock_file):
            if args.command != "sync":
                status, output["analysis"] = analyze_errors.analyze(config, args, target_date=target_date)
            if args.command != "analyze":
                if args.dry_run and args.command != "sync":
                    output["project"] = {"enabled": bool(project.get("enabled")), "skipped": "dry_run"}
                else:
                    try:
                        output["project"] = project_workflow.sync(config, target_date, args.dry_run)
                    except (OSError, ValueError, sqlite3.Error, subprocess.TimeoutExpired, project_workflow.ProjectWorkflowError) as exc:
                        output["project"] = {"enabled": True, "error": analyze_errors.sanitize_for_model(str(exc)), "pending_retry": True}
                        if project.get("required") or args.dry_run:
                            status = 2
            output["exit_code"] = status
            if args.command == "scheduled" and not args.dry_run:
                # The current invocation has just atomically replaced the report under this lock.
                try:
                    rows = project_workflow.load_summary(config, target_date)
                    output["notification"] = ops_notify.send(config, rows, output)
                except (OSError, ValueError, subprocess.TimeoutExpired, project_workflow.ProjectWorkflowError):
                    output["notification"] = "failed"
                if output["notification"] == "failed":
                    print("WARNING: scheduled notification failed", file=sys.stderr)
            output["finished_at"] = analyze_errors.utc_now()
            if args.command in {"run", "scheduled"} and not args.dry_run:
                analyze_errors.atomic_write(receipt, json.dumps(output, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return status
    except (OSError, RuntimeError, ValueError, sqlite3.Error, TypeError) as exc:
        print(f"{analyze_errors.utc_now()} ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
