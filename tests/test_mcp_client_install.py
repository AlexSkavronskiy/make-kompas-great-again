"""Подключение MKGA к Claude Desktop, Claude Code и Codex одной кнопкой (`mkga/mcp/client_install.py`).

Все файлы во временной папке (переменные окружения подменены), запись через сессию отката.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mkga.core.safe_io import BackupStore
from mkga.mcp import client_install
from mkga.mcp.client_config import ClientConfigError

try:
    import tomllib                     # Python 3.11+; проект поддерживает и 3.10 (CI)
except ImportError:
    tomllib = None

needs_tomllib = unittest.skipIf(tomllib is None, "tomllib есть только в Python 3.11+")


class ClientInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        env = {
            "USERPROFILE": str(self.home), "HOME": str(self.home),
            "APPDATA": str(self.tmp / "Roaming"), "LOCALAPPDATA": str(self.tmp / "Local"),
            "XDG_CONFIG_HOME": str(self.tmp / "cfg"),
        }
        env.pop("CODEX_HOME", None)
        self._env = mock.patch.dict("os.environ", env)
        self._env.start()
        os.environ.pop("CODEX_HOME", None)
        self.store = BackupStore(self.tmp / "store", trash=lambda p: p.unlink())

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def test_claude_code_keeps_other_servers_and_settings(self) -> None:
        path = self.home / ".claude.json"
        original = {"numStartups": 5, "mcpServers": {"other": {"type": "stdio", "command": "node", "args": []}}}
        path.write_text(json.dumps(original), encoding="utf-8")
        self.assertFalse(client_install.state("claude-code").connected)
        session = client_install.connect("claude-code", store=self.store)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["numStartups"], 5)
        self.assertIn("other", data["mcpServers"])
        self.assertEqual(data["mcpServers"]["mkga"]["type"], "stdio")
        self.assertTrue(client_install.state("claude-code").connected)
        self.assertTrue(session.changes)
        client_install.disconnect("claude-code", store=self.store)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("mkga", data["mcpServers"])
        self.assertIn("other", data["mcpServers"])

    def test_connect_can_be_undone(self) -> None:
        path = self.home / ".claude.json"
        path.write_text('{"a": 1}', encoding="utf-8")
        session = client_install.connect("claude-code", store=self.store)
        self.store.undo(session.info.id)
        self.assertEqual(path.read_text(encoding="utf-8"), '{"a": 1}')

    def test_broken_json_is_not_overwritten(self) -> None:
        path = self.home / ".claude.json"
        path.write_text("{oops", encoding="utf-8")
        with self.assertRaises(ClientConfigError):
            client_install.connect("claude-code", store=self.store)
        self.assertEqual(path.read_text(encoding="utf-8"), "{oops")
        self.assertTrue(client_install.state("claude-code").error)

    @needs_tomllib
    def test_codex_toml_table_replaced_and_removed(self) -> None:
        path = self.home / ".codex" / "config.toml"
        path.parent.mkdir()
        path.write_text('model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "x"\n', encoding="utf-8")
        client_install.connect("codex", store=self.store)
        client_install.connect("codex", read_only=True, store=self.store)   # повтор: заменить, не дублировать
        text = path.read_text(encoding="utf-8")
        data = tomllib.loads(text)
        self.assertEqual(data["model"], "gpt-5")
        self.assertEqual(data["mcp_servers"]["other"]["command"], "x")
        self.assertIn("--read-only", data["mcp_servers"]["mkga"]["args"])
        self.assertEqual(text.count("[mcp_servers.mkga]"), 1)
        self.assertTrue(client_install.state("codex").connected)
        client_install.disconnect("codex", store=self.store)
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("mkga", data["mcp_servers"])
        self.assertEqual(data["model"], "gpt-5")

    @needs_tomllib
    def test_codex_new_file(self) -> None:
        client_install.connect("codex", store=self.store)
        path = self.home / ".codex" / "config.toml"
        self.assertIn("mkga", tomllib.loads(path.read_text(encoding="utf-8"))["mcp_servers"])

    def test_disconnect_when_absent_touches_nothing(self) -> None:
        path = self.home / ".claude.json"
        path.write_text('{"x":1}', encoding="utf-8")
        session = client_install.disconnect("claude-code", store=self.store)
        self.assertFalse(session.changes)
        self.assertEqual(path.read_text(encoding="utf-8"), '{"x":1}')

    def test_dry_run_writes_nothing(self) -> None:
        session = client_install.connect("claude-desktop", store=self.store, dry_run=True)
        self.assertTrue(session.changes)
        self.assertFalse(client_install.client("claude-desktop").path().exists())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
