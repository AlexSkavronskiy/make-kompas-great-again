"""Мод «GitCAD» (A07, `mods/versions/mkga_versions/ui.py`): настоящий git, фейковый КОМПАС, диалоги подменены.

Нужны дисплей (tkinter) и git; без них тесты пропускаются (CI без дисплея).
"""

import gc
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests.test_ui import display_available
from tests.test_versions_view import GIT, ProjectCase

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "versions"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))
UI = "mkga_versions.ui"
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
        from mkga_versions.ui import VersionsWindow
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
        with mock.patch(f"{UI}.messagebox.askyesno", return_value=True):
            win.restore_selected()
            self.idle()
        self.assertEqual((self.project / "Втулка.m3d").read_bytes(), committed)
        session = self.store.sessions()[0]
        self.assertEqual(session.mod_id, "versions")
        self.assertTrue(self.store.undo(session.id).ok)            # откат из хаба возвращает правку
        self.assertEqual((self.project / "Втулка.m3d").read_bytes(), changed)

    def test_restore_without_ready_store_like_launch_from_hub(self):
        """Запуск из хаба: `ctx.backups` пустой (ошибка 03.12.2026 «'NoneType' object has no attribute 'begin'»)."""
        from mkga.runner import ModContext
        from mkga_versions.ui import VersionsWindow
        committed = (self.project / "Втулка.m3d").read_bytes()
        self.part("Втулка.m3d", 10, 40)
        ctx = ModContext(mod_dir=self.tmp, data_dir=self.tmp / "data", mod_id="versions", connect=lambda: self.kompas)
        self.assertIsNone(ctx.backups)
        self.win = VersionsWindow(ctx, self.project, git=GIT, auto_kompas=False)
        self.idle()
        self.select("Втулка.m3d")
        with mock.patch(f"{UI}.messagebox.askyesno", return_value=True):
            self.win.restore_selected()
            self.idle()
        self.assertEqual((self.project / "Втулка.m3d").read_bytes(), committed)
        self.assertNotIn("NoneType", self.win.log_text.get("1.0", "end"))
        session = ctx.backups.sessions()[0]                 # хранилище в MKGA_HOME теста, откат работает
        self.assertEqual(session.mod_id, "versions")
        self.assertTrue(ctx.backups.undo(session.id).ok)

    def test_restore_refused_when_file_is_open_in_kompas(self):
        self.part("Втулка.m3d", 10, 40)
        changed = (self.project / "Втулка.m3d").read_bytes()
        win = self.open()
        self.select("Втулка.m3d")
        with mock.patch(f"{UI}.messagebox.askyesno", return_value=True), \
                mock.patch("mkga.core.api5.is_in_use", return_value=True):
            win.restore_selected()
            self.idle()
        self.assertEqual((self.project / "Втулка.m3d").read_bytes(), changed)
        self.assertIn("открыт в КОМПАС", win.log_text.get("1.0", "end"))

    def test_declined_restore_changes_nothing(self):
        self.part("Втулка.m3d", 10, 40)
        changed = (self.project / "Втулка.m3d").read_bytes()
        win = self.open()
        self.select("Втулка.m3d")
        with mock.patch(f"{UI}.messagebox.askyesno", return_value=False):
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
        with mock.patch(f"{UI}.messagebox.askyesno", return_value=True):
            win.init_repo()
            self.idle()
        self.assertTrue((folder / ".git").is_dir())
        self.assertEqual(win.state, "ready")

    def test_without_git_offers_download_and_changes_nothing(self):
        with mock.patch(f"{UI}.find_git", return_value=None):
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


