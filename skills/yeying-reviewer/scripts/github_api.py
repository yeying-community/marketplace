"""Repository-scoped GitHub App transport and immutable PR evidence."""

import base64
import difflib
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

from review_core import Stop, coverage, locations, positive, require, sha, valid_path

API = "https://api.github.com"


def private(path):
    path = Path(path).expanduser()
    require(
        path.is_file() and not path.is_symlink() and not path.stat().st_mode & 0o077,
        "配置和私钥必须是私有普通文件，建议权限 600",
    )
    return path


def jwt(app_id, key):
    def encode(raw):
        return base64.urlsafe_b64encode(raw).rstrip(b"=")

    now = int(time.time())
    payload = json.dumps({"iss": str(app_id), "iat": now - 60, "exp": now + 480}).encode()
    message = encode(b'{"alg":"RS256","typ":"JWT"}') + b"." + encode(payload)
    signature = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(private(key))],
        input=message,
        capture_output=True,
        timeout=10,
        check=True,
    ).stdout
    return (message + b"." + encode(signature)).decode()


# Adapted from yeying-github/scripts/github_review.py, independent of local remotes.
class RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise Stop("GitHub 目标重定向，需重新核对仓库")


class Rejected(Stop):
    """GitHub explicitly rejected the request before applying the operation."""


class RateLimit(Rejected):
    def __init__(self, headers):
        self.until = max(
            int(time.time()) + int(headers.get("Retry-After", 60)), int(headers.get("X-RateLimit-Reset", 0))
        )
        super().__init__(f"GitHub 限流，暂停至 Unix 时间 {self.until}")


