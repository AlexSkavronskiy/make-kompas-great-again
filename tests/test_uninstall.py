"""Удаление MKGA (`mkga/uninstall.py`): меню КОМПАС, ИИ-клиенты, скрипт удаления папок. Всё во временных папках."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from mkga import kompas_menu as km
from mkga import uninstall as un
from mkga.core.safe_io import BackupStore
from mkga.mcp import client_install
from tests.test_kompas_menu import SAMPLE, make_appdata, old_style_rows


class UninstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.appdata = make_appdata(km.apply_entries(SAMPLE, old_style_rows(str(self.tmp / "MKGA"))))
        self.addCleanup(shutil.rmtree, self.appdata, True)
        env = {"USERPROFILE": str(self.home), "HOME": str(self.home), "APPDATA": str(self.appdata),
               "LOCALAPPDATA": str(self.tmp / "Local"), "MKGA_HOME": str(self.tmp / "data")}
        patcher = mock.patch.dict("os.environ", env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CODEX_HOME", None)
        self.store = BackupStore(self.tmp / "store", trash=lambda p: p.unlink())
        self.config = self.appdata / "ASCON" / "KOMPAS-3D" / "24" / "KOMPAS.kit.config"

    def _connect_claude_code(self) -> Path:
        path = self.home / ".claude.json"
        path.write_text(json.dumps({"numStartups": 3}), encoding="utf-8")
        client_install.connect("claude-code", store=self.store)
        self.assertTrue(client_install.state("claude-code").connected)
        return path

    def test_plan_lists_menu_items_and_connected_clients(self):
        self._connect_claude_code()
        plan = un.make_plan()
        self.assertEqual(plan.menu, {"24": 4})
        self.assertEqual(plan.clients, ["claude-code"])
        self.assertIsNone(plan.app_dir)                       # из исходников: папку программы не трогаем
        text = un.describe(plan, with_data=True)
        self.assertIn("меню КОМПАС (пунктов: 4)", text)
        self.assertIn("Claude Code", text)
        self.assertIn("Диспетчере учётных данных", text)
        self.assertIn("не удаляются", text)

    def test_remove_integrations_cleans_menu_and_clients_and_can_be_undone(self):
        path = self._connect_claude_code()
        result = un.remove_integrations(store=self.store, running=lambda: False)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(km.read_config(self.config), SAMPLE)          # меню как до MKGA, чужие пункты на месте
        self.assertFalse(client_install.state("claude-code").connected)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["numStartups"], 3)
        self.assertTrue(any("убрано пунктов MKGA: 4" in line for line in result.done), result.done)
        menu_session = next(s for s in self.store.sessions() if "Меню КОМПАС" in s.title)
        self.store.undo(menu_session.id)
        self.assertEqual(len(km.our_rows(km.read_config(self.config))), 4)

    def test_running_kompas_is_an_error_and_menu_stays(self):
        result = un.remove_integrations(store=self.store, running=lambda: True)
        self.assertFalse(result.ok)
        self.assertIn("КОМПАС запущен", result.errors[0])
        self.assertEqual(len(km.our_rows(km.read_config(self.config))), 4)

    def test_nothing_to_remove_is_fine(self):
        km.apply([], appdata=self.appdata, store=self.store, running=lambda: False)
        result = un.remove_integrations(store=self.store, running=lambda: True)   # КОМПАС не нужен: меню уже чистое
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.done, [])

    def test_data_dirs_are_found(self):
        (self.tmp / "data").mkdir()
        self.assertEqual(un.data_dirs(), [self.tmp / "data"])          # MKGA_HOME: одна папка на всё

    def test_schedule_removal_runs_hidden_powershell_with_recycle_bin(self):
        calls = []
        app = self.tmp / "Program" / "MKGA"
        data = [self.tmp / "Roaming" / "MKGA", self.tmp / "Local" / "MKGA"]
        log = un.schedule_removal(app, data, launcher=lambda cmd, **kw: calls.append((cmd, kw)))
        cmd, kw = calls[0]
        self.assertEqual(cmd[0], "powershell.exe")
        self.assertIn("Hidden", cmd)
        script = Path(cmd[cmd.index("-File") + 1])
        self.assertIn("SendToRecycleBin", script.read_text(encoding="utf-8-sig"))
        self.assertEqual(cmd[cmd.index("-AppDir") + 1], str(app))
        self.assertEqual(cmd[cmd.index("-Folders") + 1].split("|"), [str(d) for d in data])
        self.assertEqual(Path(cmd[cmd.index("-Log") + 1]), log)
        self.assertNotIn(str(self.tmp / "data"), str(log))              # журнал не в удаляемых папках

    def test_schedule_removal_needs_something_to_remove(self):
        with self.assertRaises(un.UninstallError):
            un.schedule_removal(None, [], launcher=lambda *a, **k: None)


@unittest.skipUnless(os.name == "nt" and os.environ.get("CI"), "настоящий скрипт: только Windows в CI (кладёт в корзину)")
class RemoveScriptOnWindows(unittest.TestCase):
    def test_script_moves_folders_away(self):
        tmp = Path(tempfile.mkdtemp())
        app = tmp / "MKGA"
        data = tmp / "данные MKGA"
        for d in (app, data):
            d.mkdir()
            (d / "file.txt").write_text("x", encoding="utf-8")
        log = un.schedule_removal(app, [data], launcher=lambda cmd, **kw: subprocess.run(cmd, timeout=120))
        deadline = time.time() + 30
        while (app.exists() or data.exists()) and time.time() < deadline:
            time.sleep(0.5)
        self.assertFalse(app.exists(), log.read_text(encoding="utf-8-sig") if log.exists() else "")
        self.assertFalse(data.exists())


if __name__ == "__main__":
    unittest.main()
