"""隔离 Claude 安装管理接口，在临时用户目录核验正式来源、安装范围和用户设置保留。"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import install_claude as installer


class ClaudeFirstInstallTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(root)
        self.config = self.root / "user config"
        self.config.mkdir()
        self.settings = self.config / "settings.json"
        self.enterContext(patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config)}))
        self.markets = []
        self.plugins = []
        self.mutations = []
        self.enterContext(patch.object(installer, "claude", side_effect=self.official))
        self.enterContext(patch("sys.stdin.isatty", return_value=True))

    def official(self, cwd, *args, listing=False):
        # 模拟仅官方管理命令产生的结果。调用路径始终与被调用项目及它的覆盖设置隔离。
        self.assertFalse(any(Path(cwd).iterdir()))
        if args == ("marketplace", "list", "--json") and listing:
            return self.markets
        if args == ("list", "--json") and listing:
            return self.plugins
        self.mutations.append(args)
        if args == ("marketplace", "add", installer.URL + "#" + installer.REF, "--scope", "user"):
            self.markets.append({"name": installer.MARKET, "source": "git",
                                 "url": installer.URL, "ref": installer.REF})
        elif args == ("install", installer.PLUGIN, "--scope", "user"):
            self.plugins.append({"id": installer.PLUGIN, "enabled": True, "scope": "user"})
        else:
            self.fail(args)

    def run_install(self, *args):
        with patch("sys.argv", ["install_claude.py", *args]), patch("builtins.input", side_effect=AssertionError):
            with redirect_stdout(io.StringIO()) as output:
                installer.main()
        return output.getvalue()

    def test_first_install_and_repeat_in_another_project_leave_settings_absent(self):
        for name in ("project-a", "project-b"):
            project = self.root / name
            project.mkdir()
            previous = Path.cwd()
            try:
                os.chdir(project)
                self.run_install()
            finally:
                os.chdir(previous)
            self.assertEqual([], list(project.iterdir()))
        self.assertEqual([("marketplace", "add", installer.URL + "#" + installer.REF, "--scope", "user"),
                          ("install", installer.PLUGIN, "--scope", "user")], self.mutations)
        self.assertEqual([], list(self.config.iterdir()))

    def test_existing_auto_settings_are_kept_byte_for_byte(self):
        for original in (b'{"theme": "dark", "autoMode": {"environment": ["$defaults", "custom"], "allow": []}}',
                         b'{"autoMode": null}'):
            with self.subTest(original=original):
                if self.settings.exists():
                    self.settings.chmod(0o600)
                self.settings.write_bytes(original)
                self.settings.chmod(0o400)
                self.run_install()
                self.run_install()
                self.assertEqual(original, self.settings.read_bytes())
                self.assertEqual([self.settings], list(self.config.iterdir()))
        self.assertEqual(2, len(self.mutations))

    def test_conflicting_market_and_disabled_plugin_fail_closed(self):
        for url, ref in ((installer.URL, "other-branch"), ("https://example.invalid/other.git", installer.REF)):
            with self.subTest(url=url, ref=ref):
                self.markets[:] = [{"name": installer.MARKET, "source": "git", "url": url, "ref": ref}]
                with self.assertRaisesRegex(ValueError, "同名市场"):
                    self.run_install()
                self.assertFalse(self.mutations)
        self.markets.clear()
        self.run_install()
        self.plugins[0]["enabled"] = False
        with self.assertRaisesRegex(ValueError, "停用"):
            self.run_install()
        self.assertFalse(self.settings.exists())
        self.assertEqual(2, len(self.mutations))

    def test_declaration_conflict_and_invalid_files_preserve_original(self):
        for original in (b'{"extraKnownMarketplaces":{"xy-workflow":{"source":{"source":"directory"}}}}',
                         b'{"a":1,"a":2}', b'invalid'):
            with self.subTest(original=original):
                self.settings.write_bytes(original)
                with self.assertRaises(ValueError):
                    self.run_install()
                self.assertEqual(original, self.settings.read_bytes())
                self.assertFalse(self.mutations)

    def test_removed_configuration_option_does_not_change_user_state(self):
        with patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit) as rejected:
            self.run_install("--configure-source")
        self.assertEqual(2, rejected.exception.code)
        self.assertEqual([], self.mutations)
        self.assertEqual([], list(self.config.iterdir()))
