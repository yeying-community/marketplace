"""Controller owns decisions. Neither model has a GitHub identity."""

from contracts import reproduce
from gates import ENQUEUE, can_merge, protection, verify_suite
from github_api import GitHub, RateLimit, Rejected, current
from model_client import INSTRUCTIONS, WORKER, Client
from review_core import (
    Stop,
    blockers,
    clean,
    digest,
    inspect_review,
    positive,
    remaining_comments,
    render,
    require,
    sha,
)


def review_receipt(api, report, reviews):
    payload = report["payload"]
    matches = [
        r for r in reviews if r["user"]["id"] == api.repo["bot_id"] and report["version"] in (r["body"] or "")
    ]
    if not matches:
        return False
    require(len(matches) == 1, "同一版本存在多次评审")
    item = matches[0]
    state = {"APPROVE": "APPROVED", "REQUEST_CHANGES": "CHANGES_REQUESTED"}[payload["event"]]
    require(
        item["state"] == state
        and item["commit_id"] == report["head"]
        and item["submitted_at"]
        and item["body"].replace("\r\n", "\n") == payload["body"]
        and positive(item["id"])
        and item["id"] == report.get("review_id", item["id"]),
        "评审已撤销、内容发生变化或身份不符",
    )
    if payload["comments"]:
        path = f"/pulls/{report['number']}/reviews/{item['id']}/comments"
        require(
            not remaining_comments(
                payload["comments"], api.pages(path), report["head"], api.repo["bot_id"], item["id"]
            ),
            "行内意见尚未全部确认",
        )
    report.update(review_id=item["id"], bot_login=item["user"]["login"])
    return True


def check_receipt(api, report):
    checks = api.pages(
        f"/commits/{report['head']}/check-runs?filter=all&app_id={api.repo['app_id']}", "check_runs"
    )
    found = [
        c for c in checks if c["external_id"] == report["version"] and c["app"]["id"] == api.repo["app_id"]
    ]
    if not found:
        return False
    check = found[0]
    require(
        len(found) == 1
        and check["name"] == "yeying-reviewer"
        and check["status"] == "completed"
        and check["conclusion"] == report["conclusion"]
        and check["head_sha"] == report["head"]
        and positive(check["id"])
        and check["id"] == report.get("check_id", check["id"]),
        "检查结论或来源不符",
    )
    verify_suite(api, check, report["head"], api.repo["app_id"])
    report["check_id"] = check["id"]
    return True


def reconcile(api, ledger, report, operation):
    """A missing receipt after a write is ambiguous. Never repeat the request."""
    path = f"/pulls/{report['number']}"
    if operation == "review":
        confirmed = review_receipt(api, report, api.pages(path + "/reviews"))
    elif operation == "check":
        confirmed = check_receipt(api, report)
    else:
        pr = api.get(path)
        require(
            pr["base"]["repo"]["id"] == report["id"]
            and pr["number"] == report["number"]
            and pr["head"]["sha"] == report["head"]
            and pr["base"]["ref"] == report["branch"],
            "合并回执的目标版本不匹配",
        )
        if pr["merged"] and pr["merged_at"]:
            merge_sha = sha(pr["merge_commit_sha"])
            require(merge_sha == report.get("merge_sha", merge_sha), "合并提交不一致")
            report.update(merged_at=pr["merged_at"], merge_sha=merge_sha)
            ledger.save(report)
            return "已核实合并提交和时间"
        if operation == "queue":
            state = protection(api, report)["pr"]
            if state["isInMergeQueue"] and state["mergeQueueEntry"]:
                entry = state["mergeQueueEntry"]
                require(entry["id"] == report.get("queue_id", entry["id"]), "入队回执不符")
                report["queue_id"] = entry["id"]
                ledger.save(report, "queue")
                return "已入队，等待 GitHub 验收合并组"
        confirmed = False
    require(confirmed, "远端写入结果未确认，暂停重发并等待人工核对")
    ledger.save(report)
    return "已核对远端回执"


def write_once(ledger, report, operation, send):
    ledger.save(report, operation)
    try:
        return send()
    except Rejected:
        # Only explicit HTTP refusals clear the intent. Transport failures,
        # malformed replies or interrupted reads must always go to reconciliation.
        ledger.save(report)
        raise


