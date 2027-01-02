import fcntl
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).parents[1] / "scripts" / "catalog_cycle.py"
SPEC = importlib.util.spec_from_file_location("yeying_router_catalog_cycle", SCRIPT)
CATALOG_CYCLE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(CATALOG_CYCLE)


def result(outcome="no_change"):
    return {
        "outcome": outcome,
        "summary": "catalog checked",
        "migration_version": None,
        "providers": [],
        "scanned_providers": ["openai"],
        "models": [],
        "search_queries": ["site:platform.openai.com/docs/models OpenAI model catalog"],
        "sources": [],
        "tests": [],
        "blockers": [],
    }


class ResultValidationTests(unittest.TestCase):
    def test_accepts_no_change(self):
        no_change = result()
        no_change["sources"] = [{"provider_id": "openai", "url": "https://provider.example/models", "checked_at": "2026-12-27T01:00:00Z", "claim": "OpenAI public model catalog checked"}]
        self.assertEqual(CATALOG_CYCLE.validate_agent_result(no_change, dry_run=False, inventory={"openai"})["outcome"], "no_change")

    def test_candidate_requires_dry_run_and_source(self):
        candidate = result("candidate_found")
        candidate["sources"] = [{"provider_id": "openai", "url": "https://provider.example/models", "checked_at": "2026-12-27T01:00:00Z", "claim": "OpenAI public model catalog checked"}]
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "read-only rehearsal"):
            CATALOG_CYCLE.validate_agent_result(candidate, dry_run=False, inventory={"openai"})
        self.assertEqual(CATALOG_CYCLE.validate_agent_result(candidate, dry_run=True, inventory={"openai"})["outcome"], "candidate_found")

    def test_pr_requires_evidence_changed_models_and_passing_tests(self):
        pr = result("prepared")
        pr.update({
            "migration_version": "202612270100_refresh_test_catalog",
            "providers": ["openai"],
            "scanned_providers": ["openai", "anthropic"],
            "models": ["gpt-example"],
            "sources": [
                {"provider_id": "openai", "url": "https://platform.openai.com/docs/models", "checked_at": "2026-12-27T01:00:00Z", "claim": "official list includes model"},
                {"provider_id": "anthropic", "url": "https://docs.anthropic.com/en/docs/about-claude/models", "checked_at": "2026-12-27T01:00:00Z", "claim": "public model catalog checked with page coverage recorded"},
            ],
            "tests": [{"command": "go test ./internal/admin/model", "exit_code": 0, "summary": "passed"}],
        })
        self.assertEqual(CATALOG_CYCLE.validate_agent_result(pr, dry_run=False, inventory={"openai"})["outcome"], "prepared")
        pr["tests"][0]["exit_code"] = False
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "passing test receipts"):
            CATALOG_CYCLE.validate_agent_result(pr, dry_run=False, inventory={"openai"})

    def test_blocked_result_cannot_claim_a_pr(self):
        blocked = result("blocked")
        blocked["blockers"] = ["Search MCP unavailable"]
        blocked["pr_url"] = "https://github.com/yeying-community/router/pull/123"
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "schema"):
            CATALOG_CYCLE.validate_agent_result(blocked, dry_run=False, inventory={"openai"})

    def test_no_change_requires_the_source_inventory_even_if_claimed_scan_is_consistent(self):
        value = result()
        value["sources"] = [{"provider_id": "openai", "url": "https://provider.example/models",
                             "checked_at": "2026-12-27T01:00:00Z", "claim": "catalog"}]
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "inventory"):
            CATALOG_CYCLE.validate_agent_result(value, dry_run=True, inventory={"openai", "deepseek"})


class ScopedEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.value = result("candidate_found")
        self.value.update(
            scanned_providers=["baidu", "hunyuan"], providers=["hunyuan"], models=["hy4-flash"],
            search_queries=["baidu lifecycle", "hunyuan protocols"],
            summary="hy4-flash 支持 OpenAI Chat Completions、Responses、Anthropic Messages。",
            sources=[
                {"provider_id": "baidu", "url": "https://cloud.baidu.com/doc/qianfan",
                 "checked_at": "2027-01-02T00:23:23Z", "claim": "退役并建议迁移至 DeepSeek-V4.1-Flash。"},
                {"provider_id": "hunyuan", "url": "https://cloud.tencent.com/document/product/1823/130079",
                 "checked_at": "2027-01-02T00:25:00Z",
                 "claim": "原生支持 OpenAI Chat Completions、OpenAI Responses 和 Anthropic Messages。"},
            ],
        )

    def validate(self):
        return CATALOG_CYCLE.validate_agent_result(
            self.value, dry_run=True, inventory={"baidu", "hunyuan"}, strict_scope=True,
            provider_universe={"baidu", "hunyuan", "openai", "anthropic", "deepseek"},
        )

    def test_compatibility_and_replacement_prose_preserves_original_evidence(self):
        original = json.dumps(self.value)
        self.assertEqual(self.validate()["outcome"], "candidate_found")
        self.assertEqual(json.dumps(self.value), original)

    def test_prose_exceptions_do_not_apply_to_queries_or_structured_ids(self):
        for field, extra in (("search_queries", "supports OpenAI Responses"),
                             ("search_queries", "迁移至 DeepSeek-V4.1-Flash"),
                             ("scanned_providers", "openai"), ("providers", "deepseek")):
            with self.subTest(field=field, extra=extra), self.assertRaises(CATALOG_CYCLE.ScopeError):
                self.value[field].append(extra)
                self.validate()
            self.value[field].pop()
        self.value["sources"][0]["provider_id"] = "deepseek"
        with self.assertRaises(CATALOG_CYCLE.ScopeError):
            self.validate()

    def test_independent_references_and_external_sources_still_block(self):
        for extra in ("另查 OpenAI Responses 定价", "也核验了 Anthropic", "迁移至 deepseek.com",
                      "迁移至 deepseek-v4.example", "支持 OpenAI Responses/pricing",
                      "迁移至 DeepSeek-V4.1-Flash 后查询 deepseek 的文档"):
            self.value["sources"][0]["claim"] = "兼容 OpenAI Responses。" + extra
            with self.subTest(extra=extra), self.assertRaises(CATALOG_CYCLE.ScopeError):
                self.validate()
        self.value["sources"][0].update(claim="supports OpenAI Responses", url="https://docs.anthropic.com/models")
        with self.assertRaises(CATALOG_CYCLE.ScopeError):
            self.validate()

    def test_malformed_scoped_sources_fail_closed(self):
        for field in ("claim", "url"):
            source = self.value["sources"][0]
            original = source.pop(field)
            with self.subTest(missing=field), self.assertRaises(CATALOG_CYCLE.ScopeError):
                self.validate()
            for invalid in (None, [], 42, " "):
                source[field] = invalid
                with self.subTest(field=field, invalid=invalid), self.assertRaises(CATALOG_CYCLE.ScopeError):
                    self.validate()
            source[field] = original