def send(token, url, method="GET", body=None):
    require(url.startswith(API + "/"), "GitHub 分页来源错误")
    require(token or (method == "GET" and body is None), "匿名模式禁止 GitHub 写入和 GraphQL")
    request = urllib.request.Request(
        url,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Accept": "application/vnd.github+json",
            **({"Authorization": "Bearer " + token} if token else {}),
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.build_opener(RejectRedirects()).open(request, timeout=30) as response:
            raw = response.read(16_000_001)
            require(len(raw) <= 16_000_000, "GitHub 响应过大")
            return json.loads(raw), response.headers.get("Link", "")
    except urllib.error.HTTPError as exc:
        if (
            exc.code == 429
            or exc.headers.get("Retry-After")
            or exc.headers.get("X-RateLimit-Remaining") == "0"
        ):
            raise RateLimit(exc.headers) from exc
        error = Rejected if exc.code in (400, 401, 403, 404, 405, 409, 422) else Stop
        raise error(f"GitHub HTTP {exc.code}，核实权限或远端状态") from exc
    except (OSError, ValueError) as exc:
        raise Stop("GitHub 响应不确定，需回读") from exc


def token_permissions(mode, read_protection, merge=False):
    write = mode != "dry_run"
    permissions = {
        "metadata": "read",
        "contents": "write" if merge else "read",
        "pull_requests": "write" if write else "read",
        "statuses": "read",
        "checks": "write" if write and not merge else "read",
    }
    if read_protection:
        permissions["administration"] = "read"
    return permissions


def check_grants(repo, grants, report):
    target = report["target"]
    require(repo["mode"] == "dry_run" and target in ("review", "merge"), "预检必须使用只读身份")
    require(repo.get("auth") == "app", "试写需要独立 GitHub App，当前为匿名只读")
    trial = repo.get("trial")
    require(trial and trial["number"] == report["number"], "请先在 trial 固定测试 PR 编号、基线和提交")
    expected = token_permissions("review", repo["read_protection"])
    if target == "merge":
        require(repo["checks"] and repo["read_protection"], "合并需指定 CI 来源并开启保护规则读取")
        expected["contents"] = "write"
    report["missing_permissions"] = [
        f"{key}={level}"
        for key, level in expected.items()
        if grants.get(key) != level and not (level == "read" and grants.get(key) == "write")
    ]
    require(not report["missing_permissions"], "App 安装权限不足")


class GitHub:
    def __init__(self, repo, merge=False, *, probe=None):
        self.repo = repo
        self.root = API + "/repos/" + repo["name"]
        if repo.get("auth") == "public":
            require(repo["mode"] == "dry_run" and not merge, "匿名模式仅允许只读预览")
            self.token, self.merge = None, False
            require(self.identity()["visibility"] == "public", "目标仓库未公开")
            return
        app = repo["app_id"]
        token = jwt(app, repo["key"])
        identity = send(token, API + "/app")[0]
        require(identity["id"] == app, "App 身份不符")
        installation = send(token, self.root + "/installation")[0]
        require(
            installation["id"] == repo["installation_id"]
            and installation["app_id"] == app
            and not installation.get("suspended_at"),
            "仓库安装身份不匹配或已停用",
        )
        require(not merge or repo["mode"] == "merge", "未授权合并")
        if probe is not None:
            check_grants(repo, installation.get("permissions", {}), probe)
        permissions = token_permissions(repo["mode"], repo["read_protection"], merge)
        result = send(
            token,
            API + f"/app/installations/{installation['id']}/access_tokens",
            "POST",
            {"repository_ids": [repo["id"]], "permissions": permissions},
        )[0]
        require(
            result["permissions"] == permissions
            and [r["id"] for r in result["repositories"]] == [repo["id"]],
            "令牌授权范围异常",
        )
        self.token = result["token"]
        self.merge = merge
        bot = send(self.token, API + "/users/" + quote(identity["slug"] + "[bot]"))[0]
        require(bot["type"] == "Bot" and bot["id"] == repo["bot_id"], "机器人身份错误")
        self.identity()

    def identity(self):
        result = self.get("")
        require(
            result["id"] == self.repo["id"] and result["full_name"] == self.repo["name"],
            "目标仓库 ID 或名称发生变化",
        )
        return result

    def get(self, path):
        return send(self.token, self.root + path)[0]

    def write(self, path, data, method="POST"):
        require(self.repo["mode"] != "dry_run" and self.merge == path.endswith("/merge"), "写操作未授权")
        return send(self.token, self.root + path, method, data)[0]

    def pages(self, path, key=None, *, rules=False):
        path += ("&" if "?" in path else "?") + "per_page=100"
        url = self.root + path
        suffix = path.split("?")[0]
        allowed = {self.root + suffix, API + f"/repositories/{self.repo['id']}" + suffix}
        seen, items, total = set(), {}, None
        while url:
            require(url not in seen and url.split("?")[0] in allowed, "分页发生循环或跨目标")
            seen.add(url)
            values, link = send(self.token, url)
            if key:
                total = values["total_count"]
                values = values[key]
            require(isinstance(values, list), "分页返回异常")
            for row in values:
                identity = json.dumps(row, sort_keys=True) if rules else row.get("id", row.get("filename"))
                require(identity and (identity not in items or items[identity] == row), "分页数据冲突")
                items[identity] = row
            match = re.search(r'<([^>]+)>;\s*rel="next"', link)
            require(match or 'rel="next"' not in link, "分页链接无法解析")
            url = match[1] if match else None
        require(total is None or len(items) == total, "GitHub 分页不完整")
        return list(items.values())

    def graphql(self, query, **variables):
        require(not query.lstrip().startswith("mutation") or self.merge, "未授权队列操作")
        result = send(self.token, API + "/graphql", "POST", {"query": query, "variables": variables})[0]
        require(not result.get("errors") and result.get("data"), "GraphQL 证据不完整或权限不足")
        return result["data"]

    def discover(self):
        if self.repo.get("trial"):
            # Do not enumerate unrelated PRs during an operator-scoped trial.
            return [self.repo["trial"]["number"]]
        base = quote(self.repo["base_branch"], safe="")
        return [
            p["number"]
            for p in self.pages(f"/pulls?state=open&base={base}&sort=created&direction=asc")
            if eligible(self.repo, p)
        ]

    def file(self, ref, path):
        require(valid_path(path), "无效的文件路径")
        item = self.get(f"/contents/{quote(path)}?ref={sha(ref)}")
        require(
            item["type"] == "file"
            and item["path"] == path
            and item["encoding"] == "base64"
            and item["size"] <= self.repo["max_bytes"],
            "无法完整读取指定版本的文件",
        )
        raw = base64.b64decode(item["content"])
        require(len(raw) == item["size"] and b"\0" not in raw, "文件不完整或为二进制")
        return raw.decode()

    def evidence(self, pr):
        base, head = sha(pr["base"]["sha"]), sha(pr["head"]["sha"])
        comparison = self.get(f"/compare/{base}...{head}?per_page=1")
        ancestor = sha(comparison["merge_base_commit"]["sha"])
        require(
            comparison["base_commit"]["sha"] == base and 0 < pr["changed_files"] <= 3000,
            "不可核实的 PR 基线或文件范围",
        )
        raw = self.pages(f"/pulls/{pr['number']}/files")
        fields = ("filename", "previous_filename", "status", "patch", "additions", "deletions", "changes")
        files = [{k: row[k] for k in fields if k in row} for row in raw]
        for f in files:
            if not f["changes"]:
                continue
            try:
                locations(f.get("patch"), f["additions"], f["deletions"])
            except Stop:
                old = (
                    ""
                    if f["status"] == "added"
                    else self.file(ancestor, f.get("previous_filename", f["filename"]))
                )
                new = "" if f["status"] == "removed" else self.file(head, f["filename"])
                f["patch"] = rebuild(old, new)
                f["rebuilt"] = True
        changed = coverage(files, pr)
        rules = {path: self.file(base, path) for path in self.repo["rules"]}
        return ancestor, files, changed, rules


def rebuild(old, new):
    # Keep git LF boundaries and mark a missing final newline explicitly.
    def lines(text):
        return re.findall(r"[^\n]*\n|[^\n]+$", text)

    require(len(old) + len(new) <= 100000, "补全差异超过预算")
    rows = list(difflib.unified_diff(lines(old), lines(new)))[2:]
    return "".join(row if row.endswith("\n") else row + "\n\\ No newline at end of file\n" for row in rows)


def eligible(repo, pr):
    base = pr["base"]
    return (
        positive(pr["number"])
        and pr["state"] == "open"
        and pr["draft"] is False
        and not pr.get("merged")
        and not pr["merged_at"]
        and pr["user"]["id"] != repo["bot_id"]
        and base["ref"] == repo["base_branch"]
        and base["repo"]["id"] == repo["id"]
        and base["repo"]["full_name"] == repo["name"]
        and bool(pr["head"]["repo"])
    )


def current(api, number, version=None):
    trial = api.repo.get("trial")
    require(not trial or number == trial["number"], "PR 不在试运行范围")
    pr = api.get(f"/pulls/{number}")
    require(pr["number"] == number and eligible(api.repo, pr), "跳过草稿、已关闭、自审或目标不匹配的 PR")
    if trial:
        require(
            (pr["base"]["sha"], pr["head"]["sha"]) == (trial["base"], trial["head"]),
            "试运行基线或提交已变化，需重新确认范围",
        )
    if version:
        require(
            (pr["base"]["sha"], pr["head"]["sha"], pr["head"]["repo"]["id"], pr["head"]["ref"])
            == tuple(version[k] for k in ("base", "head", "fork_id", "ref")),
            "基线、来源或提交变化，等待重审",
        )
    return pr