def submit(api, ledger, report, operation):
    number = report["number"]
    current(api, number, report)
    if operation == "review":
        response = write_once(
            ledger, report, operation, lambda: api.write(f"/pulls/{number}/reviews", report["payload"])
        )
        require(
            response["user"]["id"] == api.repo["bot_id"] and response["commit_id"] == report["head"],
            "评审返回身份或提交错误",
        )
    else:
        data = {
            "name": "yeying-reviewer",
            "head_sha": report["head"],
            "status": "completed",
            "external_id": report["version"],
            "conclusion": report["conclusion"],
            "output": {
                "title": f"yeying-reviewer · PR #{number}",
                "summary": report.get("reason") or report["payload"]["body"],
            },
        }
        response = write_once(ledger, report, operation, lambda: api.write("/check-runs", data))
        require(
            response["app"]["id"] == api.repo["app_id"] and response["head_sha"] == report["head"],
            "检查返回身份或提交错误",
        )
    require(positive(response["id"]), "写入未返回有效 ID")
    report[operation + "_id"] = response["id"]
    ledger.save(report, operation)
    reconcile(api, ledger, report, operation)
    current(api, number, report)


def ensure_check(api, ledger, report):
    if not check_receipt(api, report):
        require(not report.get("check_id"), "历史检查丢失，暂停重新发布")
        submit(api, ledger, report, "check")
    ledger.save(report)


def merge(api, ledger, report):
    # Short-lived Contents write access is requested only at the last step.
    number = report["number"]
    path = f"/pulls/{number}"
    reviews = api.pages(path + "/reviews")
    require(review_receipt(api, report, reviews) and check_receipt(api, report), "审批或检查失效")
    pr = can_merge(api, report, reviews)
    writer = GitHub(api.repo, merge=True)
    latest = api.pages(path + "/reviews")
    require(
        review_receipt(api, report, latest) and pr == can_merge(api, report, latest),
        "合并前保护规则或评审发生变化",
    )
    current(writer, number, report)
    if pr["isMergeQueueEnabled"]:
        result = write_once(
            ledger, report, "queue", lambda: writer.graphql(ENQUEUE, id=pr["id"], head=report["head"])
        )
        report["queue_id"] = result["enqueuePullRequest"]["mergeQueueEntry"]["id"]
        ledger.save(report, "queue")
        return reconcile(api, ledger, report, "queue")
    result = write_once(
        ledger,
        report,
        "merge",
        lambda: writer.write(
            path + "/merge", {"sha": report["head"], "merge_method": api.repo["merge_method"]}, "PUT"
        ),
    )
    require(result["merged"] is True, "GitHub 未确认合并")
    report["merge_sha"] = sha(result["sha"])
    ledger.save(report, "merge")
    return reconcile(api, ledger, report, "merge")


