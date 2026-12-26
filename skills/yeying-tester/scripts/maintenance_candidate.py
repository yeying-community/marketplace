"""Run the candidate's complete Playwright project inside the verification sandbox."""
from __future__ import annotations

from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading


@contextmanager
def catalog(source, output):
    subprocess.run(["npm", "run", "build"], cwd=source, check=True)
    for name in ("index.json", "packages.json", "tools/index.json", "tools/packages.json"):
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
    with serve(output) as url:
        yield url


@contextmanager
def serve(output):
    handler = partial(SimpleHTTPRequestHandler, directory=str(output))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


def run_project(project, env):
    command = ["node", "node_modules/@playwright/test/cli.js", "test",
               "--config=playwright.safe.config.ts", "--workers=1", "--project=" + project]
    if project == "node" and env.get("TESTER_HOST_VERIFIED_CASES"):
        command.extend(["--grep-invert", env.pop("TESTER_HOST_VERIFIED_CASES")])
    if project not in ("book", "marketplace"):
        command = ["xvfb-run", "-a", "-s", "-screen 0 1920x1080x24", *command]
    return subprocess.run(command, env=env).returncode


def main(project):
    env = {**os.environ, **json.loads(Path("/fixture.json").read_text())}
    env.update(TESTER_LOCAL_SOURCE_MODE="1", TESTER_SCHEDULED_FULL="1", TEST_TITLE_LANG="zh",
               TESTER_ENV_FILE="/dev/null", TEST_ENV="local", PWWORKERS="1",
               TESTER_RUNTIME_DIR="/tmp/runtime", PLAYWRIGHT_BROWSERS_PATH="/browsers",
               ROUTER_TEST_AUTH_CACHE_PATH="/tmp/router-auth.json",
               TESTER_ANALYSIS_RESULTS_FILE=f"/results/{project}.json")
    if project in ("warehouse", "node", "router"):
        # A fresh local identity. The signing material never leaves the sandbox.
        wallet = json.loads(subprocess.check_output([
            "node", "-e", "const w=require('ethers').Wallet.createRandom();"
            "console.log(JSON.stringify([w.privateKey,w.address]))",
        ], text=True))
        env[project.upper() + "_WALLET_PRIVATE_KEY"] = wallet[0]
        env[project.upper() + "_EXPECTED_ADDRESS"] = wallet[1]
    if project in ("node", "orchestrator", "wallet", "chat", "project", "social"):
        env.update(MAILPIT_URL="http://127.0.0.1:8025", NODE_IDENTITY_EMAIL_E2E_ENABLED="true")
    if project == "warehouse":
        env["WAREHOUSE_WEBDAV_PREFIX"] = "/dav"
    if project in ("book", "marketplace"):
        # Work only on a scratch copy. Builds may update generated catalogs.
        source = Path("/tmp") / project
        shutil.copytree("/workspace/repositories/" + project, source, symlinks=True,
                        ignore=shutil.ignore_patterns(".git"))
        if project == "book":
            env["BOOK_REPO_PATH"] = str(source)
            reader = source / "reader"
            action = "ci" if (reader / "package-lock.json").exists() else "install"
            subprocess.run(["npm", action, "--no-audit", "--no-fund", "--ignore-scripts"],
                           cwd=reader, check=True)
            output = Path("/tmp/book-site")
            subprocess.run(["npm", "run", "build", "--", "--outDir", str(output)], cwd=reader, check=True)
            if not (output / "index.html").is_file():
                raise ValueError("Reader build did not publish the home page.")
            with serve(output) as url:
                env["BOOK_BASE_URL"] = url
                return run_project(project, env)
        else:
            env["MARKETPLACE_REPO_PATH"] = str(source)
            with catalog(source, Path("/tmp/catalog")) as url:
                env["MARKETPLACE_LOCAL_BASE_URL"] = url
                return run_project(project, env)
    return run_project(project, env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