@needs
class ModTests(ProjectCase):
    """Мод целиком: манифест, выбор папки в окне, запоминание папки."""

    def tearDown(self):
        gc.collect()

    def test_manifest_is_valid_and_guard_finds_no_writes(self):
        from mkga.guard import check_path, violations
        from mkga.manifest import load_manifest
        manifest = load_manifest(MOD_DIR)
        self.assertEqual((manifest.id, manifest.kind), ("versions", "app"))
        self.assertEqual(violations(check_path(MOD_DIR)), [])

    def test_window_without_folder_asks_for_one_and_remembers_it(self):
        from mkga.runner import ModContext
        from mkga_versions.ui import VersionsWindow
        self.build_history()
        ctx = ModContext(mod_dir=MOD_DIR, data_dir=self.tmp / "data", backups=self.store, mod_id="versions",
                         connect=lambda: self.kompas)
        win = VersionsWindow(ctx, None, git=GIT, auto_kompas=False, ask_folder=lambda **k: str(self.project))
        try:
            win.wait_idle(20)
            self.assertEqual(win.state, "nofolder")
            self.assertEqual(win.notice_btn.cget("text"), "Выбрать папку…")
            win.choose_folder()
            win.wait_idle(20)
            win.root.update()
            win.wait_idle(20)
            self.assertEqual(win.state, "ready")
            self.assertEqual(ctx.settings.get("folder"), str(self.project))
            self.assertIn(self.project.name, win.root.title())
            self.assertEqual(len(win.history), 2)
        finally:
            win.close()

    def test_run_app_opens_last_folder(self):
        from mkga.runner import ModContext
        import mkga_versions.ui as ui
        ctx = ModContext(mod_dir=MOD_DIR, data_dir=self.tmp / "data", backups=self.store, mod_id="versions")
        ctx.settings.set("folder", str(self.project))
        opened = []

        class Fake:
            def __init__(self, c, folder):
                opened.append(folder)

            def mainloop(self):
                pass

        with mock.patch.object(ui, "VersionsWindow", Fake):
            ui.run_app(ctx)
            ctx.settings.set("folder", str(self.tmp / "нет такой папки"))
            ui.run_app(ctx)
        self.assertEqual(opened, [self.project, None])