class CatalogPromptContractTests(unittest.TestCase):
    def test_provider_token_detection_covers_official_domain_labels(self):
        self.assertTrue(CATALOG_CYCLE.provider_token_present("https://docs.anthropic.com/models", "anthropic"))
        self.assertTrue(CATALOG_CYCLE.provider_token_present("site:platform.openai.com", "openai"))
        self.assertTrue(CATALOG_CYCLE.provider_token_present("Also checked Anthropic.", "anthropic"))
        self.assertFalse(CATALOG_CYCLE.provider_token_present("https://example.com/myanthropicmodel", "anthropic"))

    def test_scheduled_prompt_requires_regional_and_time_window_review(self):
        prompt = CATALOG_CYCLE.cycle_prompt({"search_mcp_server": "public-search"}, dry_run=True)
        for required in (
            "regional conditions",
            "peak and off-peak periods",
            "provider IANA time zones",
            "effective dates",
            "Never infer pricing region from channel adapter settings",
            "do not change request precharge or user settlement",
        ):
            self.assertIn(required, prompt)

    def test_gateway_can_report_a_blocker_before_the_first_query(self):
        value = result("blocked")
        value.update(search_queries=[], scanned_providers=[], blockers=["MCP unavailable"])
        self.assertEqual(CATALOG_CYCLE.validate_agent_result(value, dry_run=True, inventory={"openai"}), value)

    def test_out_of_scope_provider_is_rejected_even_if_fully_evidenced(self):
        value = result()
        value["scanned_providers"].append("other")
        value["sources"] = [{"provider_id": provider, "url": "https://provider.example/models",
                             "checked_at": "2026-12-27T01:00:00Z", "claim": "catalog"}
                            for provider in value["scanned_providers"]]
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "outside"):
            CATALOG_CYCLE.validate_agent_result(value, dry_run=False, inventory={"openai"}, strict_scope=True)

    def test_scoped_complete_result_accepts_only_the_assigned_inventory(self):
        value = result()
        value["sources"] = [{"provider_id": "openai", "url": "https://provider.example/models",
                              "checked_at": "2026-12-27T01:00:00Z", "claim": "catalog"}]
        self.assertEqual(
            CATALOG_CYCLE.validate_agent_result(value, dry_run=False, inventory={"openai"}, strict_scope=True)["outcome"],
            "no_change",
        )
        value["scanned_providers"].append("anthropic")
        value["sources"].append({"provider_id": "anthropic", "url": "https://provider.example/other",
                                 "checked_at": "2026-12-27T01:00:00Z", "claim": "catalog"})
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "outside"):
            CATALOG_CYCLE.validate_agent_result(value, dry_run=False, inventory={"openai"}, strict_scope=True)

    def test_scoped_result_rejects_out_of_assignment_search_or_evidence_citations(self):
        value = result()
        value["sources"] = [{"provider_id": "openai", "url": "https://provider.example/models",
                              "checked_at": "2026-12-27T01:00:00Z", "claim": "catalog"}]
        value["search_queries"] = ["check anthropic official models"]
        with self.assertRaisesRegex(CATALOG_CYCLE.ScopeError, "outside the current assignment"):
            CATALOG_CYCLE.validate_agent_result(
                value, dry_run=True, inventory={"openai"}, provider_universe={"openai", "anthropic"},
                strict_scope=True,
            )
        value["search_queries"] = ["check assigned provider models"]
        value["sources"][0]["claim"] = "comparison confirms anthropic model is distinct"
        with self.assertRaisesRegex(CATALOG_CYCLE.ScopeError, "outside the current assignment"):
            CATALOG_CYCLE.validate_agent_result(
                value, dry_run=True, inventory={"openai"}, provider_universe={"openai", "anthropic"},
                strict_scope=True,
            )

    def test_prompt_names_scope_digest_and_cycle_assignment(self):
        scope = ["baidu", "deepseek"]
        prompt = CATALOG_CYCLE.cycle_prompt(
            {"search_mcp_server": "public-search"}, dry_run=True,
            scope=scope, selected=["deepseek"],
        )
        self.assertIn('Configured provider scope IDs: ["baidu", "deepseek"]', prompt)
        self.assertIn("Provider scope SHA-256: " + CATALOG_CYCLE.provider_scope_digest(scope), prompt)
        self.assertIn('Selected IDs for this cycle: ["deepseek"]', prompt)


class RotationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = {"provider_rotation": "weekly", "state_dir": directory.name}
        self.state = Path(directory.name) / "provider-week.json"
        self.inventory = {f"p{i}": i * 3 for i in range(22)}

    def plan(self, when, persist=False):
        return CATALOG_CYCLE.provider_plan(self.config, self.inventory, when, persist=persist)

    def test_default_preserves_full_catalog(self):
        self.config.pop("provider_rotation")
        self.assertEqual(self.plan("2026-12-27T15:00:00Z", True),
                         {"mode": "all", "selected": sorted(self.inventory)})
        self.assertFalse(self.state.exists())

    def test_every_provider_once_group_sizes_differ_by_at_most_one(self):
        for size in range(1, 80):
            inventory = {f"p{i}": i // 2 for i in range(size)}
            groups = CATALOG_CYCLE.weekly_groups(inventory)
            self.assertEqual(groups, CATALOG_CYCLE.weekly_groups(dict(reversed(list(inventory.items())))))
            self.assertEqual(len(groups), 7)
            self.assertCountEqual([p for group in groups.values() for p in group], inventory.keys())
            sizes = [len(group) for group in groups.values()]
            self.assertLessEqual(max(sizes) - min(sizes), 1)
        groups = self.plan("2026-12-27T15:00:00Z")["groups"]
        self.assertEqual(sorted(map(len, groups.values())), [3] * 6 + [4])
        self.assertEqual({ids[0] for ids in groups.values()}, {f"p{i}" for i in range(15, 22)})

    def test_shanghai_week_boundary_and_dry_run(self):
        sunday = self.plan("2026-12-27T15:59:59Z")
        monday = self.plan("2026-12-27T16:00:00Z")
        self.assertEqual((sunday["week_start"], sunday["weekday"]), ("2026-12-21", "sun"))
        self.assertEqual((monday["week_start"], monday["weekday"]), ("2026-12-28", "mon"))
        self.assertEqual(monday["selected"], monday["groups"]["mon"])
        self.assertFalse(self.state.exists())

    def test_same_week_retries_stable_new_inventory_next_monday(self):
        first = self.plan("2026-12-28T15:00:00Z", True)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        self.inventory.update(p0=500, new=900)
        self.assertEqual(self.plan("2026-12-28T15:30:00Z", True)["selected"], first["selected"])
        self.inventory.pop("p10")
        later = self.plan("2027-01-03T15:00:00Z", True)
        self.assertEqual(later["groups"], first["groups"])
        self.assertEqual(later["removed"], ["p10"])
        self.assertEqual(later["deferred"], ["new"])
        self.assertEqual(self.plan("2027-01-04T15:00:00Z", True)["selected"][0], "new")
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "future"):
            self.plan("2027-01-03T15:00:00Z", True)

    def test_scope_limits_all_and_weekly_plans(self):
        scope = ["p1", "p3", "p8", "p13", "p17", "p20", "p21"]
        self.config["provider_scope"] = scope
        self.config["provider_rotation"] = "all"
        all_plan = self.plan("2026-12-27T15:00:00Z")
        self.assertEqual(all_plan["selected"], sorted(scope))
        self.assertEqual(all_plan["scope"], sorted(scope))
        self.assertEqual(all_plan["unassigned_count"], len(self.inventory) - len(scope))
        self.config["provider_rotation"] = "weekly"
        weekly = self.plan("2026-12-27T15:00:00Z")
        self.assertEqual(set(provider for group in weekly["groups"].values() for provider in group), set(scope))
        self.assertTrue(all(set(group) <= set(scope) for group in weekly["groups"].values()))
        self.assertEqual(len(weekly["selected"]), len(weekly["groups"]["sun"]))
        self.assertEqual(weekly["scope_sha256"], CATALOG_CYCLE.provider_scope_digest(scope))

    def test_scope_rejects_missing_id_and_rotation_scope_changes(self):
        self.config["provider_scope"] = ["p0", "missing"]
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "missing from the current"):
            self.plan("2026-12-28T15:00:00Z")
        self.config["provider_scope"] = ["p0", "p1", "p2"]
        first = self.plan("2026-12-28T15:00:00Z", True)
        saved = json.loads(self.state.read_text())
        self.assertEqual(saved["provider_scope"], first["scope"])
        self.assertEqual(saved["provider_scope_sha256"], first["scope_sha256"])
        self.config["provider_scope"] = ["p0", "p1", "p3"]
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "changed during the current weekly rotation"):
            self.plan("2026-12-29T15:00:00Z", True)

    def test_rejects_modified_weekly_group_members_and_removed_scope(self):
        self.config["provider_scope"] = ["p0", "p1"]
        self.plan("2026-12-28T15:00:00Z", True)
        saved = json.loads(self.state.read_text())
        saved["model_counts"]["p2"] = 17
        self.state.write_text(json.dumps(saved))
        with self.assertRaises(CATALOG_CYCLE.ScopeError):
            self.plan("2026-12-29T15:00:00Z")
        self.config.pop("provider_scope")
        with self.assertRaises(CATALOG_CYCLE.ScopeError):
            self.plan("2026-12-29T15:00:00Z")

    def test_scoped_weekly_state_isolated_from_legacy_rotation_state(self):
        legacy = self.plan("2026-12-28T15:00:00Z", True)
        self.assertIn("model_counts", json.loads(self.state.read_text()))
        self.config["provider_scope"] = ["p0", "p1"]
        legacy_state = json.loads(self.state.read_text())
        legacy_state.pop("provider_scope")
        legacy_state.pop("provider_scope_sha256")
        self.state.write_text(json.dumps(legacy_state))
        self.state.chmod(0o600)
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "predates provider_scope"):
            self.plan("2026-12-29T15:00:00Z", True)
        new_state = self.state.parent / "domestic" / "provider-week.json"
        self.config["state_dir"] = str(new_state.parent)
        scoped = self.plan("2026-12-29T15:00:00Z", True)
        self.assertTrue(set(scoped["selected"]) <= {"p0", "p1"})
        self.assertNotEqual(legacy["scope_sha256"], scoped["scope_sha256"])

    def test_merged_model_counts_are_deduplicated(self):
        root = self.state.parent
        folder = root / CATALOG_CYCLE.MODEL_DIR
        folder.mkdir(parents=True)
        (folder / "provider_migration_snapshot.go").write_text(
            "//go:embed provider_migration_snapshot.json\n//go:embed provider_extra.json\n")
        for name, models in (("provider_migration_snapshot", ["base"]), ("provider_extra", ["base", "new"])):
            (folder / (name + ".json")).write_text(json.dumps(
                [{"Provider": "Example", "ModelDetails": [{"model": model} for model in models]}]))
        self.assertEqual(CATALOG_CYCLE.provider_inventory(root), {"example": 2})

    def test_only_one_new_literal_upsert_for_changed_providers(self):
        version = "202612270100_refresh_catalog"
        previous = "func mainVersionedMigrations() []versionedMigration {\n\treturn []versionedMigration{"
        end = "\n\t}\n}\n\nfunc runMainVersionedMigrations(db *gorm.DB) error {"
        entry = """
        {
            Version:     "202612270100_refresh_catalog",
            Description: "official model updates",
            Up: func(tx *gorm.DB) error {
                return upsertProviderMigrationProvidersWithDB(tx, "openai", "xai")
            },
        },"""
        def verify(changes):
            CATALOG_CYCLE.check_weekly_migration(previous + end, previous + changes + end, version, {"openai", "xai"})

        verify(entry)
        for change in (entry.replace("xai", "other"), entry + entry, entry.replace("return ", "sideEffect()\nreturn "),
                       entry.replace('"openai", "xai"', 'allProviderMigrationCatalogProviders...')):
            with self.assertRaises(CATALOG_CYCLE.CycleError):
                verify(change)


