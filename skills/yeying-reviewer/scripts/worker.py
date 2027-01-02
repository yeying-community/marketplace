"""Trusted entry point sent to the isolated container as Python source."""

import json
import subprocess
import sys
from pathlib import Path


def command(engine, model, schema, gateway):
    if engine == "codex":
        return [
            "codex",
            "exec",
            "--model",
            model,
            "--ephemeral",
            "--ignore-user-config",
            "-c",
            'model_provider="reviewer"',
            "-c",
            'model_providers.reviewer={name="reviewer",wire_api="responses",'
            'env_key="OPENAI_API_KEY",supports_websockets=false,base_url='
            + json.dumps(gateway + "/v1")
            + "}",
            "--no-subagents",
            "--no-read-memories",
            "--skip-git-repo-check",
            "--disable",
            "shell_tool",
            "--disable",
            "unified_exec",
            "--disable",
            "multi_agent",
            "--web-search",
            "disabled",
            "--sandbox",
            "read-only",
            "--json",
            "--output-schema",
            "schema.json",
            "--output-last-message",
            "last.json",
            "-",
        ]
    return [
        "claude",
        "--bare",
        "--model",
        model,
        "--print",
        "--no-session-persistence",
        "--permission-mode",
        "dontAsk",
        "--strict-mcp-config",
        "--tools",
        "",
        "--output-format",
        "json",
        "--json-schema",
        schema,
    ]


def main():
    engine, model, gateway = sys.argv[1:]
    # Gateway injects the real model credential and limits routes. No host env.
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8"}
    if engine == "codex":
        env.update(OPENAI_BASE_URL=gateway + "/v1", CODEX_API_KEY="proxy", OPENAI_API_KEY="proxy")
    else:
        env.update(
            ANTHROPIC_BASE_URL=gateway,
            ANTHROPIC_API_KEY="proxy",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        )
    data = json.load(sys.stdin)
    if not data:
        subprocess.run([engine, "--version"], env=env, check=True)
        return
    schema = json.dumps(data["schema"])
    Path("schema.json").write_text(schema)
    result = subprocess.run(
        command(engine, model, schema, gateway),
        env=env,
        input=data["prompt"].encode(),
        stdout=subprocess.PIPE,
        check=True,
    )
    if len(result.stdout) > 4_000_000:
        sys.exit(1)
    if engine == "codex":
        events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        if (
            not events
            or events[-1]["type"] != "turn.completed"
            or any(e["type"] in {"turn.failed", "error"} for e in events)
        ):
            sys.exit(1)
        session = next((e["thread_id"] for e in events if e["type"] == "thread.started"), None)
        output = Path("last.json").read_text()
    else:
        message = json.loads(result.stdout)
        if message["is_error"] is not False or message["subtype"] != "success":
            sys.exit(1)
        session = message.get("session_id")
        output = json.dumps(message["structured_output"])
    print(json.dumps([session, output]))


if __name__ == "__main__":
    main()