@needs
class RemoteWindowTests(ProjectCase):
    """A11 в окне: «сервер» это голый репозиторий в папке, сайты GitHub и GitLab подставные (`tests/fake_servers.py`)."""

    def setUp(self):
        super().setUp()
        from mkga.vcs.credentials import MemoryCredentialStore
        from mkga.vcs.git import run_git
        from mkga.vcs.sync import Sync
        self.build_history()
        self.server = self.tmp / "server.git"
        run_git(self.tmp, "init", "--bare", "-b", "main", str(self.server), git=GIT)
        self.creds = MemoryCredentialStore()
        self.opened_urls = []
        self.sync = Sync(self.repo)
        self.win = None

    def tearDown(self):
        if self.win is not None:
            self.win.close()
            self.win = None
        gc.collect()

    def open(self, folder=None, factory=None, **kw):
        from mkga.runner import ModContext
        from mkga_versions.ui import VersionsWindow
        ctx = ModContext(mod_dir=self.tmp, data_dir=self.tmp / "data", backups=self.store, mod_id="versions",
                         connect=lambda: self.kompas)
        self.win = VersionsWindow(ctx, folder or self.project, git=GIT, auto_kompas=False, credentials=self.creds,
                                  provider_factory=factory, open_url=self.opened_urls.append, **kw)
        self.idle()
        return self.win

    def idle(self, timeout=30.0):
        for _ in range(6):
            self.win.wait_idle(timeout)
            self.win.root.update()
        self.win.wait_idle(timeout)

    def logged(self) -> str:
        return self.win.log_text.get("1.0", "end")

    def second_computer(self):
        from mkga.vcs.sync import Sync
        other = Sync.clone(str(self.server), self.tmp / "Второй", git=GIT)
        other.init(store=self.store)
        return other, Sync(other)

    def test_header_shows_branch_and_server_state(self):
        win = self.open()
        self.assertEqual(win.branch_btn.cget("text"), "Ветка: main  ▾")
        self.assertEqual(win.server_var.get(), "сервер не подключён")
        self.assertIn("disabled", win.push_btn.state())
        self.sync.set_remote(str(self.server))
        win.refresh()
        self.idle()
        self.assertIn("ветка ещё не на сервере", win.server_var.get())
        win.push()
        self.idle()
        self.assertIn("Отправлено на сервер: ветка main", self.logged())
        self.assertIn("синхронно", win.server_var.get())
        self.part("Ось.m3d", 5, 60)
        self.repo.commit("Ось")
        win.refresh()
        self.idle()
        self.assertEqual(win.push_btn.cget("text"), "Отправить  ↑1")

    def test_pull_through_window_uses_undoable_session(self):
        self.sync.set_remote(str(self.server))
        self.sync.push()
        other, other_sync = self.second_computer()
        (other.folder / "Шайба.m3d").write_bytes(b"\x00WASHER from B")
        other.commit("B: шайба")
        other_sync.push()
        before = (self.project / "Шайба.m3d").read_bytes()
        win = self.open()
        win.pull()
        self.idle()
        self.assertEqual((self.project / "Шайба.m3d").read_bytes(), b"\x00WASHER from B")
        session = next(s for s in self.store.sessions() if s.title.startswith("Получить с сервера"))
        self.assertTrue(self.store.undo(session.id).ok)
        self.assertEqual((self.project / "Шайба.m3d").read_bytes(), before)
        self.assertIn("журнале отката", self.logged())

    def test_dirty_folder_offers_snapshot_before_pull(self):
        self.sync.set_remote(str(self.server))
        self.sync.push()
        other, other_sync = self.second_computer()
        (other.folder / "Шайба.m3d").write_bytes(b"\x00WASHER B")
        other.commit("B: шайба")
        other_sync.push()
        self.part("Ось.m3d", 5, 60)                       # своя несохранённая правка
        washer = (self.project / "Шайба.m3d").read_bytes()
        win = self.open()
        questions = []
        with mock.patch.object(win, "ask", side_effect=lambda text, q="": questions.append(text) or False):
            win.pull()
            self.idle()
        self.assertIn("Ось.m3d", questions[0])
        self.assertEqual((self.project / "Шайба.m3d").read_bytes(), washer)            # не тронута
        with mock.patch.object(win, "ask", return_value=True):
            win.pull()
            self.idle()
        self.assertEqual((self.project / "Шайба.m3d").read_bytes(), b"\x00WASHER B")
        self.assertTrue(any(e.message == "до: получить с сервера" for e in self.repo.log()))

    def make_conflict(self):
        self.sync.set_remote(str(self.server))
        self.sync.push()
        other, other_sync = self.second_computer()
        (other.folder / "Втулка.m3d").write_bytes(b"\x00PART from B")
        other.commit("B: втулка")
        other_sync.push()
        (self.project / "Втулка.m3d").write_bytes(b"\x00PART mine")
        self.repo.commit("A: втулка")
        win = self.open()
        win.pull()
        self.idle()
        from mkga_versions.remote_ui import ConflictsDialog
        dialog = next(d for d in win._dialogs if isinstance(d, ConflictsDialog))
        return win, dialog

    def test_conflict_window_takes_server_version(self):
        win, dialog = self.make_conflict()
        self.assertEqual([i.path for i in dialog.items], ["Втулка.m3d"])
        self.assertEqual(win.server_var.get(), "нужен выбор версий")
        self.assertEqual(win.pull_btn.cget("text"), "Выбрать версии…")
        self.assertIn("disabled", dialog.done_btn.state())
        dialog.choose("Втулка.m3d", "theirs")
        self.assertNotIn("disabled", dialog.done_btn.state())
        dialog.done()
        self.idle()
        self.assertEqual((self.project / "Втулка.m3d").read_bytes(), b"\x00PART from B")
        self.assertEqual(win._dialogs, [])
        self.assertFalse(self.sync.merging())
        self.assertIn("Слияние зафиксировано", self.logged())

    def test_conflict_window_abort_restores_files(self):
        win, dialog = self.make_conflict()
        with mock.patch("mkga_versions.remote_ui.messagebox.askyesno", return_value=True):
            dialog.abort()
            self.idle()
        self.assertFalse(self.sync.merging())
        self.assertEqual((self.project / "Втулка.m3d").read_bytes(), b"\x00PART mine")

    def test_connect_wizard_own_gitlab_with_token_creates_repo_and_pushes(self):
        from mkga.vcs.remote import make_provider
        from tests.fake_servers import FakeApi
        api = FakeApi()
        self.addCleanup(api.close)
        token = "glpat-SECRET-123456"
        api.route("GET", "/api/v4/user", lambda r: (200, {"username": "ivan"}) if
                  r.headers.get("Authorization") == f"Bearer {token}" else (401, {"message": "401 Unauthorized"}))
        api.route("POST", "/api/v4/projects", lambda r: (201, {
            "path_with_namespace": "ivan/proekt", "http_url_to_repo": str(self.server), "web_url": api.url,
            "visibility": "private"}))
        win = self.open(factory=lambda kind, web, tok: make_provider(kind, web, tok, client_id=""))
        dialog = win.open_connect()
        dialog.service_var.set("server")
        dialog.server_var.set(api.url)
        dialog.update()
        dialog.next()
        self.assertEqual(dialog.step, 1)
        self.assertFalse(dialog.device_box.winfo_ismapped())          # своему серверу только токен
        dialog.open_token_page()
        self.assertIn("/-/user_settings/personal_access_tokens", self.opened_urls[-1])
        dialog.token_var.set("wrong")
        dialog.token_login()
        self.idle()
        self.assertIn("не принял вход", self.logged())
        dialog.token_var.set(token)
        dialog.token_login()
        self.idle()
        self.assertEqual(dialog.step, 2)
        self.assertEqual(self.creds.load(api.url.split("://")[1])[1].token, token)
        dialog.repo_name_var.set("Проект")
        dialog.connect()
        self.idle()
        self.assertEqual(self.sync.remote_url(), str(self.server))
        self.assertEqual(self.sync.ahead_behind(), (0, 0))
        self.assertNotIn(token, self.logged())
        self.assertNotIn(token, (self.project / ".git" / "config").read_text(encoding="utf-8"))
        body = next(r for r in api.requests if r.method == "POST").json()
        self.assertEqual((body["name"], body["visibility"]), ("Проект", "private"))

    def test_device_login_button_shown_only_with_client_id(self):
        from mkga.vcs.remote import make_provider
        win = self.open(factory=lambda kind, web, tok: make_provider(kind, web, tok, client_id="Iv1.example0000"))
        dialog = win.open_connect()
        dialog.next()
        self.idle()
        self.assertTrue(dialog.device_box.winfo_ismapped())
        dialog.close()
        win._provider_factory = lambda kind, web, tok: make_provider(kind, web, tok, client_id="")  # нет приложения
        dialog = win.open_connect()
        dialog.next()
        self.idle()
        self.assertFalse(dialog.device_box.winfo_ismapped())

    def test_requests_page_lists_opens_and_merges(self):
        from mkga.vcs.credentials import Account, Secret
        from mkga.vcs.remote import make_provider
        from tests.fake_servers import FakeApi
        api = FakeApi()
        self.addCleanup(api.close)
        pr = {"number": 4, "title": "Длина 40", "head": {"ref": "dlina", "sha": "abc"}, "base": {"ref": "main"},
              "user": {"login": "petr"}, "html_url": "https://github.com/ivan/p/pull/4"}
        api.route("GET", "/api/repos/ivan/p/pulls", lambda r: (200, [pr]))
        api.route("GET", "/api/repos/ivan/p/commits/abc/check-runs", lambda r: (200, {"check_runs": []}))
        api.route("PUT", "/api/repos/ivan/p/pulls/4/merge", lambda r: (200, {"merged": True, "sha": "m"}))
        host = api.url.split("://")[1]
        self.creds.save(Account(kind="github", host=host, login="ivan", web_url=api.url), Secret("tok"))
        self.sync.set_remote(f"{api.url}/ivan/p.git")
        win = self.open(factory=lambda kind, web, tok: make_provider(kind, web, tok, api_url=api.url + "/api"))
        win.show_page("requests")
        win.root.update()
        self.assertTrue(win.requests_page.winfo_ismapped())
        self.assertFalse(win.changes_page.winfo_ismapped())
        win.load_requests()
        self.idle()
        self.assertEqual(win.req_tree.item("pr0", "text"), "№4  Длина 40")
        self.assertEqual(win.req_tree.item("pr0", "values")[1:], ("petr", "нет"))
        win.req_tree.selection_set("pr0")
        win.root.update()
        win.open_request()
        self.assertEqual(self.opened_urls[-1], "https://github.com/ivan/p/pull/4")
        with mock.patch(f"{UI}.messagebox.askyesno", return_value=True):
            win.merge_request()
            self.idle()
        self.assertTrue(any(r.method == "PUT" for r in api.requests))
        self.assertIn("слит на сайте", self.logged())

    def test_clone_dialog_gets_project_into_new_folder(self):
        self.sync.set_remote(str(self.server))
        self.sync.push()
        empty = self.tmp / "пусто"
        empty.mkdir()
        win = self.open(folder=empty)
        dialog = win.open_clone()
        dialog.url_var.set(str(self.server))
        dialog.parent_var.set(str(self.tmp))
        dialog.name_var.set("Копия")
        dialog.update()
        self.assertNotIn("disabled", dialog.clone_btn.state())
        dialog.clone()
        self.idle()
        self.assertEqual(win.folder, self.tmp / "Копия")
        self.assertEqual(win.state, "ready")
        self.assertEqual(len(win.history), 2)
        self.assertTrue((self.tmp / "Копия" / "Втулка.m3d").is_file())

    def test_accounts_dialog_logout(self):
        from mkga.vcs.credentials import Account, Secret
        self.creds.save(Account(kind="github", host="github.com", login="ivan", web_url="https://github.com"),
                        Secret("tok"))
        win = self.open()
        dialog = win.open_accounts()
        dialog.tree.selection_set("a0")
        dialog.update()
        with mock.patch("mkga_versions.remote_ui.messagebox.askyesno", return_value=True):
            dialog.logout()
        self.assertEqual(self.creds.accounts(), [])

    def test_branches_from_window(self):
        win = self.open()
        dialog = win.new_branch()
        dialog.var.set("эскиз")
        dialog.ok()
        self.idle()
        self.assertEqual(self.sync.branch(), "эскиз")
        self.assertEqual(win.branch_btn.cget("text"), "Ветка: эскиз  ▾")
        menu = win.branch_menu()
        labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
                  if menu.type(i) not in ("separator",)]
        self.assertIn("✓  эскиз", labels)
        self.assertIn("     main", labels)
        win.switch_branch("main")
        self.idle()
        self.assertEqual(self.sync.branch(), "main")
        with mock.patch(f"{UI}.messagebox.askyesno", return_value=True):
            win.delete_branch("эскиз")
            self.idle()
        self.assertEqual([b.name for b in self.sync.branches()], ["main"])

    def test_project_menu_recent_and_close(self):
        other = self.tmp / "Другой проект"
        other.mkdir()
        win = self.open()
        self.assertEqual(win.root.title(), f"GitCAD: MKGA — {self.project.name}")
        self.assertEqual(win.folder_btn.cget("text"), "Проект  ▾")
        win.set_folder(other)
        self.idle()
        self.assertEqual(win.state, "norepo")
        menu = win.project_menu()
        labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) != "separator"]
        self.assertTrue(labels[0].startswith(self.project.name))             # недавний проект первым
        self.assertIn("Закрыть проект", labels)
        menu.invoke(0)                                                        # вернуться к прежнему проекту
        self.idle()
        self.assertEqual((win.folder, win.state), (self.project, "ready"))
        win.close_project()
        self.idle()
        self.assertEqual((win.folder, win.state), (None, "nofolder"))
        self.assertEqual(win.ctx.settings.get("folder"), "")
        self.assertEqual(win.root.title(), "GitCAD: MKGA")
        self.assertEqual(win.recent_projects()[:2], [self.project, other])

    def test_quick_account_switch_from_server_menu(self):
        from mkga.vcs.credentials import Account, Secret
        for login in ("ivan", "petr"):
            self.creds.save(Account(kind="github", host="github.com", login=login, web_url="https://github.com"),
                            Secret(f"t-{login}"))
        self.sync.set_remote("https://github.com/ivan/proekt.git")
        win = self.open()
        self.assertIn("GitHub: petr", win.folder_var.get())                    # последний вход основной
        self.assertIn("ivan/proekt", win.server_var.get())
        menu = win.server_menu()
        index = next(i for i in range(menu.index("end") + 1)
                     if menu.type(i) == "cascade" and "Аккаунт на github.com" in menu.entrycget(i, "label"))
        sub = win.root.nametowidget(menu.entrycget(index, "menu"))
        labels = [sub.entrycget(i, "label") for i in range(sub.index("end") + 1) if sub.type(i) != "separator"]
        self.assertEqual(labels, ["     ivan", "✓  petr", "Войти другим аккаунтом…", "Выйти из petr"])
        sub.invoke(0)
        self.assertEqual(self.creds.load("github.com")[0].login, "ivan")
        self.assertIn("GitHub: ivan", win.folder_var.get())
        from mkga.vcs.remote import parse_remote_url
        dialog = win.login_other(parse_remote_url("https://github.com/ivan/proekt"))
        self.assertTrue(dialog.force_login)
        dialog.next()
        self.assertEqual(dialog.step, 1)                                       # вход заново, а не пропуск

    def test_wizard_with_existing_login_offers_other_account_and_logout(self):
        from mkga.vcs.credentials import Account, Secret
        from mkga.vcs.remote import make_provider
        self.creds.save(Account(kind="github", host="github.com", login="ivan", web_url="https://github.com"),
                        Secret("t-ivan"))
        win = self.open(factory=lambda kind, web, tok: make_provider(kind, web, tok, client_id="Iv1.example0000"))
        dialog = win.open_connect()
        self.idle()
        self.assertEqual(dialog.next_btn.cget("text"), "Продолжить как ivan")
        self.assertTrue(dialog.known_box.winfo_ismapped())
        dialog.login_other()                                     # другим аккаунтом: снова шаг входа
        self.assertEqual(dialog.step, 1)
        dialog.back()
        self.assertEqual(dialog.step, 0)
        with mock.patch(f"{UI}.messagebox.askyesno", return_value=True):
            dialog.logout_known()
        self.idle()
        self.assertEqual(self.creds.accounts(), [])
        self.assertEqual(dialog.next_btn.cget("text"), "Далее")
        self.assertFalse(dialog.known_box.winfo_ismapped())

    def test_accounts_login_always_starts_new_login_and_menu_logout(self):
        from mkga.vcs.credentials import Account, Secret
        from mkga_versions.remote_ui import ConnectDialog
        self.creds.save(Account(kind="github", host="github.com", login="ivan", web_url="https://github.com"),
                        Secret("t-ivan"))
        self.sync.set_remote("https://github.com/ivan/proekt.git")
        win = self.open()
        accounts = win.open_accounts()
        accounts.login()
        dialog = next(d for d in win._dialogs if isinstance(d, ConnectDialog))
        dialog.next()
        self.assertEqual(dialog.step, 1)                         # не пропускает вход из-за уже имеющегося
        dialog.close()
        menu = win.server_menu()
        index = next(i for i in range(menu.index("end") + 1)
                     if menu.type(i) == "cascade" and "Аккаунт на github.com" in menu.entrycget(i, "label"))
        sub = win.root.nametowidget(menu.entrycget(index, "menu"))
        logout = next(i for i in range(sub.index("end") + 1)
                      if sub.type(i) != "separator" and sub.entrycget(i, "label") == "Выйти из ivan")
        with mock.patch(f"{UI}.messagebox.askyesno", return_value=True):
            sub.invoke(logout)
        self.assertEqual(self.creds.accounts(), [])
        self.assertIn("github.com: вход не выполнен", win.folder_var.get())

    def test_dialogs_fit_small_screen(self):
        from mkga.ui.bench import find_clipped_widgets
        from mkga.vcs.remote import make_provider
        with mock.patch.dict(os.environ, {"MKGA_FAKE_SCREEN": "1366x768@100"}):
            win = self.open(factory=lambda kind, web, tok: make_provider(kind, web, tok, client_id="Iv1.example0000"))
            win.fit_min_size()
            self.assertFalse(win.scrolling)
            for make in (win.open_connect, win.open_clone, win.open_accounts):
                dialog = make()
                if make == win.open_connect:
                    dialog.next()
                dialog.fit()
                w, h = dialog.top.minsize()
                dialog.top.geometry(f"{w}x{h}")
                for _ in range(5):
                    win.root.update()
                self.assertLessEqual(h, int(768 * 0.92), make.__name__)
                self.assertEqual(find_clipped_widgets(dialog.top), [], make.__name__)
                dialog.close()


if __name__ == "__main__":
    unittest.main()
