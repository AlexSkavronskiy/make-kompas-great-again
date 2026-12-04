"""Тесты подключения ИИ-клиентов к MCP-серверу (`mkga/mcp/client_config.py`)."""

import argparse
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from mkga.core.safe_io import BackupStore

try:
    import tomllib                     # Python 3.11+; проект поддерживает и 3.10 (CI)
except ModuleNotFoundError:
    tomllib = None

needs_tomllib = unittest.skipIf(tomllib is None, "tomllib есть только в Python 3.11+")
from mkga.mcp import client_config

ROOT = Path(__file__).resolve().parent.parent


class CommandTests(unittest.TestCase):
    def test_frozen_uses_console_exe_next_to_running_one(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", r"C:\Program Files\MKGA\MKGA.exe"):
            self.assertEqual(client_config.server_command(),
                             [r"C:\Program Files\MKGA\mkga-cli.exe", "mcp"])
            self.assertIsNone(client_config.server_cwd())

    def test_frozen_forward_slashes(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", "D:/tools/MKGA/MKGA.exe"):
            self.assertEqual(client_config.server_command(), ["D:/tools/MKGA/mkga-cli.exe", "mcp"])
            self.assertEqual(client_config.server_cwd(), None)

    def test_from_sources(self):
        with mock.patch.object(sys, "executable", "/usr/bin/python3"):
            self.assertEqual(client_config.server_command(), ["/usr/bin/python3", "-m", "mkga", "mcp"])
            self.assertEqual(Path(client_config.server_cwd()).resolve(), ROOT)

    def test_client_entry_adds_read_only_and_pythonpath(self):
        with mock.patch.object(sys, "executable", "/usr/bin/python3"):
            entry = client_config.client_entry(read_only=True)
        self.assertEqual(entry["args"], ["-m", "mkga", "mcp", "--read-only"])
        self.assertEqual(Path(entry["env"]["PYTHONPATH"]).resolve(), ROOT)

    def test_frozen_entry_has_no_cwd(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", r"C:\MKGA\MKGA.exe"):
            entry = client_config.client_entry()
        self.assertEqual(entry, {"command": r"C:\MKGA\mkga-cli.exe", "args": ["mcp"]})


class SnippetTests(unittest.TestCase):
    def frozen(self):
        return (mock.patch.object(sys, "frozen", True, create=True),
                mock.patch.object(sys, "executable", r"C:\Program Files\MKGA\MKGA.exe"))

    def test_quoting_of_paths_with_spaces(self):
        frozen, executable = self.frozen()
        with frozen, executable:
            text = client_config.snippets()["claude-code"]
        self.assertTrue(text.startswith("claude mcp add mkga --scope user -- "), text)
        self.assertIn(r'"C:\Program Files\MKGA\mkga-cli.exe" mcp', text)

    def test_no_quotes_when_path_has_no_spaces(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", r"C:\MKGA\MKGA.exe"):
            text = client_config.snippets()["claude-code"]
        self.assertTrue(text.endswith(r"-- C:\MKGA\mkga-cli.exe mcp"), text)

    def test_read_only_in_every_snippet(self):
        frozen, executable = self.frozen()
        plain, ro = {}, {}
        with frozen, executable:
            plain = client_config.snippets(False)
            ro = client_config.snippets(True)
        for name in client_config.CLIENTS[:-1]:
            self.assertNotIn("--read-only", plain[name], name)
            self.assertIn("--read-only", ro[name], name)

    def test_json_snippets_are_valid(self):
        frozen, executable = self.frozen()
        with frozen, executable:
            texts = client_config.snippets(read_only=True)
        desktop = json.loads(texts["claude-desktop"])
        self.assertEqual(desktop["mcpServers"]["mkga"]["command"], r"C:\Program Files\MKGA\mkga-cli.exe")
        self.assertEqual(desktop["mcpServers"]["mkga"]["args"], ["mcp", "--read-only"])
        cursor = json.loads(texts["cursor"])
        self.assertEqual(cursor, desktop)  # у Cursor та же форма, что у Claude Desktop
        vscode = json.loads(texts["vscode"])
        self.assertEqual(vscode["servers"]["mkga"]["type"], "stdio")
        self.assertEqual(vscode["servers"]["mkga"]["args"], ["mcp", "--read-only"])

    def test_vscode_and_desktop_differ_in_root_key(self):
        frozen, executable = self.frozen()
        with frozen, executable:
            texts = client_config.snippets()
        self.assertIn("mcpServers", json.loads(texts["claude-desktop"]))
        self.assertNotIn("mcpServers", json.loads(texts["vscode"]))

    @needs_tomllib
    def test_codex_snippet_is_valid_toml(self):
        frozen, executable = self.frozen()
        with frozen, executable:
            text = client_config.snippets(read_only=True)["codex"]
        data = tomllib.loads(text)
        server = data["mcp_servers"]["mkga"]
        self.assertEqual(server["command"], r"C:\Program Files\MKGA\mkga-cli.exe")
        self.assertEqual(server["args"], ["mcp", "--read-only"])
        self.assertEqual(server["tool_timeout_sec"], 300)  # окно подтверждения ждёт до 180 с
        self.assertNotIn("cwd", server)

    @needs_tomllib
    def test_codex_from_sources_has_pythonpath(self):
        with mock.patch.object(sys, "executable", "/usr/bin/python3"):
            text = client_config.snippets()["codex"]
        server = tomllib.loads(text)["mcp_servers"]["mkga"]
        self.assertEqual(Path(server["env"]["PYTHONPATH"]).resolve(), ROOT)
        self.assertEqual(server["args"], ["-m", "mkga", "mcp"])  # из исходников запускается python
        self.assertEqual(server["command"], "/usr/bin/python3")

    def test_claude_code_from_sources_passes_pythonpath(self):
        with mock.patch.object(sys, "executable", "/usr/bin/python3"):
            text = client_config.snippets()["claude-code"]
        self.assertIn(f"-e PYTHONPATH={ROOT}", text.replace('"', ""))
        self.assertTrue(text.startswith("claude mcp add mkga --scope user -e ") and text.endswith("-- /usr/bin/python3 -m mkga mcp"), text)

    def test_config_path(self):
        path = client_config.claude_desktop_config_path()
        self.assertEqual(path.name, "claude_desktop_config.json")
        if os.name == "nt":  # ветку другой ОС на этой машине не построить (WindowsPath только на Windows)
            with tempfile.TemporaryDirectory() as tmp:
                local = Path(tmp) / "Local"
                env = {"APPDATA": str(ROOT / "Roaming"), "LOCALAPPDATA": str(local)}
                with mock.patch.dict("os.environ", env):
                    self.assertEqual(client_config.claude_desktop_config_path(),
                                     ROOT / "Roaming" / "Claude" / "claude_desktop_config.json")
                    # версия из Microsoft Store: данные в %LOCALAPPDATA%\Claude-Data\claude_<пакет>
                    package = local / "Claude-Data" / "claude_abc123"
                    package.mkdir(parents=True)
                    self.assertEqual(client_config.claude_desktop_config_path(),
                                     package / "claude_desktop_config.json")
                    (package / "claude_desktop_config.json").write_text("{}", encoding="utf-8")
                    self.assertEqual(client_config.claude_desktop_config_path(),
                                     package / "claude_desktop_config.json")
        else:
            with mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": str(ROOT / "cfg")}):
                self.assertEqual(client_config.claude_desktop_config_path(),
                                 ROOT / "cfg" / "Claude" / "claude_desktop_config.json")


class InstallTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.config = self.tmp / "Claude" / "claude_desktop_config.json"
        self.store = BackupStore(self.tmp / "store", trash=self._fake_trash)
        self.trashed: list[Path] = []
        patcher = mock.patch.object(client_config, "claude_desktop_config_path", lambda: self.config)
        patcher.start()
        self.addCleanup(patcher.stop)
        self._frozen()

    def _frozen(self) -> None:
        """Собранная версия: команда `mkga-cli.exe mcp` без cwd (так у обычного пользователя)."""
        for patcher in (mock.patch.object(sys, "frozen", True, create=True),
                        mock.patch.object(sys, "executable", r"C:\Program Files\MKGA\MKGA.exe")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def _fake_trash(self, p: Path) -> None:
        self.trashed.append(p)
        (self.tmp / "recycle").mkdir(exist_ok=True)
        shutil.move(str(p), str(self.tmp / "recycle" / p.name))

    def _existing(self, data, encoding="utf-8") -> None:
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(json.dumps(data, indent=4), encoding=encoding)

    def test_missing_file_creates_config(self):
        session = client_config.install_claude_desktop(store=self.store)
        data = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertIn("mkga", data["mcpServers"])
        self.assertEqual(data["mcpServers"]["mkga"]["args"], ["mcp"])
        self.assertEqual([c.kind for c in session.changes], ["create"])
        self.assertEqual(self.store.sessions()[0].id, session.info.id)

    def test_merges_into_existing_config_and_keeps_other_servers(self):
        self._existing({
            "globalShortcut": "Ctrl+Space",
            "mcpServers": {"other": {"command": "other.exe", "args": ["run"]}},
        })
        client_config.install_claude_desktop(read_only=True, store=self.store)
        data = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(data["globalShortcut"], "Ctrl+Space")
        self.assertEqual(data["mcpServers"]["other"], {"command": "other.exe", "args": ["run"]})
        self.assertEqual(data["mcpServers"]["mkga"]["args"], ["mcp", "--read-only"])

    def test_second_install_changes_nothing(self):
        client_config.install_claude_desktop(store=self.store)
        before = self.config.read_bytes()
        session = client_config.install_claude_desktop(store=self.store)
        self.assertEqual(session.changes, [])
        self.assertEqual(self.config.read_bytes(), before)

    def test_broken_json_is_refused_and_file_untouched(self):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        broken = b'{"mcpServers": {"other": '
        self.config.write_bytes(broken)
        with self.assertRaises(client_config.ClientConfigError) as ctx:
            client_config.install_claude_desktop(store=self.store)
        self.assertIn("повреждён", str(ctx.exception))
        self.assertEqual(self.config.read_bytes(), broken)
        self.assertEqual(self.store.sessions(), [])  # сессия не начиналась: писать было нечего

    def test_wrong_shape_is_refused(self):
        self._existing({"mcpServers": ["не объект"]})
        with self.assertRaises(client_config.ClientConfigError):
            client_config.install_claude_desktop(store=self.store)
        self.assertTrue(self.config.is_file())

    def test_dry_run_writes_nothing(self):
        self._existing({"mcpServers": {}})
        before = self.config.read_bytes()
        session = client_config.install_claude_desktop(store=self.store, dry_run=True)
        self.assertEqual(len(session.changes), 1)
        self.assertEqual(session.changes[0].kind, "modify")
        self.assertEqual(self.config.read_bytes(), before)

    def test_dry_run_on_missing_file_does_not_create_it(self):
        session = client_config.install_claude_desktop(store=self.store, dry_run=True)
        self.assertEqual([c.kind for c in session.changes], ["create"])
        self.assertFalse(self.config.exists())

    def test_undo_restores_previous_bytes(self):
        self._existing({"mcpServers": {"other": {"command": "other.exe"}}})
        before = self.config.read_bytes()
        session = client_config.install_claude_desktop(store=self.store)
        self.assertNotEqual(self.config.read_bytes(), before)
        self.assertTrue(self.store.undo(session.info.id).ok)
        self.assertEqual(self.config.read_bytes(), before)

    def test_undo_removes_created_config_via_recycle_bin(self):
        session = client_config.install_claude_desktop(store=self.store)
        self.assertTrue(self.config.is_file())
        self.assertTrue(self.store.undo(session.info.id).ok)
        self.assertFalse(self.config.exists())            # созданный файл уходит в корзину, а не удаляется
        self.assertEqual(self.trashed, [self.config.resolve()])


class RunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.config = self.tmp / "claude_desktop_config.json"
        patcher = mock.patch.object(client_config, "claude_desktop_config_path", lambda: self.config)
        patcher.start()
        self.addCleanup(patcher.stop)
        store = BackupStore(self.tmp / "store", trash=lambda p: p.unlink())
        store_patcher = mock.patch.object(client_config, "BackupStore", lambda: store)
        store_patcher.start()
        self.addCleanup(store_patcher.stop)
        frozen = mock.patch.object(sys, "frozen", True, create=True)
        frozen.start()
        self.addCleanup(frozen.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, argv):
        parser = argparse.ArgumentParser()
        client_config.register(parser.add_subparsers(dest="cmd", required=True))
        args = parser.parse_args(argv)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = client_config.run(args)
        return code, out.getvalue(), err.getvalue()

    def test_prints_all_snippets_in_russian_with_final_note(self):
        code, out, _ = self._run(["mcp-config"])
        self.assertEqual(code, 0)
        for heading in ("Claude Code: выполните в терминале", "Claude Desktop: добавьте в файл",
                        "VS Code: добавьте в файл", "Codex: добавьте в файл", "Cursor: добавьте в файл"):
            self.assertIn(heading, out)
        self.assertIn("перезапустить", out)
        self.assertIn(str(self.config), out)

    def test_single_client(self):
        code, out, _ = self._run(["mcp-config", "--client", "codex"])
        self.assertEqual(code, 0)
        self.assertIn("[mcp_servers.mkga]", out)
        self.assertNotIn("claude mcp add", out)

    def test_install_into_claude_desktop(self):
        code, out, _ = self._run(["mcp-config", "--client", "claude-desktop", "--install", "--read-only"])
        self.assertEqual(code, 0)
        self.assertIn("Откат: python -m mkga undo", out)
        data = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(data["mcpServers"]["mkga"]["args"], ["mcp", "--read-only"])

    def test_install_dry_run_writes_nothing(self):
        code, out, _ = self._run(["mcp-config", "--client", "claude-desktop", "--install", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("Предпросмотр", out)
        self.assertFalse(self.config.exists())

    def test_install_refused_for_other_client(self):
        code, _, err = self._run(["mcp-config", "--client", "vscode", "--install"])
        self.assertEqual(code, 1)
        self.assertIn("--install", err)

    def test_install_reports_broken_config(self):
        self.config.write_text("{ой", encoding="utf-8")
        code, _, err = self._run(["mcp-config", "--client", "claude-desktop", "--install"])
        self.assertEqual(code, 1)
        self.assertIn("Ошибка", err)
        self.assertEqual(self.config.read_text(encoding="utf-8"), "{ой")


if __name__ == "__main__":
    unittest.main()
