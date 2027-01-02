"""Local single-host locks, durable write intents and a separate sanitized audit."""

import fcntl
import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime

from review_core import Stop, blockers, require


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


class Ledger:
    def __init__(self, home):
        self.home = home
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(not home.is_symlink() and not home.stat().st_mode & 0o077, "状态目录必须私有")
        self.db = sqlite3.connect(home / "receipts.sqlite", isolation_level=None)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS runs(
          version TEXT PRIMARY KEY, repo INTEGER, pr INTEGER, data TEXT, pending TEXT);
        CREATE TABLE IF NOT EXISTS audit(time TEXT, data TEXT);
        CREATE TABLE IF NOT EXISTS diagnostics(version TEXT PRIMARY KEY,data TEXT);
        CREATE TABLE IF NOT EXISTS cooldown(until INTEGER);
        """)

    @contextmanager
    def lock(self, repo_id, number):
        with (self.home / f"{repo_id}-{number}.lock").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Stop("已有巡检正在处理该 PR") from exc
            yield

    def ready(self):
        until = self.db.execute("SELECT MAX(until) FROM cooldown").fetchone()[0]
        require(not until or time.time() >= until, "GitHub 限流冷却中")

    def defer(self, until):
        self.db.execute("INSERT INTO cooldown VALUES(?)", (until,))

    def fetch(self, version):
        row = self.db.execute("SELECT data FROM runs WHERE version=?", (version,)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, report, pending=None):
        self.db.execute(
            "INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?)",
            (report["version"], report["id"], report["number"], json.dumps(report), pending),
        )

    def pending(self, repo_id):
        return [
            (json.loads(row[0]), row[1])
            for row in self.db.execute(
                "SELECT data,pending FROM runs WHERE repo=? AND pending IS NOT NULL", (repo_id,)
            )
        ]

    def incomplete(self, report):
        # Diagnostics are never eligible for the result cache.
        self.db.execute(
            "INSERT OR REPLACE INTO diagnostics VALUES(?,?)", (report["version"], json.dumps(report))
        )

    def diagnostic(self, version):
        row = self.db.execute("SELECT data FROM diagnostics WHERE version=?", (version,)).fetchone()
        return json.loads(row[0]) if row else None

    def preview(self, repo_id, number, manifest):
        row = self.db.execute(
            "SELECT data FROM runs WHERE repo=? AND pr=? AND pending IS NULL ORDER BY rowid DESC LIMIT 1",
            (repo_id, number),
        ).fetchone()
        if row:
            saved = json.loads(row[0])
            if saved.get("preview") and saved.get("manifest") == manifest:
                return saved
        return None

    def previous(self, report):
        for (row,) in self.db.execute(
            "SELECT data FROM runs WHERE repo=? AND pr=? ORDER BY rowid DESC",
            (report["id"], report["number"]),
        ):
            other = json.loads(row)
            if ("payload" in other or other.get("event") == "PENDING") and other["preview"] == report[
                "preview"
            ]:
                prior = {k: item["finding"] for k, item in other.get("manual", {}).items()}
                return blockers(prior | other["findings"])
        return {}

    def log(self, repo, status, report):
        fields = (
            "number",
            "target",
            "missing_permissions",
            "queue_enabled",
            "base",
            "head",
            "ancestor",
            "version",
            "event",
            "counts",
            "manual_count",
            "passes",
            "sessions",
            "check_id",
            "review_id",
            "queue_id",
            "merged_at",
            "merge_sha",
            "conclusion",
        )
        record = {k: report[k] for k in fields if k in report}
        record.update(
            skill="yeying-reviewer",
            time=now(),
            repository=repo["name"],
            mode=repo["mode"],
            engine=repo["engine"],
            model=repo["model"],
            status=status,
        )
        if not record.get("sessions"):
            record["sessions"] = ["未取得"]
        data = json.dumps(record, ensure_ascii=False)
        self.db.execute("INSERT INTO audit VALUES(?,?)", (record["time"], data))
        return data
