import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from project_config import ConfigError, load  # noqa: E402


class ProjectConfigTest(unittest.TestCase):
    def test_toml_config_uses_standard_project_path_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                '[project]\nurl = "http://localhost:8080"\naccess_key = "ak"\nsecret_key = "sk"\n',
                encoding="utf-8",
            )
            path.chmod(0o600)
            settings = load(path)
            self.assertEqual(settings.base_url, "http://localhost:8080")
            self.assertEqual(settings.access_key, "ak")
            self.assertEqual(settings.source, "file")

    def test_toml_config_allows_tester_workflow_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                '[project]\nurl = "http://localhost:8080"\naccess_key = "ak"\nsecret_key = "sk"\n'
                '[tester]\npath = "../tester"\n',
                encoding="utf-8",
            )
            path.chmod(0o600)
            settings = load(path)
            self.assertEqual(settings.base_url, "http://localhost:8080")

    def test_toml_config_loads_restricted_agent_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                '[project]\nurl = "http://localhost:8080"\naccess_key = "project-ak"\nsecret_key = "project-sk"\n'
                '[agent]\naccess_key = "agent-ak"\nsecret_key = "agent-sk"\n',
                encoding="utf-8",
            )
            path.chmod(0o600)
            settings = load(path)
            self.assertEqual(settings.access_key, "project-ak")
            self.assertEqual(settings.agent_access_key, "agent-ak")
            self.assertEqual(settings.agent_secret_key, "agent-sk")

    def test_agent_secret_requires_private_config_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text('[project]\nurl = "http://localhost:8080"\naccess_key = "ak"\nsecret_key = "sk"\n[agent]\nsecret_key = "agent-sk"\n', encoding="utf-8")
            path.chmod(0o644)
            with self.assertRaises(ConfigError):
                load(path)

    def test_agent_profile_requires_both_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text('[project]\nurl = "http://localhost:8080"\naccess_key = "ak"\nsecret_key = "sk"\n[agent]\naccess_key = "agent-ak"\n', encoding="utf-8")
            path.chmod(0o600)
            with self.assertRaisesRegex(ConfigError, "必须同时提供"):
                load(path)

    def test_environment_overrides_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                '[project]\nurl = "http://file"\naccess_key = "file-ak"\nsecret_key = "file-sk"\n',
                encoding="utf-8",
            )
            path.chmod(0o600)
            with mock.patch.dict(os.environ, {
                "YEYING_PROJECT_URL": "http://env",
                "YEYING_PROJECT_AK": "env-ak",
                "YEYING_PROJECT_SK": "env-sk",
            }, clear=False):
                settings = load(path)
            self.assertEqual(settings.base_url, "http://env")
            self.assertEqual(settings.access_key, "env-ak")
            self.assertEqual(settings.secret_key, "env-sk")
            self.assertEqual(settings.source, "env")

    def test_secret_config_requires_private_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text('[project]\nsecret_key = "sk"\n', encoding="utf-8")
            path.chmod(0o644)
            with self.assertRaises(ConfigError):
                load(path)

if __name__ == "__main__":
    unittest.main()