class ConfigTests(unittest.TestCase):
    def test_requires_owner_only_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            router = root / "router"
            router.mkdir()
            config = {
                "schema_version": 1,
                "router_repo": str(router),
                "state_dir": str(root / "state"),
                "lock_file": str(root / "run" / "lock"),
                "codex_command": "/usr/bin/true",
                "codex_home": str(root / "codex"),
                "github_config": str(root / "github.toml"),
                "search_mcp_server": "web-research",
            }
            path = root / "config.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            path.chmod(0o640)
            with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "owner"):
                CATALOG_CYCLE.load_config(str(path))

    def test_provider_scope_must_be_nonempty_unique_and_canonical(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            router = root / "router"
            router.mkdir()
            base = {
                "schema_version": 1,
                "router_repo": str(router),
                "state_dir": str(root / "state"),
                "lock_file": str(root / "run" / "lock"),
                "codex_command": "/usr/bin/true",
                "codex_home": str(root / "codex"),
                "github_config": str(root / "github.toml"),
                "search_mcp_server": "web-research",
            }
            path = root / "config.json"
            for scope in ([], ["openai", "openai"], ["OpenAI"], ["bad id"], [""]):
                path.write_text(json.dumps({**base, "provider_scope": scope}), encoding="utf-8")
                path.chmod(0o600)
                with self.subTest(scope=scope), self.assertRaises(CATALOG_CYCLE.CycleError):
                    CATALOG_CYCLE.load_config(path)
            path.write_text(json.dumps({**base, "provider_scope": ["xai", "openai"]}), encoding="utf-8")
            path.chmod(0o600)
            loaded = CATALOG_CYCLE.load_config(path)
            self.assertEqual(loaded["provider_scope"], ["openai", "xai"])

    def test_state_and_lock_must_be_outside_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            router = root / "router"
            router.mkdir()
            path = root / "config.json"
            path.write_text(json.dumps({
                "schema_version": 1,
                "router_repo": str(router),
                "state_dir": str(router / "state"),
                "lock_file": str(root / "lock"),
                "codex_command": "/usr/bin/true",
                "codex_home": str(root / "codex"),
                "github_config": str(root / "github.toml"),
                "search_mcp_server": "web-research",
            }), encoding="utf-8")
            path.chmod(0o600)
            with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "outside the Router repository"):
                CATALOG_CYCLE.load_config(str(path))


