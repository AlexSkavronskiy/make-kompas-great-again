"""Инструменты MCP контроля версий (A07, шаги 3-4): настоящий git и фейковый КОМПАС в временных папках.

Проверяется поведение `mkga/mcp/vcs_tools.py`: состояние и различия сводок, история, фиксация и
возврат файла только после окна подтверждения, автоснимок перед возвратом и перед заменой файла в
`recipe_create`. Конфиг git разработчика, настоящая корзина и `MKGA_HOME` не трогаются. Без git
тесты пропускаются.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mkga.core.fake import FakeDocument, make_fake_kompas
from mkga.core.kompas import KompasNotAvailable
from mkga.core.model3d import Part
from mkga.core.safe_io import BackupStore
from mkga.mcp import vcs_tools
from mkga.mcp.create_tools import TOOLS as CREATE_TOOLS
from mkga.mcp.tools import DATA_MARKER, ToolEnv, all_tools, call_tool
from mkga.mcp.vcs_tools import TOOLS
from mkga.vcs.repo import Repo

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "docs" / "recipes" / "01-bushing.mkga.json"
GIT = shutil.which("git")
requires_git = unittest.skipIf(GIT is None, "git не установлен: тесты контроля версий пропущены")


def data_of(result) -> dict:
    """Данные результата после строки DATA_MARKER (JSON)."""
    for item in result.content:
        if item.get("type") == "text" and DATA_MARKER in item["text"]:
            return json.loads(item["text"].split(DATA_MARKER, 1)[1])
    raise AssertionError("в результате нет данных")


def old_summary(name: str) -> dict:
    """Заведомо другая сводка той же схемы: сравнение с HEAD должно показать различия."""
    return {
        "schema": 1, "file": name, "kompas_version": [24, 0, 3, 0],
        "mass_g": 1.0, "volume_mm3": 100.0, "bbox_mm": [-1, -1, 0, 1, 1, 2],
        "props": {"title": "Втулка", "marking": "", "material": "Сталь 10 ГОСТ 1050-2013",
                  "density_g_cm3": 7.856, "spec_section": None},
        "variables": [], "tree": [],
    }


@requires_git
class VcsToolsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.gitconfig = self.tmp / "gitconfig"
        self.gitconfig.write_text("", encoding="utf-8")
        env = mock.patch.dict(os.environ, {
            "MKGA_HOME": str(self.home),
            "GIT_CONFIG_GLOBAL": str(self.gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
        })
        env.start()
        self.addCleanup(env.stop)

        self.recycle = self.tmp / "recycle"
        self.recycle.mkdir()
        self.trashed: list[Path] = []
        self.store = BackupStore(self.tmp / "store", trash=self.trash)
        self.fixtures = BackupStore(self.tmp / "fixtures", trash=self.trash)
        self.kompas = make_fake_kompas()
        self.confirm_calls: list[dict] = []
        self.allow = True
        self.env = self.make_env()

        self.project = self.tmp / "проект"
        self.repo = Repo(self.project).init(store=self.store)

    def trash(self, path: Path) -> None:
        self.trashed.append(path)
        shutil.move(str(path), str(self.recycle / path.name))

    def make_env(self, **overrides) -> ToolEnv:
        def confirm(proposal: dict) -> bool:
            self.confirm_calls.append(proposal)
            return self.allow

        options = dict(kompas=lambda: self.kompas, confirm=confirm, store=self.store,
                       work_dir=self.tmp / "work", output_dir=self.tmp / "out",
                       log=lambda _text: None)
        options.update(overrides)
        return ToolEnv(**options)

    def call(self, name: str, arguments: dict, env: ToolEnv | None = None):
        return call_tool(env or self.env, TOOLS, name, arguments)

    def build_part(self, path: Path) -> Path:
        """Цилиндр R10 x 20 на фейке: сводка и картинка читаются без КОМПАСа."""
        with Part.new(self.kompas) as part:
            with part.sketch("XOY") as sketch:
                sketch.circle(0, 0, 10)
            part.extrude(sketch, 20)
            with self.fixtures.begin("test", "деталь") as session:
                part.save_as(session, path)
        return path

    def write_summary(self, rel: str, summary: dict) -> Path:
        path = self.repo.summary_path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path

    def initial_version(self, name: str = "Втулка.m3d", summary: dict | None = None) -> tuple[Path, str]:
        """Деталь, её первая фиксация (при желании со сводкой) и id коммита."""
        part = self.build_part(self.project / name)
        if summary is not None:
            self.write_summary(name, summary)
        return part, self.repo.commit("первая версия")

    # --- реестр и схемы --------------------------------------------------------------------
    def test_tools_registry_order_and_write_flags(self):
        self.assertEqual([tool.name for tool in TOOLS],
                         ["vcs_status", "vcs_log", "vcs_commit", "vcs_restore"])
        self.assertEqual([tool.writes for tool in TOOLS], [False, False, True, True])
        for tool in TOOLS:
            self.assertIs(tool.input_schema["additionalProperties"], False)
            self.assertEqual(tool.to_mcp()["name"], tool.name)
        self.assertEqual(TOOLS[0].input_schema["required"], ["folder"])
        self.assertEqual(TOOLS[1].input_schema["required"], ["folder"])
        self.assertEqual(TOOLS[2].input_schema["required"], ["folder", "message"])
        self.assertEqual(TOOLS[3].input_schema["required"], ["folder", "path"])

    def test_read_only_mode_hides_write_tools(self):
        names = [tool.name for tool in all_tools(read_only=True)]
        self.assertIn("vcs_status", names)
        self.assertIn("vcs_log", names)
        self.assertNotIn("vcs_commit", names)
        self.assertNotIn("vcs_restore", names)

    # --- состояние и история ------------------------------------------------------------------
    def test_status_lists_changes_and_shows_summary_diff(self):
        part, _first = self.initial_version("Втулка.m3d", old_summary("Втулка.m3d"))
        part.write_bytes(b"v2")                       # изменённая деталь: сводка из HEAD отличается

        result = self.call("vcs_status", {"folder": str(self.project)})

        self.assertFalse(result.is_error, result.text())
        data = data_of(result)
        self.assertEqual(data["new"], [])
        self.assertEqual(data["modified"], ["Втулка.m3d"])
        self.assertEqual(data["deleted"], [])
        self.assertTrue(data["kompas"])
        self.assertEqual([item["path"] for item in data["summaries"]], ["Втулка.m3d"])
        self.assertIn("объём", data["summaries"][0]["changes"])
        text = result.text()
        self.assertIn("Изменённые (1):", text)
        self.assertIn("Сводка «Втулка.m3d»", text)
        self.assertIn("Различия:", text)

    def test_status_without_kompas_just_lists_files(self):
        part, _first = self.initial_version("Втулка.m3d", old_summary("Втулка.m3d"))
        part.write_bytes(b"v2")
        def no_kompas():
            raise KompasNotAvailable("КОМПАС не запущен")

        result = self.call("vcs_status", {"folder": str(self.project)}, env=self.make_env(kompas=no_kompas))
        self.assertFalse(result.is_error, result.text())
        data = data_of(result)
        self.assertFalse(data["kompas"])
        self.assertEqual(data["summaries"], [])
        self.assertIn("КОМПАС не запущен", result.text())

    def test_status_requires_an_existing_absolute_repository_folder(self):
        plain = self.tmp / "обычная папка"
        plain.mkdir()
        result = self.call("vcs_status", {"folder": str(plain)})
        self.assertTrue(result.is_error)
        self.assertIn("vcs init", result.text())
        self.assertFalse((plain / ".git").exists())          # репозиторий сам не создаётся

        for folder in ("relative/папка", "..", "\\\\server\\share", str(self.tmp / "нет такой папки")):
            with self.subTest(folder=folder):
                result = self.call("vcs_status", {"folder": folder})
                self.assertTrue(result.is_error, folder)

    def test_status_without_git_explains_how_to_get_it_without_downloading(self):
        with mock.patch.object(vcs_tools, "find_git", return_value=None):
            result = self.call("vcs_status", {"folder": str(self.project)})
        self.assertTrue(result.is_error)
        self.assertIn("vcs git-status", result.text())
        self.assertIn("ничего не скачивает", result.text())

    def test_log_returns_newest_first_and_honours_path_and_limit(self):
        part, first = self.initial_version()
        part.write_bytes(b"v2")
        second = self.repo.commit("вторая версия")
        (self.project / "Другая.m3d").write_bytes(b"v1")
        third = self.repo.commit("третья версия")

        result = self.call("vcs_log", {"folder": str(self.project), "limit": 2})
        self.assertFalse(result.is_error, result.text())
        entries = data_of(result)["entries"]
        self.assertEqual([entry["id"] for entry in entries], [third, second])
        self.assertEqual(entries[0]["message"], "третья версия")
        self.assertIn(third[:7], result.text())

        only_part = self.call("vcs_log", {"folder": str(self.project), "path": "Втулка.m3d"})
        self.assertEqual([entry["id"] for entry in data_of(only_part)["entries"]], [second, first])

        empty = self.call("vcs_log", {"folder": str(self.tmp / "пусто")})
        self.assertTrue(empty.is_error)                      # папки нет

    # --- фиксация ------------------------------------------------------------------------------
    def test_commit_refused_creates_no_new_commit(self):
        part, _first = self.initial_version()
        part.write_bytes(b"v2")
        before = [entry.id for entry in self.repo.log()]
        self.allow = False

        result = self.call("vcs_commit", {"folder": str(self.project), "message": "вторая версия"})

        self.assertFalse(result.is_error, result.text())
        self.assertIn("Пользователь отклонил", result.text())
        self.assertEqual([entry.id for entry in self.repo.log()], before)
        self.assertEqual(part.read_bytes(), b"v2")
        proposal = self.confirm_calls[-1]
        self.assertEqual(proposal["tool"], "vcs_commit")
        self.assertEqual(proposal["note"], "вторая версия")
        self.assertEqual([change["kind"] for change in proposal["changes"]], ["create"])
        self.assertEqual(proposal["changes"][0]["path"], str(self.project / "Втулка.m3d"))

    def test_commit_allowed_creates_commit_with_summary(self):
        part, _first = self.initial_version()
        part.write_bytes(b"v2")

        result = self.call("vcs_commit", {"folder": str(self.project), "message": "вторая версия"})

        self.assertFalse(result.is_error, result.text())
        data = data_of(result)
        self.assertEqual(len(data["commit"]), 40)
        entries = self.repo.log(limit=1)
        self.assertEqual(entries[0].id, data["commit"])
        self.assertEqual(entries[0].message, "вторая версия")
        summary_path = self.project / ".mkga" / "summaries" / "Втулка.m3d.json"
        self.assertTrue(summary_path.is_file())
        self.assertIsInstance(json.loads(summary_path.read_text(encoding="utf-8"))["mass_g"], float)
        self.assertIn(".mkga/summaries/Втулка.m3d.json", self.repo.show(data["commit"])["files"])
        self.assertEqual(self.confirm_calls[-1]["title"], "ИИ просит зафиксировать версию: 1 файлов")

    def test_commit_without_changes_does_not_open_the_window(self):
        self.initial_version()
        result = self.call("vcs_commit", {"folder": str(self.project), "message": "пусто"})
        self.assertFalse(result.is_error, result.text())
        self.assertIn("Нечего фиксировать", result.text())
        self.assertEqual(self.confirm_calls, [])

    # --- возврат файла -------------------------------------------------------------------------
    def test_restore_refused_leaves_the_file_unchanged(self):
        part, first = self.initial_version()
        part.write_bytes(b"v2")
        self.repo.commit("вторая версия")
        part.write_bytes(b"v3")
        self.allow = False

        result = self.call("vcs_restore",
                           {"folder": str(self.project), "path": "Втулка.m3d", "commit": first})

        self.assertFalse(result.is_error, result.text())
        self.assertIn("Пользователь отклонил", result.text())
        self.assertEqual(part.read_bytes(), b"v3")
        proposal = self.confirm_calls[-1]
        self.assertEqual(proposal["changes"], [{"kind": "replace", "path": str(part)}])
        self.assertIn("вернуть версию", proposal["note"])
        self.assertTrue(proposal["image_png_base64"])       # картинка возвращаемой версии на фейке
        self.assertEqual(base64.b64decode(proposal["image_png_base64"])[:8], b"\x89PNG\r\n\x1a\n")

    def test_restore_allowed_restores_bytes_and_undo_returns_the_newer_version(self):
        part, first = self.initial_version()
        part.write_bytes(b"v2")
        self.repo.commit("вторая версия")
        part.write_bytes(b"v3")

        result = self.call("vcs_restore",
                           {"folder": str(self.project), "path": "Втулка.m3d", "commit": first})

        self.assertFalse(result.is_error, result.text())
        self.assertEqual(part.read_bytes(), FakeDocument.CONTENT)   # байты первой версии
        data = data_of(result)
        self.assertEqual(data["commit"], first)
        sessions = [info for info in self.store.sessions() if info.id == data["session"]]
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].status, "committed")
        # Автоснимок сделан ДО возврата: в нём была текущая (незафиксированная) версия v3.
        snapshot = self.repo.log(limit=1)[0]
        self.assertEqual(snapshot.message, "до: вернуть Втулка.m3d")
        self.assertEqual(self.repo.file_bytes(snapshot.id, "Втулка.m3d"), b"v3")

        report = self.store.undo(data["session"])
        self.assertTrue(report.ok, report)
        self.assertEqual(part.read_bytes(), b"v3")                  # откат возвращает прежние байты

    def test_restore_refuses_a_file_open_in_kompas(self):
        # Регресс 01.12.2026 (живой v25): КОМПАС не запирает файл, и возврат молча писал под открытым документом.
        part, first = self.initial_version()
        part.write_bytes(b"v2")
        self.repo.commit("вторая версия")
        doc = self.kompas.app7.Documents.Open(str(part), False, False)
        try:
            result = self.call("vcs_restore",
                               {"folder": str(self.project), "path": "Втулка.m3d", "commit": first})
        finally:
            doc.Close(0)
        self.assertTrue(result.is_error)
        self.assertIn("открыт в КОМПАСе", result.text())
        self.assertEqual(part.read_bytes(), b"v2")
        self.assertEqual(self.confirm_calls, [])               # человека даже не спрашиваем

    def test_restore_rejects_path_traversal_and_files_outside(self):
        self.initial_version()
        outside = self.tmp / "вне.m3d"
        outside.write_bytes("чужое".encode("utf-8"))
        for path in ("../вне.m3d", "подпапка/../../вне.m3d", str(outside), "-опасный.m3d"):
            with self.subTest(path=path):
                result = self.call("vcs_restore",
                                   {"folder": str(self.project), "path": path, "commit": "HEAD"})
                self.assertTrue(result.is_error, path)
        self.assertEqual(self.confirm_calls, [])
        self.assertEqual(outside.read_bytes(), "чужое".encode("utf-8"))

    # --- шаг 4: автоснимок перед заменой файла -------------------------------------------------
    def test_recipe_create_with_replace_snapshots_the_project_first(self):
        target = self.project / "Втулка.m3d"
        target.write_bytes("старое содержимое".encode("utf-8"))

        result = call_tool(self.env, CREATE_TOOLS, "recipe_create", {
            "recipe": SAMPLE.read_text(encoding="utf-8"),
            "folder": str(self.project),
            "file_name": "Втулка",
            "replace": True,
        })

        self.assertFalse(result.is_error, result.text())
        latest = self.repo.log(limit=1)[0]
        self.assertEqual(latest.message, "до: ИИ: заменить Втулка.m3d")
        self.assertIn("Втулка.m3d", latest.files)
        self.assertNotEqual(target.read_bytes(), "старое содержимое".encode("utf-8"))
        self.assertFalse(any("Автоснимок проекта не сделан" in item.get("text", "")
                             for item in result.content))


if __name__ == "__main__":
    unittest.main()
