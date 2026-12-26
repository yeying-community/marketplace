# YeYing Tester Skill

[简体中文](README_CN.md)

Use `$yeying-tester` to assess YeYing Tester release evidence, review E2E coverage and configuration, investigate test batches, measure stability, and design cases using the included E2E standard. A bounded maintenance command supports headless analysis and configured source repair, verification and PR delivery.

### Configuration

Use a Tester release that supports `/api/v1/analysis/`. Sign in with the administrator's wallet and issue a read-only token in **Skill 分析 Token**. Create `~/.config/yeying/tester.json` with the Tester origin and issued token. Set its permissions with `chmod 600 ~/.config/yeying/tester.json`.

```json
{
  "url": "https://tester.tidukongjian.com",
  "token": "<issued read-only token>"
}
```

Each invocation reads the current settings. Loopback origins support HTTP. Existing scripts and CI can supply both `YEYING_TESTER_URL` and `YEYING_TESTER_TOKEN`. When both variables are nonempty they take precedence. Otherwise the script reads both settings from the file. An explicit `tester.py --config <json>` overrides environment credentials.

From the skill directory, verify access with `python3 scripts/tester.py overview`. The administrator can revoke the token in the same console panel. Report links are accessible through an authorized wallet session.

### Maintenance

Create the separate private `~/.config/yeying/tester/maintenance.json` from [the example](assets/maintenance.json.example). Read [maintenance operations](references/maintenance.md) before configuring model authentication, repository scope, verification or GitHub delivery. Python 3.10+, Git, a working Codex CLI and Linux bubblewrap are required for the model phases. Collection uses only the Python standard library.

```bash
python3 scripts/maintenance.py doctor
python3 scripts/maintenance.py run --collect-only
python3 scripts/maintenance.py verify-project warehouse
python3 scripts/maintenance.py run --project router
python3 scripts/maintenance.py status
```

The command executes once and exits. It does not install or enable a scheduler. Analysis is the default. Source repair and GitHub delivery require explicit configuration, fresh passing real-service E2E evidence and the separate `yeying-github` credentials. The model receives neither the Tester token nor GitHub credentials. Existing source checkouts and production deployments are preserved.

Failure exports require the new `/failures` analysis endpoint. On an older local Tester installation, an explicitly configured `published_report_root` can read the already-sanitized project CSV exports. Missing exports remain unavailable evidence. Private raw logs are never used as a fallback.

Use `verify-project` to run a complete configured project on current community main without invoking the model or delivering a PR. The local-source runner needs the batch lock, installed Tester, packaged browsers, Node and project middleware. A configured check can still fail. See the guide for the optional installed Node database and real bot checks.

Run `python3 -m unittest discover -s tests -v` to test the maintenance implementation. These framework tests do not replace the community products' real E2E runs. See [upstream methods](references/upstream-methods.md) for pinned open-source references.
