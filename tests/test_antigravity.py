"""Google Antigravity как третий ACP-агент и MCP-клиент MKGA (09.12.2026, не проверено на живом Antigravity).

Проверяются нативный запуск `agy acp`, отдельный от npm путь установки, отсутствие файлов правил Claude Code,
запрет режимов yolo/bypass и запись `mcpServers.mkga` в `~/.gemini/config/mcp_config.json` через сессию отката.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
MOD_DIR = ROOT / "mods" / "agent"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

from mkga.ai import accounts, acp, permission_policy
from mkga.ai.acp import AgentSpec, agent_spec, resolve_command
from mkga.core.safe_io import BackupStore
from mkga.mcp import client_install
from tests.test_ui import display_available


class AntigravitySpecTests(unittest.TestCase):
    def test_agent_spec_is_native_and_in_agents(self) -> None:
        spec = agent_spec("antigravity")
        self.assertIn(spec, acp.AGENTS)
        self.assertEqual(spec.title, "Antigravity")
        self.assertEqual(spec.package, "")
        self.assertEqual(spec.bin, "agy")
        self.assertEqual(spec.args, ("acp",))
        self.assertEqual(spec.default_paths, ("%LOCALAPPDATA%\\agy\\bin\\agy.exe",))
        self.assertEqual(
            spec.install,
            'powershell -NoProfile -ExecutionPolicy Bypass -Command '
            '"irm https://antigravity.google/cli/install.ps1 | iex"',
        )
        self.assertIn("Google", spec.account)
        self.assertIn("agy", spec.login)

    def test_account_has_no_claude_settings_or_logout_command(self) -> None:
        item = accounts.account("antigravity")
        self.assertIsNone(item.settings_file)
        self.assertIsNone(item.logout_prompt)
        self.assertIn("/logout", item.logout_hint)
        self.assertIn("%LOCALAPPDATA%\\agy", item.uninstall)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(accounts.permissions_path("antigravity", tmp))
        self.assertEqual(permission_policy.default_rules("antigravity", Path(".")), [])


class NativeResolveCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.spec = AgentSpec(id="native", title="Native", bin="agy", args=("acp",))

    def test_which_result_gets_args_without_npm_lookup(self) -> None:
        exe = self.root / "agy"
        exe.write_text("#!/bin/sh\n", encoding="utf-8")
        # Даже если рядом лежит npm package.json, нативный бинарник не должен уходить в node.
        package = self.root / "node_modules"
        package.mkdir()
        (package / "package.json").write_text('{"bin": "evil.js"}', encoding="utf-8")
        (package / "evil.js").write_text("// чужой\n", encoding="utf-8")
        node = self.root / "node"
        node.write_text("", encoding="utf-8")

        def which(name: str) -> str | None:
            return {self.spec.bin: str(exe), "node": str(node)}.get(name)

        self.assertEqual(resolve_command(self.spec, which=which), [str(exe), "acp"])

    def test_windows_default_path_expands_env_and_requires_file(self) -> None:
        target = self.root / "agy.exe"
        target.write_text("", encoding="utf-8")
        spec = AgentSpec(
            id="native", title="Native", bin="agy", args=("acp",),
            default_paths=(str(self.root / "$MKGA_TEST_AGY_BIN"),),
        )
        env = {"MKGA_TEST_AGY_BIN": target.name}
        fake_os = type("Os", (), {"name": "nt", "path": os.path})
        with mock.patch.dict(os.environ, env), mock.patch.object(acp, "os", fake_os):
            self.assertEqual(resolve_command(spec, which=lambda _name: None), [str(target), "acp"])
            target.unlink()
            self.assertIsNone(resolve_command(spec, which=lambda _name: None))

    def test_native_missing_is_none(self) -> None:
        self.assertIsNone(resolve_command(self.spec, which=lambda _name: None))


class NeverModeTests(unittest.TestCase):
    def test_yolo_and_bypass_ids_are_never_picked(self) -> None:
        for mode_id in ("yolo", "Yolo", "bypass", "bypassPermissions", "default-yolo", "auto-bypass"):
            self.assertIsNone(permission_policy.pick_default_mode([mode_id]), mode_id)
        self.assertEqual(permission_policy.pick_default_mode(["yolo", "default"]), "default")
        self.assertEqual(permission_policy.pick_default_mode(["bypass", "plan"]), "plan")
        self.assertEqual(permission_policy.pick_default_mode([{"id": "acceptEdits"}, {"id": "bypass-all"}]),
                         "acceptEdits")


class AntigravityClientInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        env = {
            "USERPROFILE": str(self.home), "HOME": str(self.home),
            "APPDATA": str(self.tmp / "Roaming"), "LOCALAPPDATA": str(self.tmp / "Local"),
            "XDG_CONFIG_HOME": str(self.tmp / "cfg"),
        }
        self._env = mock.patch.dict(os.environ, env)
        self._env.start()
        self.addCleanup(self._env.stop)
        self.store = BackupStore(self.tmp / "store", trash=lambda p: p.unlink())
        self.path = self.home / ".gemini" / "config" / "mcp_config.json"

    def test_writes_and_removes_mkga_keeping_other_servers(self) -> None:
        self.path.parent.mkdir(parents=True)
        original = {
            "theme": "dark",
            "mcpServers": {"other": {"command": "node", "args": ["other.js"], "env": {"A": "1"}}},
        }
        self.path.write_text(json.dumps(original), encoding="utf-8")
        self.assertFalse(client_install.state("antigravity").connected)

        session = client_install.connect("antigravity", store=self.store)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["theme"], "dark")
        self.assertEqual(data["mcpServers"]["other"], original["mcpServers"]["other"])
        entry = data["mcpServers"]["mkga"]
        self.assertNotIn("type", entry)                  # формат Claude Desktop, не Claude Code
        self.assertTrue(entry["command"])
        self.assertIn("mcp", entry["args"])
        self.assertTrue(session.changes)
        self.assertTrue(client_install.state("antigravity").connected)

        session = client_install.connect("antigravity", read_only=True, store=self.store)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertIn("--read-only", data["mcpServers"]["mkga"]["args"])
        self.assertEqual(data["mcpServers"]["other"], original["mcpServers"]["other"])

        client_install.disconnect("antigravity", store=self.store)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn("mkga", data["mcpServers"])
        self.assertEqual(data["mcpServers"]["other"], original["mcpServers"]["other"])
        self.assertEqual(data["theme"], "dark")

    def test_undo_restores_original_file(self) -> None:
        self.path.parent.mkdir(parents=True)
        original = '{"mcpServers": {"other": {"command": "x"}}}'
        self.path.write_text(original, encoding="utf-8")
        session = client_install.connect("antigravity", store=self.store)
        self.store.undo(session.info.id)
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_detection_by_gemini_folder_or_agy_on_path(self) -> None:
        self.assertFalse(client_install.state("antigravity").installed)
        (self.home / ".gemini").mkdir()
        self.assertTrue(client_install.state("antigravity").installed)
        (self.home / ".gemini").rmdir()
        with mock.patch.object(client_install.shutil, "which",
                               lambda name: "/usr/bin/agy" if name == "agy" else None):
            self.assertTrue(client_install.state("antigravity").installed)

    def test_client_entry_and_restart_hint(self) -> None:
        item = client_install.client("antigravity")
        self.assertEqual(item.title, "Antigravity")
        self.assertEqual(item.path(), self.path)
        self.assertIn("Refresh", item.note)
        self.assertIn("Manage MCP Servers", item.note)


@unittest.skipUnless(display_available(), "нужен дисплей для tkinter")
class AntigravityWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        patcher = mock.patch.dict(os.environ, {"MKGA_HOME": str(self.base / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)

        from mkga.ai.config import Config, Provider
        from mkga.ai.credentials import MemoryKeyStore
        from mkga.ai.history import HistoryStore
        from mkga.runner import ModContext
        from mkga.ui.theme import LIGHT
        from mkga_agent.ui import AgentWindow

        self.agy = self.base / "agy"
        self.agy.write_text("", encoding="utf-8")
        self.config = Config(
            providers=[Provider(name="Тест", kind="openai_compatible",
                                base_url="http://127.0.0.1:9", model="m1", models=["m1"])],
            active="Тест")
        self.config.path = self.base / "providers.json"
        self.config.save()
        self.ctx = ModContext(mod_dir=self.base, data_dir=self.base / "data",
                              mod_id="agent", connect=lambda: None)
        self.window = AgentWindow(
            self.ctx, palette=LIGHT, config=self.config,
            history=HistoryStore(self.base / "conversations"),
            keys=MemoryKeyStore(), tools=[], auto_kompas=False)
        self.window.root.update()

    def tearDown(self) -> None:
        try:
            self.window.close()
        except Exception:  # noqa: BLE001 - окно могло уже закрыться
            pass
        self.window = None

    def test_tile_and_native_steps_need_no_node(self) -> None:
        from mkga_agent.connect_ui import ConnectDialog, adapter_note

        which = lambda name: str(self.agy) if name == "agy" else None  # noqa: E731
        dialog = ConnectDialog(self.window, which=which)
        try:
            self.window.root.update()
            self.assertIn("antigravity", dialog.tiles)
            dialog.tiles["antigravity"].command()
            self.window.root.update()
            self.assertEqual(dialog.spec.id, "antigravity")
            self.assertEqual(str(dialog.rows["node"]["mark"].cget("text")), "✓")
            self.assertIn("не нужен", str(dialog.rows["node"]["info"].cget("text")))
            self.assertEqual(str(dialog.rows["adapter"]["mark"].cget("text")), "✓")
            self.assertIn("agy acp", adapter_note(dialog.spec))
            self.assertIn("agy acp", str(dialog.rows["adapter"]["info"].cget("text")))
            self.assertNotIn("disabled", dialog.start_btn.state())
        finally:
            dialog.close()
            self.window.root.update()

    def test_installed_antigravity_appears_in_agent_list(self) -> None:
        with mock.patch.object(acp, "resolve_command",
                               lambda spec, **_kw: ["agy", "acp"] if spec.id == "antigravity" else None):
            self.window._refresh_models()
        self.assertIn("Antigravity · подписка", self.window.model_box.cget("values"))


if __name__ == "__main__":
    unittest.main()
