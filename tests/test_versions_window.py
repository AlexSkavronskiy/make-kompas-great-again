"""Окно «Версии» (A07, `mkga/ui/versions.py`): настоящий git, фейковый КОМПАС, диалоги подменены.

Нужны дисплей (tkinter) и git; без них тесты пропускаются (CI без дисплея).
"""

import gc
import os
import unittest
from pathlib import Path
from unittest import mock

from tests.test_ui import display_available
from tests.test_versions_view import GIT, ProjectCase

needs = unittest.skipUnless(display_available() and GIT is not None, "нужны дисплей для tkinter и git")


@needs
class VersionsWindowTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.build_history()
        self.win = None

    def tearDown(self):
        if self.win is not None:
            self.win.close()
            self.win = None
        gc.collect()

    def open(self, folder=None, git=GIT, **kw):
        from mkga.runner import ModContext
        from mkga.ui.versions import VersionsWindow
        ctx = ModContext(mod_dir=self.tmp, data_dir=self.tmp / "data", backups=self.store, mod_id="versions",
                         connect=lambda: self.kompas)
        self.win = VersionsWindow(ctx, folder or self.project, git=git, **kw)
        self.idle()
        return self.win

    def idle(self, timeout=20.0):
        self.win.wait_idle(timeout)
        for _ in range(5):                       # отложенные (after_idle) действия из очереди окна
            self.win.root.update()
            self.win.wait_idle(timeout)

    def select(self, path, commit=None):
        win = self.win
        iid = next(i for i, item in win.items.items() if item.path == path and item.commit == commit)
        win.tree.selection_set(iid)
        win.root.update()
        self.idle()

    def shown(self) -> str:
        return self.win.text.get("1.0", "end")

    def test_lists_changes_and_history(self):
        self.part("Втулка.m3d", 10, 40)
        self.part("Ось.m3d", 5, 60)
        win = self.open()
        self.assertEqual(win.state, "ready")
        self.assertEqual(sorted(i.title for i in win.items.values()), ["+ Ось.m3d", "~ Втулка.m3d"])
        self.assertEqual([e.message for e in win.history], ["Длина 30", "Первая версия"])
        self.assertIn("Изменения (2)", win.tree.item("changes", "text"))
        self.assertIn("История (2)", win.tree.item("history", "text"))
        self.assertTrue(str(win.commit_btn.state()).find("disabled") < 0)

    def test_tabs_show_summary_recipe_and_images(self):
        self.part("Втулка.m3d", 10, 40)
        self.recipe("Втулка.mkga.json", 40)
        win = self.open()
        self.select("Втулка.m3d")
        self.assertIn("глубина 30 → 40", self.shown())
        win.show_tab("recipe")
        self.idle()
        self.assertIn('+    "L": 40,', self.shown().splitlines())
        win.show_tab("images")
        self.idle()
        self.assertTrue(win.images.winfo_ismapped() or win.images.grid_info())
        self.assertEqual(len(win._photos), 2)
        self.assertEqual(win._img_caption[0].cget("text"), "Было: последняя фиксация")

    def test_history_file_diff_uses_stored_summaries(self):
        win = self.open()
        commit_iid = next(i for i, c in win._commit_iids.items() if c == self.second)
        win.tree.item(commit_iid, open=True)
        win.tree.focus(commit_iid)
        win._on_open()
        self.idle()
        self.select("Втулка.m3d", commit=self.second)
        self.assertIn("глубина 20 → 30", self.shown())
        self.assertIn(f"до {self.second[:7]}", win.file_var.get())

    def test_commit_requires_message_and_creates_commit(self):
        self.part("Ось.m3d", 5, 60)
        win = self.open()
        win.commit()
        self.idle()
        self.assertEqual(len(self.repo.log()), 2)                 # без сообщения не фиксирует
        win.message_var.set("Добавлена ось")
        win.commit()
        self.idle()
        log = self.repo.log()
        self.assertEqual(log[0].message, "Добавлена ось")
        self.assertIn(".mkga/summaries/Ось.m3d.json", log[0].files)   # сводка записана в тот же коммит
        self.assertFalse(self.repo.status())
        self.assertEqual(win.message_var.get(), "")
        self.assertEqual(list(win.items.values()), [])

    def test_restore_returns_bytes_through_undoable_session(self):
        committed = (self.project / "Втулка.m3d").read_bytes()
        self.part("Втулка.m3d", 10, 40)
        changed = (self.project / "Втулка.m3d").read_bytes()
        win = self.open()
        self.select("Втулка.m3d")
        with mock.patch("mkga.ui.versions.messagebox.askyesno", return_value=True):
            win.restore_selected()
            self.idle()
        self.assertEqual((self.project / "Втулка.m3d").read_bytes(), committed)
        session = self.store.sessions()[0]
        self.assertEqual(session.mod_id, "versions")
        self.assertTrue(self.store.undo(session.id).ok)            # откат из хаба возвращает правку
        self.assertEqual((self.project / "Втулка.m3d").read_bytes(), changed)

    def test_restore_refused_when_file_is_open_in_kompas(self):
        self.part("Втулка.m3d", 10, 40)
        changed = (self.project / "Втулка.m3d").read_bytes()
        win = self.open()
        self.select("Втулка.m3d")
        with mock.patch("mkga.ui.versions.messagebox.askyesno", return_value=True), \
                mock.patch("mkga.core.api5.is_open", return_value=True):
            win.restore_selected()
            self.idle()
        self.assertEqual((self.project / "Втулка.m3d").read_bytes(), changed)
        self.assertIn("открыт в КОМПАС", win.log_text.get("1.0", "end"))

    def test_declined_restore_changes_nothing(self):
        self.part("Втулка.m3d", 10, 40)
        changed = (self.project / "Втулка.m3d").read_bytes()
        win = self.open()
        self.select("Втулка.m3d")
        with mock.patch("mkga.ui.versions.messagebox.askyesno", return_value=False):
            win.restore_selected()
            self.idle()
        self.assertEqual((self.project / "Втулка.m3d").read_bytes(), changed)

    def test_new_file_cannot_be_restored(self):
        self.part("Ось.m3d", 5, 60)
        win = self.open()
        self.select("Ось.m3d")
        self.assertIn("disabled", win.restore_btn.state())
        self.assertIn("возвращать не к чему", win.restore_note.cget("text"))

    def test_folder_without_repo_offers_init(self):
        folder = self.tmp / "Новая папка"
        folder.mkdir()
        win = self.open(folder)
        self.assertEqual(win.state, "norepo")
        self.assertEqual(win.notice_btn.cget("text"), "Создать репозиторий проекта")
        with mock.patch("mkga.ui.versions.messagebox.askyesno", return_value=True):
            win.init_repo()
            self.idle()
        self.assertTrue((folder / ".git").is_dir())
        self.assertEqual(win.state, "ready")

    def test_without_git_offers_download_and_changes_nothing(self):
        with mock.patch("mkga.ui.versions.find_git", return_value=None):
            win = self.open(git=None)
        self.assertEqual(win.state, "nogit")
        self.assertEqual(win.notice_btn.cget("text"), "Скачать MinGit…")
        self.assertIn("disabled", win.commit_btn.state())

    def test_fits_small_screens_without_clipping(self):
        from mkga.ui.bench import find_clipped_widgets
        self.part("Втулка.m3d", 10, 40)
        for screen in ("1366x768@100", "1920x1080@100", "1920x1080@125"):
            with self.subTest(screen=screen), mock.patch.dict(os.environ, {"MKGA_FAKE_SCREEN": screen}):
                win = self.open(auto_kompas=False)
                win.fit_min_size()
                self.assertFalse(win.scrolling, screen)
                min_w, min_h = win.root.minsize()
                win.root.geometry(f"{min_w}x{min_h}")
                self.select("Втулка.m3d")
                for _ in range(10):
                    win.root.update()
                self.assertEqual(find_clipped_widgets(win.root), [], screen)
                win.close()
                self.win = None
                gc.collect()


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class HubVersionsButtonTests(unittest.TestCase):
    def test_button_remembers_folder_and_launches_window_process(self):
        import tempfile
        from mkga.core.safe_io import BackupStore
        from mkga.ui.hub import HubWindow
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project = base / "Проект"
            project.mkdir()
            launched = []
            win = HubWindow(mods_dir=base / "mods", registry="demo", store=BackupStore(base / "b"), theme_name="dark",
                            loader=lambda _s: [], bundled=[], state={"catalog_loaded": True},
                            versions_launcher=lambda *a, **k: launched.append((a, k)),
                            ask_folder=lambda **k: str(project))
            try:
                win.open_versions()
                self.assertEqual(launched[0][0], (base / "mods", str(project), "dark"))
                self.assertEqual(win.ctx.settings.get("versions_folder"), str(project))
                launched.clear()
                win._ask_folder = lambda **k: ""                      # отмена выбора: ничего не запускается
                win.open_versions()
                self.assertEqual(launched, [])
            finally:
                win.close()
                gc.collect()


if __name__ == "__main__":
    unittest.main()