def evaluate(api, ledger, report, pr, client):
    repo = api.repo
    # Only an immutable, successful read-only capture can skip re-fetching the
    # full diff. The caller still checks the live PR before and after this step.
    policy = {k: v for k, v in repo.items() if k not in {"key", "mode", "trial"}}
    manifest = digest(["yeying-reviewer-v2", report, policy, INSTRUCTIONS, WORKER])
    if report["preview"]:
        cached = ledger.preview(repo["id"], report["number"], manifest)
        if cached:
            report.update(cached)
            return
    ancestor, files, changed, rules = api.evidence(pr)
    report.update(ancestor=ancestor, files=len(files), diff=digest(files), manifest=manifest)
    report["version"] = digest([manifest, ancestor, report["diff"], rules])
    saved = ledger.fetch(report["version"])
    if saved:
        report.update(saved)
        return
    current(api, report["number"], report)
    reproduced = reproduce(api, report, files)
    report["reproduced"] = list(reproduced)
    verifier = repo.get("verifier") or {}
    report["passes"] = []

    def invoke(data):
        settings = repo | verifier if data["chunk_id"] == "verify" else repo
        selected = Client(settings) if settings is not repo else client
        count = len(selected.sessions)
        try:
            response = selected(data)
            if isinstance(response, dict) and isinstance(response.get("missing"), list):
                report["missing"] = [clean(m)[:300] for m in response["missing"][:5] if isinstance(m, str)]
            return response
        finally:
            report["passes"].append(
                {
                    "phase": data["chunk_id"],
                    "part": data["part"],
                    "total_parts": data["total_parts"],
                    "engine": settings["engine"],
                    "model": settings["model"],
                    "session": selected.sessions[-1] if len(selected.sessions) > count else "未取得",
                }
            )
            report["sessions"] = [v["session"] for v in report["passes"]]

    findings, rechecks, manual = inspect_review(
        invoke,
        report["version"],
        files,
        changed,
        rules,
        ledger.previous(report),
        reproduced=reproduced,
        batch_bytes=repo.get("batch_bytes", 0),
    )
    report.update(
        findings=findings,
        rechecks=rechecks,
        manual=manual,
        manual_count=len(manual),
        counts={
            level: sum(f["severity"] == level for f in findings.values()) for level in ("P0", "P1", "P2")
        },
        paths={
            f["filename"]: {
                "rebuilt": f.get("rebuilt", False),
                "removed": f["status"] == "removed",
                "old": f.get("previous_filename", f["filename"]),
            }
            for f in files
        },
    )
    if manual and not blockers(findings):
        report.update(
            event="PENDING", conclusion="action_required", reason=f"有 {len(manual)} 项待人工核实，未提交评审"
        )
        current(api, report["number"], report)
        ledger.save(report)
        return
    inline = False
    if repo["read_protection"] and any(f["severity"] == "P2" for f in findings.values()):
        inline = not protection(api, report)["conversations"]
    payload = render(repo, report["version"], report, inline)
    report.update(
        event=payload["event"], payload=payload, conclusion="failure" if blockers(findings) else "success"
    )
    current(api, report["number"], report)
    ledger.save(report)


def run_pr(api, ledger, report, *, recover=False):
    repo, number = api.repo, report["number"]
    trial = repo.get("trial")
    require(not trial or trial["number"] == number, "PR 不在试运行范围")
    with ledger.lock(repo["id"], number):
        pending = [(r, op) for r, op in ledger.pending(repo["id"]) if r["number"] == number]
        if recover or (pending and repo["mode"] != "dry_run"):
            require(len(pending) == 1, "没有唯一待对账操作")
            saved, operation = pending[0]
            require(not trial or all(saved[k] == trial[k] for k in trial), "请按原试运行版本核对待处理回执")
            report.update(saved)
            return reconcile(api, ledger, report, operation)
        pr = current(api, number)
        report.update(
            id=repo["id"],
            branch=repo["base_branch"],
            base=sha(pr["base"]["sha"]),
            head=sha(pr["head"]["sha"]),
            fork_id=pr["head"]["repo"]["id"],
            ref=pr["head"]["ref"],
            preview=repo["mode"] == "dry_run",
        )
        client = Client(repo)
        try:
            evaluate(api, ledger, report, pr, client)
        except RateLimit:
            raise
        except (Stop, ValueError, TypeError, KeyError, OSError) as exc:
            if "version" in report and report.get("missing"):
                ledger.incomplete(report)
            report.setdefault("sessions", client.sessions)
            if not report["preview"]:
                reason = str(exc) if isinstance(exc, Stop) else "评审证据异常"
                failure = dict(report, reason=reason, conclusion="action_required")
                failure["version"] = digest(
                    [
                        "incomplete",
                        repo["id"],
                        number,
                        report["head"],
                        report["base"],
                        repo["app_id"],
                        repo["policy"],
                    ]
                )
                failure = ledger.fetch(failure["version"]) or failure
                ensure_check(api, ledger, failure)
                report.update(check_id=failure["check_id"], conclusion="action_required")
            raise
        current(api, number, report)
        if report["event"] == "PENDING":
            if not report["preview"]:
                ensure_check(api, ledger, report)
            return report["reason"]
        if report["preview"]:
            return "只读预览，未写入 GitHub"
        reviews = api.pages(f"/pulls/{number}/reviews")
        if not review_receipt(api, report, reviews):
            require(not report.get("review_id"), "历史评审不可见，停止重发")
            submit(api, ledger, report, "review")
        ensure_check(api, ledger, report)
        if report["event"] == "REQUEST_CHANGES":
            return "存在 P0/P1，已要求修改"
        if repo["mode"] == "review":
            return "已批准，合并未开启"
        return merge(api, ledger, report)
