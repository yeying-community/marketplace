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
        requiresStrictStatusChecks requiresStatusChecks requiredStatusChecks { context app { databaseId } }
      } }
      reviewThreads(first:100,after:$after) {
        nodes { id isResolved comments(first:1) { nodes { author { login } } } }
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
    strict = conversations = approvals = False
    expected = []
    if classic:
        strict = classic["requiresStrictStatusChecks"] and classic["requiresStatusChecks"]
        conversations = classic["requiresConversationResolution"]
        approvals = classic["requiresApprovingReviews"] or classic["requiresCodeOwnerReviews"]
        if classic["requiresStatusChecks"]:
            require(classic["requiredStatusChecks"], "无法确认保护分支必需检查")
            expected.extend(
                (entry["context"], (entry["app"] or {}).get("databaseId"))
                for entry in classic["requiredStatusChecks"]
            )
    for rule in rules:
        if rule["type"] == "pull_request":
            settings = rule["parameters"]
            conversations |= settings["required_review_thread_resolution"]
            approvals |= (
                settings["required_approving_review_count"] > 0 or settings["require_code_owner_review"]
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
        "required": expected,
        "threads": list(threads.values()),
    }


def verify_ci(api, report, required):
    head, repo = report["head"], api.repo
    policy = dict(repo["checks"])
    policy["yeying-reviewer"] = repo["app_id"]
    for name, source in required:
        require(name in policy and source in (None, -1, policy[name]), "仓库要求的检查来源未授权")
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
        suite = api.get(f"/check-suites/{check['check_suite']['id']}")
        require(
            suite["repository"]["id"] == repo["id"]
            and suite["head_sha"] == head
            and suite["app"]["id"] == app,
            "检查并非目标仓库对应 App 的结果",
        )
        if name == "yeying-reviewer":
            require(check["id"] == report["check_id"], "当前有效检查不属于已审版本")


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
    latest = {}
    for review in reviews:
        if review["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[review["user"]["id"]] = review
    require(
        latest[repo["bot_id"]]["id"] == report["review_id"]
        and not any(v["state"] == "CHANGES_REQUESTED" for v in latest.values()),
        "评审失效或维护者否决",
    )
    for thread in state["threads"]:
        if not thread["isResolved"]:
            author = thread["comments"]["nodes"][0]["author"]
            require(
                not state["conversations"] and author and author["login"] == report["bot_login"],
                "存在未解决的评审讨论",
            )
    require(
        pr["isMergeQueueEnabled"] or (state["strict"] and report["ancestor"] == report["base"]),
        "缺少严格同步保护或提交尚未同步到当前基线",
    )
    require(not pr["isInMergeQueue"], "已在队列，等待 GitHub 验收")
    verify_ci(api, report, state["required"])
    method = repo["merge_method"]
    require(
        pr["isMergeQueueEnabled"]
        or api.identity()["allow_merge_commit" if method == "merge" else f"allow_{method}_merge"],
        "仓库禁止所选合并方式",
    )
    current(api, report["number"], report)
    return pr
