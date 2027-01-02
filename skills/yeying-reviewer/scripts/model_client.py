"""Run one approved client on a dedicated internal Docker bridge."""

import json
import re
import subprocess
import uuid
from pathlib import Path

from review_core import RESULT, Stop, require

ROOT = Path(__file__).resolve().parent
INSTRUCTIONS = (ROOT.parent / "references/instructions.md").read_text()
WORKER = (ROOT / "worker.py").read_text()


def unique(pairs):
    require(len(pairs) == len(dict(pairs)), "模型返回重复字段")
    return dict(pairs)


def docker(args, payload=b"", timeout=20):
    try:
        proc = subprocess.run(
            ["docker", *args], input=payload, capture_output=True, check=False, timeout=timeout
        )
    except subprocess.TimeoutExpired as exc:
        raise Stop("模型或隔离环境超时") from exc
    require(proc.returncode == 0, "模型或隔离环境执行失败")
    return proc.stdout


class Client:
    def __init__(self, repo):
        self.repo = repo
        self.sessions = []

    def invoke(self, payload):
        repo = self.repo
        image = json.loads(docker(["image", "inspect", repo["image"]]))[0]
        require(
            image["Id"] == repo["image"] and not image["Config"].get("Volumes"),
            "必须使用受信任且无数据卷的固定镜像",
        )
        net = json.loads(docker(["network", "inspect", repo["network"]]))[0]
        peers = list(net["Containers"].values())
        require(
            net["Internal"] is True
            and net["Driver"] == "bridge"
            and len(peers) == 1
            and peers[0]["IPv4Address"].split("/")[0] == repo["gateway_ip"]
            and peers[0]["Name"] == repo["gateway_name"],
            "需要仅连接模型网关的内部网络",
        )
        name = "yeying-review-" + uuid.uuid4().hex
        args = [
            "run",
            "-i",
            "--rm",
            "--pull=never",
            "--name",
            name,
            "--network",
            net["Id"],
            "--dns",
            "127.0.0.1",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=65534:65534",
            "--workdir=/tmp",
            "--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777",
            "--pids-limit=96",
            "--memory=1g",
            "--cpus=1",
            "--log-driver=none",
            "--entrypoint=python3",
            repo["image"],
            "-I",
            "-c",
            WORKER,
            repo["engine"],
            repo["model"],
            f"http://{repo['gateway_ip']}:{repo['gateway_port']}",
        ]
        try:
            return docker(args, payload, 300)
        except Stop:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False, timeout=20)
            raise

    def doctor(self):
        require(self.invoke(b"{}").strip(), "无法确定客户端版本")

    def __call__(self, data):
        prompt = INSTRUCTIONS + "\n" + json.dumps(data, ensure_ascii=False)
        require(len(prompt.encode()) <= self.repo["max_bytes"], "材料超过模型预算，未抽样评审")
        try:
            raw = self.invoke(json.dumps({"prompt": prompt, "schema": RESULT}).encode())
            require(0 < len(raw) <= 500000, "模型输出为空或超限")
            session, output = json.loads(raw)
            self.sessions.append(
                session if re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(session or "")) else "未取得"
            )
            return json.loads(output, object_pairs_hook=unique)
        except (ValueError, TypeError) as exc:
            raise Stop("模型输出不是完整 JSON") from exc