class StateTests(unittest.TestCase):
    def test_fetch_retry_is_limited_to_remote_reads(self):
        with mock.patch.object(CATALOG_CYCLE, "git", side_effect=[CATALOG_CYCLE.CycleError("timeout"), ""]) as git, \
                mock.patch.object(CATALOG_CYCLE.time, "sleep"):
            CATALOG_CYCLE.fetch_main(Path("/repo"), "upstream")
        self.assertEqual(git.call_count, 2)
        self.assertEqual(git.call_args_list[0], git.call_args_list[1])
        self.assertEqual(git.call_args.args[1], "fetch")
        with mock.patch.object(CATALOG_CYCLE, "git", side_effect=CATALOG_CYCLE.CycleError("timeout")) as git, \
                mock.patch.object(CATALOG_CYCLE.time, "sleep"), self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "origin/main"):
            CATALOG_CYCLE.fetch_main(Path("/repo"), "origin")
        self.assertEqual(git.call_count, 3)

    def test_model_verification_uses_offline_hosts_and_no_host_network(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(CATALOG_CYCLE.shutil, "which", return_value="/usr/bin/bwrap"), \
                mock.patch.object(CATALOG_CYCLE, "run_capture", return_value="/gomodcache"), \
                mock.patch.object(subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            CATALOG_CYCLE.check_models(Path("/checkout"), Path(directory), {"tests": []})
        command = run.call_args.args[0]
        self.assertIn("--unshare-all", command)
        self.assertNotIn("--share-net", command)
        host_path = command.index("/etc/hosts")
        self.assertEqual(command[host_path - 2], "--ro-bind")
        fixture = Path(command[host_path - 1])
        self.assertEqual(fixture, SCRIPT.resolve().parents[1] / "assets/offline-test.hosts")
        self.assertIn("192.0.2.1 api.deepseek.com", fixture.read_text())
        self.assertEqual(command[-3:], ["go", "test", "./internal/admin/model"])

    def test_prunes_run_receipts_to_configured_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            runs = state / "runs"
            runs.mkdir(mode=0o700)
            (runs / "unrelated").mkdir()
            for index in range(1, 5):
                run = runs / f"20261227T000000-000000000-{index}"
                run.mkdir()
                (run / "receipt.json").write_text("{}")
                os.utime(run, (index, index))
            CATALOG_CYCLE.prune_run_dirs(state, 2)
            self.assertEqual(sorted(item.name for item in runs.iterdir()),
                             ["20261227T000000-000000000-3", "20261227T000000-000000000-4", "unrelated"])


class InstallationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve() / "cron account"
        self.home.mkdir(mode=0o700)
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
        self.codex = self.home / ".codex"
        self.codex.mkdir(mode=0o700)
        self.installed = self.codex / "skills/yeying-router"
        shutil.copytree(SCRIPT.parents[1], self.installed, ignore=shutil.ignore_patterns("__pycache__"))
        self.wrapper = self.installed / "scripts/catalog-scheduled.sh"
        self.controller = self.installed / "scripts/catalog_cycle.py"
        self.github = self.codex / "skills/yeying-github"
        (self.github / "scripts").mkdir(parents=True)
        (self.github / "SKILL.md").touch()
        for script in ("github_delivery.py", "github_review.py"):
            (self.github / "scripts" / script).write_text("raise AssertionError('unexpected delivery')\n")
        github_config = self.home / ".yeying/skills/github/config.toml"
        github_config.parent.mkdir(parents=True)
        github_config.touch(mode=0o600)
        self.repo = self.home / "code/router-catalog"
        model = self.repo / CATALOG_CYCLE.MODEL_DIR
        model.mkdir(parents=True)
        (model / "provider_migration_snapshot.json").write_text('[{"Provider":"openai"}]')
        (model / "provider_migration_snapshot.go").write_text("//go:embed provider_migration_snapshot.json\n")
        (model / "migration_runner.go").write_text("package model\n")
        (self.repo / "docs").mkdir()
        (self.repo / "docs/README.md").write_text("# Docs\n")
        for args in (["init", "--quiet", "--initial-branch=main"], ["add", "."], ["commit", "--quiet", "-m", "base"],
                     ["remote", "add", "origin", "https://github.com/example/router.git"],
                     ["remote", "add", "upstream", "https://github.com/yeying-community/router.git"]):
            subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True)
        self.base = CATALOG_CYCLE.git(self.repo, "rev-parse", "HEAD")
        self.state = self.home / ".local/state/yeying/router-catalog"
        self.config = self.home / ".config/yeying/router/catalog.json"
        self.config.parent.mkdir(parents=True)
        fake = self.home / "fake-codex"
        fake.write_text("""#!/usr/bin/env python3
import sys, json, os
from pathlib import Path
if sys.argv[1:] == ["mcp", "list", "--json"]:
    print(json.dumps([{"name":"search", "enabled":True}]))
    sys.exit()
assert sys.argv[1:4] == ["--ask-for-approval", "never", "exec"]
assert sys.argv[sys.argv.index("--disable")+1] == "multi_agent" and "--no-subagents" not in sys.argv
assert sys.argv[sys.argv.index("--sandbox")+1] == "read-only" and "--add-dir" not in sys.argv
assert "YEYING_GITHUB_CONFIG" not in os.environ
assert Path.cwd() != Path.home() / "code/router-catalog"
assert "openai" in sys.argv[-1]
schema = json.loads(Path(sys.argv[sys.argv.index("--output-schema")+1]).read_text())
data = json.loads(os.environ["ANSWER"])
assert set(data) == set(schema["required"])
if os.environ.get("SIMULATE_FAILURE"):
    Path("untracked.json").write_text("candidate")
    sys.exit(1)
Path(sys.argv[sys.argv.index("--output-last-message")+1]).write_text(json.dumps(data))
""")
        fake.chmod(0o700)
        config = json.loads((self.installed / "assets/catalog.json.example").read_text())
        config.update(codex_command=str(fake), search_mcp_server="search")
        self.config.write_text(json.dumps(config))
        self.config.chmod(0o600)
        response = result()
        response["sources"] = [{"provider_id": "openai", "url": "https://provider.example/models",
                                "checked_at": "2026-12-27T01:00:00Z", "claim": "catalog"}]
        self.env["ANSWER"] = json.dumps(response)

    def invoke(self, *args, expected=0):
        proc = subprocess.run(args, cwd=self.home, capture_output=True, env=self.env, text=True, timeout=30)
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        return proc.stdout

    def test_installed_commands_work_from_an_unrelated_directory(self):
        self.assertEqual(json.loads(self.invoke(sys.executable, self.controller, "doctor"))["status"], "ready")
        self.assertIn("cycle=no_change", self.invoke("bash", self.wrapper, "--dry-run"))
        latest = json.loads(self.invoke(sys.executable, self.controller, "status"))
        self.assertTrue(latest["dry_run"])
        run_dir = self.state / "runs" / latest["run_id"]
        self.assertEqual((run_dir / "receipt.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(CATALOG_CYCLE.git(self.repo, "status", "--porcelain"), "")

    def test_explicit_path_and_model_failure_preserve_checkout(self):
        alt = self.config.rename(self.home / "other file.json")
        self.env["SIMULATE_FAILURE"] = "1"
        self.assertIn("cycle=failed", self.invoke("bash", self.wrapper, alt, "--dry-run", expected=1))
        self.assertEqual(CATALOG_CYCLE.git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertFalse((self.repo / "untracked.json").exists())
        self.assertFalse(list(self.state.rglob(".git")))

    def test_invalid_rotation_is_rejected(self):
        config = json.loads(self.config.read_text())
        config["provider_rotation"] = "daily"
        self.config.write_text(json.dumps(config))
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "provider_rotation"):
            CATALOG_CYCLE.load_config(self.config)

    def test_weekly_preview_and_empty_day_do_not_run_model_or_pin_state(self):
        config = json.loads(self.config.read_text())
        config["provider_rotation"] = "weekly"
        self.config.write_text(json.dumps(config))
        plan = json.loads(self.invoke(sys.executable, self.controller, "plan"))
        self.assertFalse(self.state.exists())
        self.assertEqual(plan["groups"]["mon"], ["openai"])
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(CATALOG_CYCLE, "utc_now", return_value="2026-12-27T15:00:00Z"), \
                mock.patch.object(CATALOG_CYCLE, "run_codex") as model:
            self.assertEqual(CATALOG_CYCLE.execute_cycle(CATALOG_CYCLE.load_config(self.config), dry_run=True), 0)
            model.assert_not_called()
        latest = json.loads((self.state / "latest.json").read_text())
        self.assertEqual(latest["outcome"], "skipped")
        self.assertEqual(latest["provider_plan"]["selected"], [])
        self.assertFalse((self.state / "provider-week.json").exists())

    def test_assignment_violation_is_recorded_as_blocked(self):
        config = json.loads(self.config.read_text())
        config["provider_scope"] = ["openai"]
        self.config.write_text(json.dumps(config))
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(CATALOG_CYCLE, "run_codex", side_effect=CATALOG_CYCLE.ScopeError("out-of-scope provider")):
            self.assertEqual(CATALOG_CYCLE.execute_cycle(CATALOG_CYCLE.load_config(self.config), dry_run=True), 2)
        latest = json.loads((self.state / "latest.json").read_text())
        self.assertEqual(latest["outcome"], "blocked")
        self.assertEqual(latest["provider_scope"]["provider_ids"], ["openai"])
        self.assertEqual(latest["blockers"], ["out-of-scope provider"])

    def test_scheduler_and_manual_runs_share_the_lock(self):
        self.state.mkdir(mode=0o700, parents=True)
        with (self.state / "catalog-cycle.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("already_running", self.invoke("bash", self.wrapper))
            self.assertFalse((self.state / "latest.json").exists())

    def test_dirty_source_is_never_cleaned(self):
        other = self.repo / "other"
        other.write_text("operator work")
        self.invoke("bash", self.wrapper, "--dry-run", expected=1)
        self.assertEqual(other.read_text(), "operator work")
        self.assertIn("clean", json.loads((self.state / "latest.json").read_text())["error"])

    def candidate(self):
        work = self.home / "work"
        CATALOG_CYCLE.prepare_checkout(self.repo, work, dry_run=True)
        CATALOG_CYCLE.git(work, "update-ref", "refs/remotes/upstream/main", self.base)
        model = work / CATALOG_CYCLE.MODEL_DIR
        name = "provider_catalog_refresh_20261227.json"
        (model / name).write_text('[{"Provider":"openai"}]\n')
        (model / "provider_migration_snapshot.go").write_text(
            "//go:embed provider_migration_snapshot.json\n//go:embed " + name + "\n")
        (model / "migration_runner.go").write_text("202612271000_refresh_test_catalog\n")
        (model / "provider_catalog_refresh_20261227_test.go").write_text("package model\n")
        record = work / CATALOG_CYCLE.RECORDS / "2026-12-27.md"
        record.parent.mkdir(parents=True)
        record.write_text("test record\n")
        (work / "docs/README.md").write_text("new entry\n")
        return work

    def test_prepared_change_allows_only_catalog_files(self):
        work = self.candidate()
        version = "202612271000_refresh_test_catalog"
        self.assertTrue(CATALOG_CYCLE.stage_catalog(work, self.base, version))
        (work / "channel.go").write_text("out of scope")
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "only catalog"):
            CATALOG_CYCLE.stage_catalog(work, self.base, version)

    def test_weekly_snapshot_must_match_reviewed_ids(self):
        work = self.candidate()
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "Snapshot provider"):
            CATALOG_CYCLE.stage_catalog(work, self.base, "202612271000_refresh_test_catalog",
                                        changed_providers={"another"})

    def scoped_candidate(self, *, snapshot_providers=("openai",), migration_providers=("openai",), test_provider_ids=()):
        work = self.home / f"scoped-work-{len(list(self.home.glob('scoped-work-*')))}"
        model = work / CATALOG_CYCLE.MODEL_DIR
        model.mkdir(parents=True)
        (work / "docs").mkdir()
        (work / "docs/README.md").write_text("# Docs\n")
        (model / "provider_migration_snapshot.json").write_text(json.dumps([
            {"Provider": "openai"}, {"Provider": "anthropic"}, {"Provider": "deepseek"}
        ]))
        loader = model / "provider_migration_snapshot.go"
        loader.write_text("//go:embed provider_migration_snapshot.json\n")
        boundary = "\n\t}\n}\n\nfunc runMainVersionedMigrations(db *gorm.DB) error {"
        previous = "func mainVersionedMigrations() []versionedMigration {\n\treturn []versionedMigration{" + boundary
        (model / "migration_runner.go").write_text(previous)
        self._git_init(work)
        CATALOG_CYCLE.git(work, "update-ref", "refs/remotes/upstream/main", CATALOG_CYCLE.git(work, "rev-parse", "HEAD"))
        version = "202612271000_refresh_openai_catalog"
        snapshot_name = "provider_catalog_refresh_20261227.json"
        providers = [{"Provider": provider} for provider in snapshot_providers]
        (model / snapshot_name).write_text(json.dumps(providers))
        loader.write_text(loader.read_text() + "//go:embed " + snapshot_name + "\n")
        ids = ", ".join(json.dumps(provider) for provider in migration_providers)
        entry = (
            "\n        { Version: \"" + version + "\", Description: \"official update\", "
            "Up: func(tx *gorm.DB) error { return upsertProviderMigrationProvidersWithDB(tx, " + ids + ") }, },"
        )
        (model / "migration_runner.go").write_text(previous.replace(boundary, entry + boundary))
        test_body = "package model\n"
        if test_provider_ids:
            test_body += "func TestProviderAssignment(t *testing.T) {\n"
            test_body += "\tproviders := []string{" + ", ".join(json.dumps(i) for i in test_provider_ids) + "}\n"
            test_body += "\t_ = providers\n}\n"
        (model / "provider_openai_test.go").write_text(test_body)
        record = work / CATALOG_CYCLE.RECORDS / "2026-12-27.md"
        record.parent.mkdir(parents=True)
        record.write_text("review record\n")
        (work / "docs/README.md").write_text("# Docs\n- Model catalog\n")
        return work, version

    def _git_init(self, work):
        for args in (["init", "--quiet", "--initial-branch=main"], ["config", "user.name", "Test"],
                     ["config", "user.email", "test@example.invalid"], ["add", "."],
                     ["commit", "--quiet", "-m", "base"],
                     ["remote", "add", "origin", "https://github.com/example/router.git"],
                     ["remote", "add", "upstream", "https://github.com/yeying-community/router.git"]):
            subprocess.run(["git", *args], cwd=work, env=self.env, check=True, capture_output=True)

    def test_scoped_snapshot_and_migration_must_match_changed_providers(self):
        work, version = self.scoped_candidate()
        start = CATALOG_CYCLE.git(work, "rev-parse", "HEAD")
        tree = CATALOG_CYCLE.stage_catalog(work, start, version,
                                           assigned_providers={"openai", "deepseek"},
                                           changed_providers={"openai"})
        self.assertTrue(tree)
        outside, outside_version = self.scoped_candidate(snapshot_providers=("openai", "deepseek"))
        outside_start = CATALOG_CYCLE.git(outside, "rev-parse", "HEAD")
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "Snapshot provider IDs differ"):
            CATALOG_CYCLE.stage_catalog(outside, outside_start, outside_version,
                                        assigned_providers={"openai"}, changed_providers={"openai"})
        wrong_migration, wrong_version = self.scoped_candidate(migration_providers=("openai", "deepseek"))
        wrong_start = CATALOG_CYCLE.git(wrong_migration, "rev-parse", "HEAD")
        with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "Migration provider IDs differ"):
            CATALOG_CYCLE.stage_catalog(wrong_migration, wrong_start, wrong_version,
                                        assigned_providers={"openai", "deepseek"}, changed_providers={"openai"})
        wrong_test, wrong_test_version = self.scoped_candidate(test_provider_ids=("anthropic",))
        wrong_test_start = CATALOG_CYCLE.git(wrong_test, "rev-parse", "HEAD")
        with self.assertRaisesRegex(CATALOG_CYCLE.ScopeError, "Provider reference outside the current assignment"):
            CATALOG_CYCLE.stage_catalog(wrong_test, wrong_test_start, wrong_test_version,
                                        assigned_providers={"openai", "deepseek"}, changed_providers={"openai"})
        unknown_test, unknown_test_version = self.scoped_candidate(test_provider_ids=("provider-not-in-catalog",))
        unknown_test_start = CATALOG_CYCLE.git(unknown_test, "rev-parse", "HEAD")
        with self.assertRaisesRegex(CATALOG_CYCLE.ScopeError, "Provider reference outside the current assignment"):
            CATALOG_CYCLE.stage_catalog(unknown_test, unknown_test_start, unknown_test_version,
                                        assigned_providers={"openai", "deepseek"}, changed_providers={"openai"})

    def test_scoped_publish_requires_daily_assignment_before_tests_or_delivery(self):
        work, version = self.scoped_candidate()
        config = {"router_repo": str(work), "provider_rotation": "weekly", "provider_scope": ["deepseek", "openai"]}
        receipt = {
            "start_sha": CATALOG_CYCLE.git(work, "rev-parse", "HEAD"),
            "diagnostics": {"origin": "example/router", "upstream": "yeying-community/router"},
            "provider_plan": {"scope": config["provider_scope"], "selected": ["deepseek"]},
            "result": {"migration_version": version, "providers": ["openai"], "tests": []},
        }
        with mock.patch.object(CATALOG_CYCLE, "check_models") as verify:
            with self.assertRaisesRegex(CATALOG_CYCLE.ScopeError, "outside the assigned"):
                CATALOG_CYCLE.publish(config, self.home, receipt)
            verify.assert_not_called()
        self.assertNotIn("delivery_attempted", receipt)
        self.assertEqual(CATALOG_CYCLE.git(work, "rev-parse", "HEAD"), receipt["start_sha"])

    def test_scoped_candidate_cannot_hide_providers_by_dropping_existing_embeds(self):
        work, version = self.scoped_candidate()
        loader = work / CATALOG_CYCLE.MODEL_DIR / "provider_migration_snapshot.go"
        loader.write_text(loader.read_text().splitlines()[-1] + "\n")
        with self.assertRaisesRegex(CATALOG_CYCLE.ScopeError, "preserve all existing"):
            CATALOG_CYCLE.stage_catalog(work, CATALOG_CYCLE.git(work, "rev-parse", "HEAD"), version,
                                        assigned_providers={"openai"}, changed_providers={"openai"})

    def test_weekly_scope_rejects_tests_for_another_day_in_same_scope(self):
        work, version = self.scoped_candidate(test_provider_ids=("deepseek",))
        start = CATALOG_CYCLE.git(work, "rev-parse", "HEAD")
        with self.assertRaisesRegex(CATALOG_CYCLE.ScopeError, "outside the current assignment: deepseek"):
            CATALOG_CYCLE.stage_catalog(
                work, start, version,
                assigned_providers={"openai"},
                changed_providers={"openai"},
            )

    def test_compatibility_prose_is_allowed_in_records_only(self):
        work, version = self.scoped_candidate()
        start = CATALOG_CYCLE.git(work, "rev-parse", "HEAD")
        record = next((work / CATALOG_CYCLE.RECORDS).glob("*.md"))
        record.write_text("支持 Anthropic Messages，旧型号建议迁移至 DeepSeek-V4.1-Flash。\n")
        CATALOG_CYCLE.stage_catalog(work, start, version, assigned_providers={"openai"}, changed_providers={"openai"})
        test = work / CATALOG_CYCLE.MODEL_DIR / "provider_openai_test.go"
        test.write_text("package model\n// supports Anthropic Messages\n")
        with self.assertRaisesRegex(CATALOG_CYCLE.ScopeError, "outside the current assignment: anthropic"):
            CATALOG_CYCLE.stage_catalog(work, start, version, assigned_providers={"openai"}, changed_providers={"openai"})

    def test_weekly_scope_rejects_verification_record_referencing_another_day(self):
        work, version = self.scoped_candidate()
        record = next((work / CATALOG_CYCLE.RECORDS).glob("*.md"))
        record.write_text("catalog checked for openai and deepseek\n")
        start = CATALOG_CYCLE.git(work, "rev-parse", "HEAD")
        with self.assertRaisesRegex(CATALOG_CYCLE.ScopeError, "Provider reference outside the current assignment: deepseek"):
            CATALOG_CYCLE.stage_catalog(
                work, start, version,
                assigned_providers={"openai"},
                changed_providers={"openai"},
            )

    def test_failed_verification_stops_before_commit_or_delivery(self):
        work = self.candidate()
        receipt = {"start_sha": self.base, "result": {"migration_version": "202612271000_refresh_test_catalog",
                   "tests": []}, "diagnostics": {"origin": "example/router", "upstream": "yeying-community/router"}}
        with mock.patch.object(CATALOG_CYCLE, "check_models", side_effect=CATALOG_CYCLE.CycleError("tests failed")):
            with self.assertRaisesRegex(CATALOG_CYCLE.CycleError, "tests failed"):
                CATALOG_CYCLE.publish({"router_repo": str(work)}, self.home, receipt)
        self.assertEqual(CATALOG_CYCLE.git(work, "rev-parse", "HEAD"), self.base)
        self.assertNotIn("delivery_attempted", receipt)
        self.assertIn("provider_catalog_refresh_20261227.json", (self.home / "candidate.patch").read_text())

    def test_controller_commits_and_checks_published_head_in_disposable_clone(self):
        work = self.candidate()
        version = "202612271000_refresh_test_catalog"
        url = "https://github.com/yeying-community/router/pull/42"
        origin, base = CATALOG_CYCLE.repository_route(work)
        receipt = {"start_sha": self.base, "result": {"migration_version": version, "tests": []},
                   "diagnostics": {"origin": origin, "upstream": base}}
        config = {"router_repo": str(work), "codex_home": str(self.codex),
                  "github_config": str(self.home / ".yeying/skills/github/config.toml"),
                  "current_run_dir": str(self.home)}
        events = []
        real_run = CATALOG_CYCLE.run_capture

        def fake_external(command, **kwargs):
            if command[0] == "git":
                if "fetch" in command:
                    return ""
                return real_run(command, **kwargs)
            head = CATALOG_CYCLE.git(work, "rev-parse", "HEAD")
            self.assertNotEqual(head, self.base)
            if command[1].endswith("github_delivery.py"):
                if "--dry-run" in command:
                    events.append("preview")
                    return ""
                events.append("publish")
                CATALOG_CYCLE.git(work, "update-ref", "refs/remotes/origin/main", head)
                return "created PR: " + url
            events.append(command[2])
            report = {"evidence_status": "current", "preflight_status": "evidence_ready", "head": {"sha": head},
                      "origin_comparison": {"remote_sha": self.base}, "pr_status": "open",
                      "pr": {"url": url, "number": 42, "head": {"sha": head, "repository": origin, "ref": "main"},
                             "base": {"repository": base, "ref": "main"}}}
            Path(command[command.index("--output") + 1]).write_text(json.dumps(report))
            return ""

        with mock.patch.dict(os.environ, self.env), mock.patch.object(CATALOG_CYCLE, "run_capture", fake_external), \
                mock.patch.object(CATALOG_CYCLE, "check_models", side_effect=lambda *args: events.append("verify")):
            CATALOG_CYCLE.publish(config, self.home, receipt)
        self.assertEqual(events, ["verify", "preflight", "preview", "publish", "pr-status"])
        self.assertEqual(receipt["published_pr"]["url"], url)
        self.assertEqual(receipt["result"]["outcome"], "pr_ready")
        self.assertEqual(CATALOG_CYCLE.git(self.repo, "rev-parse", "HEAD"), self.base)


if __name__ == "__main__":
    unittest.main()
