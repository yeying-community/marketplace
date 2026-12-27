#!/usr/bin/env python3
"""Copy a stopped legacy installation to a new private directory on the same host."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

import analyze_errors


def relocate(value: str, old: Path, new: Path) -> str:
    if not value:
        return value
    relative = Path(value).resolve().relative_to(old)
    if not (old / relative).is_file():
        raise ValueError(f"missing finding file: {relative}")
    return str(new / relative)


def migrate(source: Path, destination: Path, apply: bool) -> None:
    config = analyze_errors.load_config(source)
    old_dir = Path(config["__config_dir"])
    old_db = analyze_errors.config_path(config, "state_db", old_dir / "state.db")
    results = analyze_errors.config_path(config, "results_dir", old_dir / "results")
    modules = analyze_errors.config_path(config, "modules_file", old_dir / "modules.conf")
    lock = analyze_errors.config_path(config, "lock_file", old_db.with_suffix(".lock"))
    if not old_db.is_file() or not results.is_dir() or not modules.is_file():
        raise ValueError("verify state_db, results_dir and modules_file before migration")
    destination = destination.expanduser()
    if destination.exists() or destination.is_symlink():
        raise ValueError("destination must be a new directory")
    destination = destination.resolve()
    if destination.is_relative_to(old_dir) or destination.is_relative_to(results):
        raise ValueError("choose a destination outside the old installation and results")
    config["modules_file"] = str(modules)
    names = analyze_errors.iter_modules(config, None)
    config["deploy_root"] = str(analyze_errors.config_path(config, "deploy_root", Path("deploy")))
    for section, key in (("project", "config"), ("project", "client"), ("notifications", "script")):
        settings = config.get(section, {})
        if settings.get(key):
            settings[key] = str((old_dir / Path(settings[key]).expanduser()).resolve())
    print(f"modules={len(names)} database={old_db} results={results} destination={destination}")
    if not apply:
        print("preview only. Stop the old job and pass --apply to copy.")
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with analyze_errors.exclusive_lock(lock), tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp)
        runtime = stage / "runtime"
        runtime.mkdir()
        shutil.copyfile(modules, stage / "modules.conf")
        for key, name in (("prompt_file", "prompt.txt"), ("schema_file", "root-cause.schema.json")):
            if config.get(key):
                shutil.copyfile(analyze_errors.config_path(config, key, Path(name)), stage / name)
                config[key] = name
        if any(path.is_symlink() for path in results.rglob("*")):
            raise ValueError("review symlinks in results before migration")
        copied = runtime / "results"
        shutil.copytree(results, copied, copy_function=shutil.copyfile)
        target = destination / "runtime/results"
        for summary in copied.glob("*/summary.json"):
            rows = json.loads(summary.read_text(encoding="utf-8"))
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise ValueError(f"invalid summary: {summary.name}")
            for row in rows:
                if row.get("result_path"):
                    row["result_path"] = relocate(row["result_path"], results, target)
            analyze_errors.atomic_write(summary, json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
        # The backup API includes committed WAL pages. Only the copied database is edited.
        with contextlib.closing(sqlite3.connect(old_db.as_uri() + "?mode=ro", uri=True)) as src, \
                contextlib.closing(sqlite3.connect(runtime / "state.db")) as db:
            src.backup(db)
            paths = db.execute("SELECT fingerprint, result_path FROM error_groups WHERE result_path != ''").fetchall()
            db.executemany("UPDATE error_groups SET result_path=? WHERE fingerprint=?",
                           ((relocate(path, results, target), key) for key, path in paths))
            db.commit()
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("database integrity check failed")
        config.update(modules_file="modules.conf", state_db="runtime/state.db", results_dir="runtime/results",
                      work_dir="runtime/work", lock_file="runtime/yeying-deployer.lock")
        config.pop("__config_path")
        config.pop("__config_dir")
        analyze_errors.atomic_write(stage / "config.json", json.dumps(config, ensure_ascii=False, indent=2) + "\n")
        # Publish the entire copy together. Never modify the source configuration or state.
        if destination.exists():
            raise ValueError("destination already exists")
        stage.rename(destination)
    print(f"copied. Run doctor with --config {destination / 'config.json'} before switching schedules.")


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="old analyzer.conf")
    parser.add_argument("destination", type=Path, help="new private directory for config and runtime")
    parser.add_argument("--apply", action="store_true", help="copy after stopping the old scheduler")
    args = parser.parse_args()
    try:
        migrate(args.source, args.destination, args.apply)
        return 0
    except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
