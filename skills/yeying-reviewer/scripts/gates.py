"""Read branch rules, review decisions, independent thread pages and required CI."""

from urllib.parse import quote

from github_api import current
from review_core import require

QUERY = """
query($owner:String!, $name:String!, $number:Int!, $after:String) {
  repository(owner:$owner, name:$name) {
    databaseId
    pullRequest(number:$number) {
      id baseRefOid headRefOid reviewDecision mergeable mergeStateStatus
      isMergeQueueEnabled isInMergeQueue mergeQueueEntry { id state }
      baseRef { branchProtectionRule {
        requiresConversationResolution requiresApprovingReviews requiresCodeOwnerReviews
        dismissesStaleReviews requireLastPushApproval
        requiresStrictStatusChecks requiresStatusChecks requiredStatusChecks { context app { databaseId } }
      } }
      reviewThreads(first:100,after:$after) {
        nodes { id isResolved comments(first:1) { totalCount nodes { author { login } } } }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""
ENQUEUE = """
mutation($id:ID!, $head:GitObjectID!) {
  enqueuePullRequest(input:{pullRequestId:$id, expectedHeadOid:$head}) {
    mergeQueueEntry { id state }
  }
}
"""


def protection(api, report):
    repo = api.repo
    owner, name = repo["name"].split("/")
    after, seen, threads, snapshot = None, set(), {}, None
    while True:
        node = api.graphql(QUERY, owner=owner, name=name, number=report["number"], after=after)["repository"]
        pr = node["pullRequest"]
        require(
            node["databaseId"] == repo["id"]
            and pr["baseRefOid"] == report["base"]
            and pr["headRefOid"] == report["head"],
            "保护规则对应的版本发生变化",
        )
        page = pr.pop("reviewThreads")
        require(snapshot is None or snapshot == pr, "读取期间评审或队列状态发生变化")
        snapshot = pr
        for item in page["nodes"]:
            require(item["id"] not in threads or item == threads[item["id"]], "讨论状态变化")
            threads[item["id"]] = item
        info = page["pageInfo"]
        if info["hasNextPage"] is False:
            break
        after = info["endCursor"]
        require(after and after not in seen, "讨论分页不完整")
        seen.add(after)

    classic = pr["baseRef"]["branchProtectionRule"]
    rules = api.pages("/rules/branches/" + quote(repo["base_branch"], safe=""), rules=True)
    strict = conversations = approvals = fresh_approval = False
    methods = {"merge", "squash", "rebase"}
    expected = []
    if classic:
        strict = classic["requiresStrictStatusChecks"] and classic["requiresStatusChecks"]
        fresh_approval = classic["dismissesStaleReviews"] or classic["requireLastPushApproval"]
        conversations = classic["requiresConversationResolution"]
        approvals = (
            classic["requiresApprovingReviews"]
            or classic["requiresCodeOwnerReviews"]
            or classic["requireLastPushApproval"]
        )
        if classic["requiresStatusChecks"]:
            require(classic["requiredStatusChecks"], "无法确认保护分支必需检查")
            expected.extend(
                (entry["context"], (entry["app"] or {}).get("databaseId"))
                for entry in classic["requiredStatusChecks"]
            )
    for rule in rules:
        if rule["type"] == "pull_request":
            settings = rule["parameters"]
            if "allowed_merge_methods" in settings:
                methods.intersection_update(settings["allowed_merge_methods"])
            fresh_approval |= (
                settings["dismiss_stale_reviews_on_push"] or settings["require_last_push_approval"]
            )
            conversations |= settings["required_review_thread_resolution"]
            approvals |= (
                settings["required_approving_review_count"] > 0
                or settings["require_code_owner_review"]
                or settings["require_last_push_approval"]
                or bool(settings.get("required_reviewers"))
            )
        if rule["type"] == "required_status_checks":
            settings = rule["parameters"]
            strict |= settings["strict_required_status_checks_policy"] and bool(
                settings["required_status_checks"]
            )
            expected.extend(
                (entry["context"], entry.get("integration_id"))
                for entry in settings["required_status_checks"]
            )
        if rule["type"] == "merge_queue":
            require(pr["isMergeQueueEnabled"], "合并队列规则未同步")
    return {
        "pr": pr,
        "strict": strict,
        "conversations": conversations,
        "approvals": approvals,
        "fresh_approval": fresh_approval,
        "methods": methods,
        "required": expected,
        "threads": list(threads.values()),
    }


def verify_suite(api, check, head, app):
    suite = api.get(f"/check-suites/{check['check_suite']['id']}")
    require(
        suite["repository"]["id"] == api.repo["id"]
        and suite["head_sha"] == head
        and suite["app"]["id"] == app,
        "检查并非目标仓库对应 App 的结果",
    )


def verify_ci(api, report, required, *, before_review=False):
    head, repo = report["head"], api.repo
    policy = dict(repo["checks"])
    policy["yeying-reviewer"] = repo["app_id"]
    for name, source in required:
        require(name in policy and source in (None, -1, policy[name]), "仓库要求的检查来源未授权")
    if before_review:
        del policy["yeying-reviewer"]
    checks = api.pages(f"/commits/{head}/check-runs?filter=latest", "check_runs")
    statuses = api.pages(f"/commits/{head}/statuses")
    for name, app in policy.items():
        matches = [c for c in checks if c["name"] == name]
        require(
            len(matches) == 1 and all(s["context"] != name for s in statuses),
            "缺少 CI 或存在同名检查与状态，等待核实",
        )
        check = matches[0]
        require(
            check["app"]["id"] == app
            and check["head_sha"] == head
            and check["status"] == "completed"
            and check["conclusion"] == "success",
            "CI 未成功或 App、提交不匹配",
        )
        verify_suite(api, check, head, app)
        if name == "yeying-reviewer":
            require(check["id"] == report["check_id"], "当前有效检查不属于已审版本")


def merge_policy(api, report, state, reviews):
    repo, pr = api.repo, state["pr"]
    require(pr["mergeable"] == "MERGEABLE", "等待 GitHub 确认无合并冲突")
    require(pr["reviewDecision"] != "CHANGES_REQUESTED", "存在要求修改的评审")
    require(not state["approvals"] or state["fresh_approval"], "需撤销过期审批或要求最后一次推送获批")
    require(
        pr["isMergeQueueEnabled"] or (state["strict"] and report["ancestor"] == report["base"]),
        "缺少严格同步保护或提交尚未同步到当前基线",
    )
    require(not pr["isInMergeQueue"], "已在队列，等待 GitHub 验收")
    method = repo["merge_method"]
    if pr["isMergeQueueEnabled"]:
        require(
            all(name != "yeying-reviewer" for name, _ in state["required"]),
            "合并组无法复用 PR 的必需评审检查",
        )
    else:
        require(
            method in state["methods"]
            and api.identity()["allow_merge_commit" if method == "merge" else f"allow_{method}_merge"],
            "仓库或分支禁止所选合并方式",
        )

    latest = {}
    for review in reviews:
        if review["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[review["user"]["id"]] = review
    require(
        not any(v["state"] == "CHANGES_REQUESTED" for v in latest.values()),
        "评审失效或维护者否决",
    )
    bot = latest.get(repo["bot_id"], {})
    if "review_id" in report:
        require(bot.get("id") == report["review_id"] and bot["state"] == "APPROVED", "当前审批失效")
    for thread in state["threads"]:
        if not thread["isResolved"]:
            comments = thread["comments"]
            author = comments["nodes"][0]["author"]
            require(
                not state["conversations"]
                and author
                and author["login"] == bot.get("user", {}).get("login")
                and comments["totalCount"] == 1,
                "存在未解决的评审讨论",
            )


def preflight(api, report):
    """Inspect one pinned trial using only a read token, without invoking a model."""
    repo, number, target = api.repo, report["number"], report["target"]
    require(repo["mode"] == "dry_run" and target in ("review", "merge"), "预检必须使用只读身份")
    require(repo.get("auth") == "app", "试写需要独立 GitHub App，当前为匿名只读")
    require(repo.get("trial"), "请先在 trial 固定测试 PR 编号、基线和提交")
    pr = current(api, number)
    report.update(
        base=pr["base"]["sha"],
        head=pr["head"]["sha"],
        fork_id=pr["head"]["repo"]["id"],
        ref=pr["head"]["ref"],
    )
    reviews = api.pages(f"/pulls/{number}/reviews")
    if target == "merge":
        comparison = api.get(f"/compare/{report['base']}...{report['head']}?per_page=1")
        require(comparison["base_commit"]["sha"] == report["base"], "比较基线不一致")
        report["ancestor"] = comparison["merge_base_commit"]["sha"]
        state = protection(api, report)
        report["queue_enabled"] = state["pr"]["isMergeQueueEnabled"]
        merge_policy(api, report, state, reviews)
        verify_ci(api, report, state["required"], before_review=True)
    else:
        api.pages(f"/commits/{report['head']}/check-runs?filter=latest", "check_runs")
    current(api, number, report)


def can_merge(api, report, reviews):
    repo = api.repo
    require(
        repo["mode"] == "merge" and repo["read_protection"] and report["event"] == "APPROVE",
        "未授权合并或评审尚未通过",
    )
    state = protection(api, report)
    pr = state["pr"]
    require(
        pr["mergeable"] == "MERGEABLE" and pr["mergeStateStatus"] == "CLEAN",
        "等待冲突解决、基线同步或 GitHub 保护规则通过",
    )
    require(
        pr["reviewDecision"] == "APPROVED" or (pr["reviewDecision"] is None and not state["approvals"]),
        "等待审批或代码所有者确认",
    )
    merge_policy(api, report, state, reviews)
    verify_ci(api, report, state["required"])
    current(api, report["number"], report)
    return pr
