"""Логика окна «Версии» (A07, `mkga/vcs/view.py`) без дисплея: настоящий git, фейковый КОМПАС.

Фейк пишет одинаковые байты деталей (`FakeDocument.CONTENT`), а построение помнит по пути; поэтому, чтобы git
видел новую версию детали, к файлу дописывается метка версии. Сводки на фейке читаются по пути (как у файла на
диске), картинки по байтам (как у версий из git).
"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mkga.core.fake import make_fake_kompas
from mkga.core.model3d import Part
from mkga.core.safe_io import BackupStore
from mkga.vcs import view
from mkga.vcs.git import find_git
from mkga.vcs.repo import Repo

ROOT = Path(__file__).resolve().parent.parent
GIT = find_git()
requires_git = unittest.skipIf(GIT is None, "git не установлен: тесты окна версий пропущены")
PNG = b"\x89PNG\r\n\x1a\n"


class ProjectCase(unittest.TestCase):
    """Проект с двумя фиксациями: Втулка (рецепт и деталь), Шайба; затем правки на диске."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text("", encoding="utf-8")
        env = mock.patch.dict(os.environ, {"MKGA_HOME": str(self.tmp / "home"), "GIT_CONFIG_GLOBAL": str(gitconfig),
                                           "GIT_CONFIG_NOSYSTEM": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.trashed = []
        self.store = BackupStore(self.tmp / "store", trash=self._trash)
        self.kompas = make_fake_kompas()
        self.project = self.tmp / "Проект деталей"
        self.repo = Repo(self.project, git=GIT).init(store=self.store)
        self.work = self.tmp / "work"

    def _trash(self, path: Path) -> None:
        self.trashed.append(path)
        shutil.move(str(path), str(self.tmp / f"trash-{len(self.trashed)}"))

    def part(self, name: str, radius: float, depth: float) -> Path:
        path = self.project / name
        with Part.new(self.kompas) as part:
            with part.sketch("XOY") as sk:
                sk.circle(0, 0, radius)
            part.extrude(sk, depth)
            with self.store.begin("test", "деталь") as session:
                part.save_as(session, path)
        with open(path, "ab") as f:                  # метка версии: фейк пишет одинаковые байты
            f.write(f"#{radius}x{depth}".encode())
        return path

    def recipe(self, name: str, depth: float) -> None:
        text = (ROOT / "docs" / "recipes" / "01-bushing.mkga.json").read_text(encoding="utf-8")
        text = text.replace('"L": 20', f'"L": {depth:g}')   # образец A02: меняется только длина
        (self.project / name).write_text(text, encoding="utf-8")

    def summarizer(self, path: Path) -> dict:
        return view.summarize_file(self.kompas, path, self.work)

    def build_history(self) -> None:
        self.part("Втулка.m3d", 10, 20)
        self.part("Шайба.m3d", 8, 2)
        self.recipe("Втулка.mkga.json", 20)
        self.first = self.repo.commit("Первая версия", summarizer=self.summarizer)
        self.part("Втулка.m3d", 10, 30)
        self.recipe("Втулка.mkga.json", 30)
        self.second = self.repo.commit("Длина 30", summarizer=self.summarizer)


@requires_git
class ItemsTests(ProjectCase):
    def test_working_items_have_worktree_and_head_sides(self):
        self.build_history()
        self.part("Втулка.m3d", 10, 40)
        self.part("Ось.m3d", 5, 60)
        (self.project / "Шайба.m3d").unlink()
        items = {i.path: i for i in view.working_items(self.repo.status())}
        self.assertEqual([i.kind for i in view.working_items(self.repo.status())], ["new", "modified", "deleted"])
        self.assertEqual((items["Ось.m3d"].before, items["Ось.m3d"].after), (None, view.WORKTREE))
        self.assertEqual((items["Втулка.m3d"].before, items["Втулка.m3d"].after), ("HEAD", view.WORKTREE))
        self.assertEqual((items["Шайба.m3d"].before, items["Шайба.m3d"].after), ("HEAD", None))
        self.assertIsNone(view.restore_ref(items["Ось.m3d"]))           # новый файл вернуть некуда
        self.assertEqual(view.restore_ref(items["Втулка.m3d"]), "HEAD")
        self.assertEqual(view.restore_ref(items["Шайба.m3d"]), "HEAD")

    def test_commit_items_skip_service_files_and_point_to_parent(self):
        self.build_history()
        first = view.commit_items(self.repo, self.first)
        self.assertEqual(sorted(i.path for i in first), ["Втулка.m3d", "Втулка.mkga.json", "Шайба.m3d"])
        self.assertTrue(all(i.kind == "new" and i.before is None and i.after == self.first for i in first))
        second = {i.path: i for i in view.commit_items(self.repo, self.second)}
        self.assertEqual(sorted(second), ["Втулка.m3d", "Втулка.mkga.json"])   # сводки .mkga/ не показываются
        item = second["Втулка.m3d"]
        self.assertEqual((item.kind, item.before, item.after), ("modified", f"{self.second}^", self.second))
        self.assertEqual(view.restore_ref(item), self.second)

    def test_labels_and_dates(self):
        self.assertEqual(view.side_label(None), "файла нет")
        self.assertEqual(view.side_label(view.WORKTREE), "сейчас на диске")
        self.assertEqual(view.side_label("HEAD"), "последняя фиксация")
        self.assertEqual(view.side_label("0123456789abcdef^"), "до 0123456")
        self.assertEqual(view.side_label("0123456789abcdef"), "версия 0123456")
        self.assertEqual(view.format_date("2026-12-01T10:05:00+03:00"), "01.12.2026 10:05")
        self.assertEqual(view.format_date("не дата"), "не дата")


@requires_git
class DiffTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.build_history()

    def test_summary_of_worktree_change_shows_volume_and_depth(self):
        self.part("Втулка.m3d", 10, 40)
        item = next(i for i in view.working_items(self.repo.status()) if i.path == "Втулка.m3d")
        text = view.summary_text(self.repo, item, self.kompas, self.work)
        self.assertIn("объём", text)
        self.assertIn("глубина 30 → 40", text)
        self.assertIn("Различия: 4", text)

    def test_summary_of_commit_uses_stored_summaries_without_kompas(self):
        item = next(i for i in view.commit_items(self.repo, self.second) if i.path == "Втулка.m3d")
        text = view.summary_text(self.repo, item, kompas=None, work_dir=self.work)
        self.assertIn("глубина 20 → 30", text)        # обе сводки записаны при фиксации, КОМПАС не нужен

    def test_summary_without_kompas_explains_instead_of_guessing(self):
        self.part("Втулка.m3d", 10, 40)
        item = next(i for i in view.working_items(self.repo.status()) if i.path == "Втулка.m3d")
        text = view.summary_text(self.repo, item, kompas=None, work_dir=self.work)
        self.assertIn("Сравнить сводки нельзя", text)
        self.assertIn("подключите КОМПАС", text)
        self.assertNotIn("Различия:", text)

    def test_summary_of_non_part_files(self):
        self.recipe("Втулка.mkga.json", 40)
        item = next(i for i in view.working_items(self.repo.status()) if i.is_recipe)
        self.assertIn("«Рецепт»", view.summary_text(self.repo, item))

    def test_recipe_of_part_is_the_sibling_recipe(self):
        self.part("Втулка.m3d", 10, 40)
        self.recipe("Втулка.mkga.json", 40)
        item = next(i for i in view.working_items(self.repo.status()) if i.path == "Втулка.m3d")
        text = view.recipe_text(self.repo, item)
        self.assertNotIn("не разобран", text)               # образец A02 разбирается, diff канонический
        self.assertIn('-    "L": 30,', text.splitlines())
        self.assertIn('+    "L": 40,', text.splitlines())
        self.assertIn("стало (сейчас на диске)", text)

    def test_part_without_recipe_says_so(self):
        self.part("Шайба.m3d", 8, 3)
        item = next(i for i in view.working_items(self.repo.status()) if i.path == "Шайба.m3d")
        self.assertIn("Рецепта нет", view.recipe_text(self.repo, item))

    def test_images_of_both_sides_and_missing_side(self):
        self.part("Втулка.m3d", 10, 40)
        self.part("Ось.m3d", 5, 60)
        items = {i.path: i for i in view.working_items(self.repo.status())}
        before, after = view.version_images(self.repo, items["Втулка.m3d"], self.kompas, self.work)
        self.assertTrue(before.startswith(PNG) and after.startswith(PNG))
        before, after = view.version_images(self.repo, items["Ось.m3d"], self.kompas, self.work)
        self.assertIsNone(before)
        self.assertTrue(after.startswith(PNG))
        self.assertEqual(list(self.work.iterdir()), [])                 # временные копии удалены
        opened = [Path(p) for p in self.kompas.api5.opened]
        self.assertTrue(all(self.work.resolve() in p.resolve().parents for p in opened))   # рабочие файлы не открывались

    def test_open_file_is_summarized_from_a_copy(self):
        path = self.project / "Втулка.m3d"
        with mock.patch("mkga.core.api5.is_open", return_value=True), \
                mock.patch.object(view, "summarize_bytes", return_value={"schema": 1}) as by_bytes:
            self.assertEqual(view.summarize_file(self.kompas, path, self.work), {"schema": 1})
        by_bytes.assert_called_once()


class GitLaunchTests(unittest.TestCase):
    """git без окна консоли и повтор чтения, прерванного снаружи (0xC000013A, ошибка из окна в собранном exe)."""

    def run_git(self, codes, read_only):
        from mkga.vcs import git as gitmod
        calls = []

        def fake_run(argv, **kw):
            calls.append(kw)
            return mock.Mock(returncode=codes[len(calls) - 1], stdout=b"ok", stderr=b"")

        exe = Path(tempfile.mkdtemp()) / "git.exe"
        exe.write_bytes(b"")
        with mock.patch.object(gitmod.subprocess, "run", side_effect=fake_run):
            try:
                return gitmod.run_git(".", "status", git=exe, read_only=read_only), calls
            except gitmod.VcsError as e:
                return e, calls

    def test_git_runs_without_console_window(self):
        result, calls = self.run_git([0], read_only=True)
        self.assertEqual(result, b"ok")
        if os.name == "nt":
            self.assertEqual(calls[0]["creationflags"], 0x08000000)

    def test_interrupted_read_is_retried_once(self):
        result, calls = self.run_git([0xC000013A, 0], read_only=True)
        self.assertEqual((result, len(calls)), (b"ok", 2))

    def test_interrupted_write_is_not_retried_and_explained(self):
        result, calls = self.run_git([0xC000013A], read_only=False)
        self.assertEqual(len(calls), 1)
        self.assertIn("0xC000013A", str(result))
        self.assertIn("файлы не тронуты", str(result))


if __name__ == "__main__":
    unittest.main()
