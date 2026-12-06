"""«Взять в работу» (A12, `mkga/vcs/locks.py`): два клона и «сервер» (голый репозиторий) в папке, сети нет.

Пути с кириллицей и пробелами. Проверяется: занял в одном клоне, виден в другом после проверки сервера; из двух
захватов (в том числе одновременных) проходит только один; несколько файлов занимаются все или ни одного; освобождение
своей записи и снятие чужой только отдельным флагом и только той записи, что видел человек; записи не попадают в ветки и
в обычный clone; команды `vcs lock | unlock | locks`; `vcs_status` в MCP (только чтение); git по HTTP с входом по
токену (токен не утекает). Окно GitCAD: пометки, страница «Занятость», вопросы перед фиксацией и отправкой.
"""

import argparse
import contextlib
import gc
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from mkga.core.safe_io import BackupStore
from mkga.vcs import cli as vcs_cli
from mkga.vcs.credentials import TEST_FILE_ENV, Account, FileCredentialStore, Secret
from mkga.vcs.git import VcsError, find_git, run_git
from mkga.vcs.locks import LOCKS_NS, MIRROR_NS, BusyError, LockError, Locks, foreign_text, lock_key
from mkga.vcs.repo import Repo
from mkga.vcs.sync import Sync

GIT = find_git()
requires_git = unittest.skipIf(GIT is None, "git не установлен: тесты занятости пропущены")

PART = "Узлы сборки/Втулка с пазом.m3d"
WASHER = "Шайба плоская.m3d"


def cli(*argv) -> tuple[int, str, str]:
    """`python -m mkga vcs ...` в этом процессе: код выхода, stdout, stderr."""
    parser = argparse.ArgumentParser()
    vcs_cli.register(parser.add_subparsers())
    args = parser.parse_args(["vcs", *argv])
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            mock.patch.object(sys, "stdin", io.StringIO("")):
        code = args.func(args)
    return code, out.getvalue(), err.getvalue()


class LockCase(unittest.TestCase):
    """Сервер «Сервер проекта.git», клон Ивана (первая фиксация отправлена) и клон Петра."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name) / "общая папка"
        self.tmp.mkdir()
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text("", encoding="utf-8")
        self.cred_file = self.tmp / "credentials.json"
        env = mock.patch.dict(os.environ, {"MKGA_HOME": str(self.tmp / "home"), "GIT_CONFIG_GLOBAL": str(gitconfig),
                                           "GIT_CONFIG_NOSYSTEM": "1", TEST_FILE_ENV: str(self.cred_file)})
        env.start()
        self.addCleanup(env.stop)
        self.store = BackupStore(self.tmp / "store", trash=lambda p: p.unlink())
        self.server = self.tmp / "Сервер проекта.git"
        run_git(self.tmp, "init", "--bare", "-b", "main", str(self.server), git=GIT)
        self.ivan = Repo(self.tmp / "Иван А", git=GIT).init(store=self.store)
        self.author(self.ivan, "Иван Петров", "ivan@example.org")
        self.write(self.ivan, PART, b"\x00PART v1")
        self.write(self.ivan, WASHER, b"\x00WASHER v1")
        self.ivan.commit("Первая версия")
        self.si = Sync(self.ivan)
        self.si.set_remote(str(self.server))
        self.si.push()
        self.li = Locks(self.si)
        self.petr = Sync.clone(str(self.server), self.tmp / "Пётр Б", git=GIT)
        self.petr.init(store=self.store)
        self.author(self.petr, "Пётр Сидоров", "petr@example.org")
        self.sp = Sync(self.petr)
        self.lp = Locks(self.sp)

    @staticmethod
    def author(repo: Repo, name: str, email: str) -> None:
        run_git(repo.folder, "config", "user.name", name, git=GIT)
        run_git(repo.folder, "config", "user.email", email, git=GIT)

    @staticmethod
    def write(repo: Repo, rel: str, data: bytes) -> Path:
        path = repo.folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def server_refs(self) -> list[str]:
        text = run_git(self.tmp, "--git-dir", str(self.server), "for-each-ref", "--format=%(refname)",
                       git=GIT).decode("utf-8")
        return text.split()


@requires_git
class LockTests(LockCase):
    def test_lock_is_seen_by_other_clone_after_check(self):
        taken = self.li.lock([PART])
        self.assertEqual([(lock.path, lock.mine, lock.who) for lock in taken], [(PART, True, "Иван Петров")])
        self.assertEqual(self.li.all()[0].text()[:20], "в работе у вас, с " + taken[0].since_text[:2])
        self.assertEqual(self.lp.all(), [])                         # без проверки сервера Пётр не знает
        self.assertIn("не проверялся", self.lp.checked_text())
        self.sp.fetch()                                             # «Проверить сервер»
        seen = self.lp.all()
        self.assertEqual([(lock.path, lock.mine, lock.who, lock.branch) for lock in seen],
                         [(PART, False, "Иван Петров", "main")])
        self.assertTrue(seen[0].text().startswith("занят: Иван Петров, с "))
        self.assertEqual(seen[0].mark(), "занят: Иван Петров")
        self.assertIn("по проверке сервера", self.lp.checked_text())
        self.assertEqual([lock.path for lock in self.lp.foreign([PART, WASHER])], [PART])
        self.assertEqual(self.lp.own(), [])
        self.assertIn(f"{LOCKS_NS}{lock_key(PART)}", self.server_refs())

    def test_second_grab_is_refused_and_names_holder(self):
        self.li.lock([PART])
        with self.assertRaises(BusyError) as err:
            self.lp.lock([PART])                                    # копия Петра устарела: решает сервер
        self.assertIn("Иван Петров", str(err.exception))
        self.assertIn(PART, str(err.exception))
        self.assertEqual([lock.who for lock in self.lp.all()], ["Иван Петров"])   # после отказа копия обновлена
        self.assertTrue(self.li.all()[0].mine)

    def test_simultaneous_grab_gives_the_file_to_exactly_one(self):
        barrier = threading.Barrier(2)
        results: dict[str, object] = {}

        def grab(name, locks):
            barrier.wait()
            try:
                results[name] = locks.lock([WASHER])
            except VcsError as e:
                results[name] = e

        threads = [threading.Thread(target=grab, args=(n, lk)) for n, lk in (("ivan", self.li), ("petr", self.lp))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        errors = [r for r in results.values() if isinstance(r, BusyError)]
        wins = [r for r in results.values() if isinstance(r, list)]
        self.assertEqual((len(wins), len(errors)), (1, 1), results)
        self.sp.fetch()
        self.si.fetch()
        owner = self.lp.all()[0].who
        self.assertEqual(owner, wins[0][0].who)
        self.assertEqual(sum(1 for lk in (self.li, self.lp) if lk.all()[0].mine), 1)

    def test_several_files_all_or_nothing(self):
        self.li.lock([PART])
        with self.assertRaises(BusyError) as err:
            self.lp.lock([WASHER, PART])
        self.assertEqual(err.exception.taken, [])
        self.si.fetch()
        self.assertEqual([lock.path for lock in self.li.all()], [PART])    # шайба не занята
        taken = self.lp.lock([WASHER])
        self.assertEqual([lock.path for lock in taken], [WASHER])

    def test_lock_twice_is_harmless_and_case_of_path_does_not_matter(self):
        first = self.li.lock([PART])
        again = self.li.lock([PART])
        self.assertEqual([lock.oid for lock in again], [first[0].oid])
        self.assertEqual(lock_key(PART), lock_key(PART.upper()))
        self.assertEqual(lock_key("Узлы\\Втулка.m3d"), lock_key("Узлы/Втулка.m3d"))

    def test_release_own_and_other_only_with_separate_flag(self):
        self.li.lock([PART, WASHER])
        self.sp.fetch()
        with self.assertRaises(LockError) as err:
            self.lp.unlock([PART])
        self.assertIn("--others", str(err.exception))
        self.assertEqual(len(self.server_refs_locks()), 2)
        self.assertEqual(self.li.unlock([WASHER]), [WASHER])        # своё снимается без вопросов
        self.assertEqual(self.lp.unlock([PART], others=True), [PART])  # человек в отпуске: отдельно
        self.assertEqual(self.server_refs_locks(), [])
        self.si.fetch()
        self.assertEqual(self.li.all(), [])
        self.assertEqual(self.li.unlock([PART]), [PART])            # уже свободен: не ошибка

    def server_refs_locks(self) -> list[str]:
        return [r for r in self.server_refs() if r.startswith(LOCKS_NS)]

    def test_forced_release_does_not_remove_a_newer_record(self):
        self.li.lock([PART])
        self.sp.fetch()                                             # Пётр видит запись Ивана
        self.li.unlock([PART])
        self.li.lock([PART])                                        # Иван занял заново (новая запись)
        with self.assertRaises(LockError) as err:
            self.lp.unlock([PART], others=True)
        self.assertIn("изменилась", str(err.exception))
        self.assertEqual(len(self.server_refs_locks()), 1)          # новая запись Ивана цела
        self.assertTrue(self.li.all()[0].mine)

    def test_records_stay_out_of_branches_and_plain_clone(self):
        self.li.lock([PART])
        history = run_git(self.ivan.folder, "log", "--all", "--format=%s", git=GIT).decode("utf-8")
        self.assertNotIn("MKGA: в работе", run_git(self.ivan.folder, "log", "main", "--format=%s", git=GIT)
                         .decode("utf-8"))
        self.assertIn("MKGA: в работе", history)                    # видна только через служебные ссылки
        other = Sync.clone(str(self.server), self.tmp / "Третий", git=GIT)
        refs = run_git(other.folder, "for-each-ref", "--format=%(refname)", git=GIT).decode("utf-8")
        self.assertNotIn("refs/mkga", refs)
        self.assertEqual([b.name for b in Sync(other).branches()], ["main"])
        self.sp.fetch()
        self.assertEqual([b.name for b in self.sp.branches()], ["main"])   # копия записей не ветка

    def test_pull_also_updates_locks_and_server_change_hides_old_marks(self):
        self.li.lock([PART])
        self.sp.pull(self.store, is_open=lambda p: False)
        self.assertEqual([lock.path for lock in self.lp.all()], [PART])
        other = self.tmp / "Другой сервер.git"
        run_git(self.tmp, "init", "--bare", "-b", "main", str(other), git=GIT)
        self.sp.set_remote(str(other))
        self.assertEqual(self.lp.all(), [])                         # отметки старого сервера не показываются
        self.assertIsNone(self.lp.checked_at())

    def test_bad_paths_are_refused(self):
        for bad in ("../Чужое.m3d", ".mkga/config.json", "Нет такого.m3d", str(self.tmp / "вне проекта.m3d")):
            with self.subTest(path=bad), self.assertRaises(VcsError):
                self.li.lock([bad])
        self.assertEqual(self.server_refs_locks(), [])
        self.assertEqual(self.li.lock([str(self.ivan.folder / PART)])[0].path, PART)   # абсолютный путь внутри

    def test_record_under_wrong_key_is_ignored(self):
        oid = self.li._make_record("Подложная.m3d", "Злоумышленник", "x@example.org", "main")
        run_git(self.ivan.folder, "push", "-q", "origin", f"{oid}:{LOCKS_NS}{lock_key(PART)}", git=GIT)
        self.sp.fetch()
        self.assertEqual(self.lp.all(), [])

    def test_without_server_lock_explains(self):
        lonely = Repo(self.tmp / "Без сервера", git=GIT).init(store=self.store)
        self.write(lonely, WASHER, b"x")
        lonely.commit("x")
        with self.assertRaises(VcsError) as err:
            Locks(Sync(lonely)).lock([WASHER])
        self.assertIn("Сервер не подключён", str(err.exception))
        self.assertEqual(Locks(Sync(lonely)).all(), [])

    def test_outgoing_paths_and_warning_text(self):
        self.write(self.petr, WASHER, b"\x00WASHER petr")
        self.petr.commit("Пётр: шайба")
        self.assertEqual(self.lp.outgoing_paths(), [WASHER])
        self.li.lock([WASHER])
        self.sp.fetch()
        busy = self.lp.foreign(self.lp.outgoing_paths())
        text = foreign_text(busy, "отправить изменения")
        self.assertIn("Шайба плоская.m3d: занят: Иван Петров", text)
        self.assertIn("предупреждение, а не запрет", text)


@requires_git
class LockCliTests(LockCase):
    def test_lock_locks_unlock_commands(self):
        code, out, _err = cli("lock", PART, "--folder", str(self.ivan.folder))
        self.assertEqual(code, 0, out)
        self.assertIn(f"{PART}: в работе у вас", out)
        code, out, _err = cli("locks", str(self.petr.folder))
        self.assertIn("сервер ещё не проверялся", out)
        code, out, _err = cli("locks", str(self.petr.folder), "--fetch")
        self.assertEqual(code, 0)
        self.assertIn(f"{PART}: занят: Иван Петров", out)
        code, _out, err = cli("lock", PART, "--folder", str(self.petr.folder))
        self.assertEqual(code, 1)
        self.assertIn("Иван Петров", err)
        code, _out, err = cli("unlock", PART, "--folder", str(self.petr.folder))
        self.assertEqual(code, 1)
        self.assertIn("--others", err)
        code, out, _err = cli("unlock", PART, "--folder", str(self.ivan.folder))
        self.assertEqual((code, out.strip()), (0, f"Свободны: {PART}"))

    def test_commit_and_push_ask_about_foreign_locks(self):
        self.li.lock([WASHER])
        self.sp.fetch()
        self.write(self.petr, WASHER, b"\x00WASHER petr")
        code, _out, err = cli("commit", "Шайба", str(self.petr.folder))
        self.assertEqual(code, 1)                                   # без терминала вопрос задать нельзя
        self.assertIn("--ignore-locks", err)
        self.assertEqual(len(self.petr.log()), 1)
        code, _out, _err = cli("commit", "Шайба", str(self.petr.folder), "--ignore-locks")
        self.assertEqual(code, 0)
        code, _out, err = cli("push", str(self.petr.folder))
        self.assertEqual(code, 1)
        self.assertIn("Шайба плоская.m3d", err)
        self.assertEqual(code, 1)
        code, out, _err = cli("push", str(self.petr.folder), "--ignore-locks")
        self.assertEqual(code, 0)

    def test_push_reminds_to_release_own_locks(self):
        self.li.lock([WASHER])
        self.write(self.ivan, WASHER, b"\x00WASHER v2")
        self.ivan.commit("Шайба v2")
        code, out, _err = cli("push", str(self.ivan.folder))
        self.assertEqual(code, 0)
        self.assertIn(f'vcs unlock "{WASHER}"', out)


@requires_git
class LockMcpTests(LockCase):
    def test_vcs_status_shows_locks_read_only(self):
        from mkga.mcp import vcs_tools
        from mkga.mcp.tools import DATA_MARKER, ToolEnv, call_tool
        self.li.lock([PART])
        self.sp.fetch()
        env = ToolEnv(kompas=lambda: None, confirm=None, store=self.store, work_dir=self.tmp / "work",
                      output_dir=self.tmp / "out", log=lambda _t: None)
        before = self.server_refs()
        with mock.patch("mkga.vcs.sync.Sync._net", side_effect=AssertionError("сеть не нужна")):
            result = call_tool(env, vcs_tools.TOOLS, "vcs_status", {"folder": str(self.petr.folder)})
        text = "\n".join(item["text"] for item in result.content if item.get("type") == "text")
        self.assertIn(f"- {PART}: занят: Иван Петров", text)
        data = json.loads(text.split(DATA_MARKER, 1)[1])
        self.assertEqual([(d["path"], d["who"], d["mine"]) for d in data["locks"]], [(PART, "Иван Петров", False)])
        self.assertIsNotNone(data["locks_checked"])
        self.assertEqual(self.server_refs(), before)

    def test_commit_proposal_mentions_foreign_lock(self):
        from mkga.mcp import vcs_tools
        from mkga.mcp.tools import ToolEnv, call_tool
        self.li.lock([WASHER])
        self.sp.fetch()
        self.write(self.petr, WASHER, b"\x00WASHER petr")
        proposals = []
        env = ToolEnv(kompas=lambda: None, confirm=lambda p: proposals.append(p) or False, store=self.store,
                      work_dir=self.tmp / "work", output_dir=self.tmp / "out", log=lambda _t: None)
        call_tool(env, vcs_tools.TOOLS, "vcs_commit", {"folder": str(self.petr.folder), "message": "Шайба"})
        self.assertIn("взяли в работу другие люди", proposals[0]["note"])
        self.assertIn("Иван Петров", proposals[0]["note"])


@requires_git
class LockOverHttpTests(LockCase):
    """git по HTTP с входом по токену (`tests/fake_servers.GitHttpServer`): токен приходит от помощника."""

    TOKEN = "glpat-TESTTOKEN-locks-0123456789"

    def setUp(self):
        super().setUp()
        from tests.fake_servers import GitHttpServer
        root = self.tmp / "http корень"
        root.mkdir()
        shutil.copytree(self.server, root / "owner" / "proj.git")
        self.http = GitHttpServer(root, self.TOKEN, GIT)
        self.addCleanup(self.http.close)
        self.url = f"{self.http.url}/owner/proj.git"
        FileCredentialStore(self.cred_file).save(
            Account(kind="gitlab", host=self.http.host, login="tester", web_url=self.http.url), Secret(self.TOKEN))
        self.si.set_remote(self.url)
        self.sp.set_remote(self.url)

    def test_lock_and_release_over_http_without_token_leaks(self):
        calls: list[tuple] = []
        real_popen = subprocess.Popen

        def spy(argv, *a, **kw):
            calls.append((list(argv), dict(kw.get("env") or {})))
            return real_popen(argv, *a, **kw)

        lines: list[str] = []
        with mock.patch("subprocess.Popen", spy):
            self.li.lock([PART], on_line=lines.append)
            self.sp.fetch(on_line=lines.append)
            with self.assertRaises(BusyError):
                self.lp.lock([PART], on_line=lines.append)
            self.assertEqual(self.lp.unlock([PART], others=True, on_line=lines.append), [PART])
        self.assertIn("oauth2", self.http.auth_seen)
        self.assertTrue(calls)
        for argv, env in calls:
            self.assertNotIn(self.TOKEN, " ".join(argv))
            self.assertNotIn(self.TOKEN, " ".join(f"{k}={v}" for k, v in env.items()))
        self.assertNotIn(self.TOKEN, "\n".join(lines))
        for folder in (self.ivan.folder, self.petr.folder):
            for path in (folder / ".git").rglob("*"):
                if path.is_file() and path.stat().st_size < 2_000_000:
                    self.assertNotIn(self.TOKEN.encode(), path.read_bytes(), path)
        self.si.fetch()
        self.assertEqual(self.li.all(), [])

    def test_without_login_lock_fails_with_clear_text(self):
        FileCredentialStore(self.cred_file).delete(self.http.host, "tester")
        with self.assertRaises(VcsError) as err:
            self.li.lock([PART])
        self.assertIn("не принял вход", str(err.exception))


# =========================== окно GitCAD ==============================================================================
from tests.test_ui import display_available  # noqa: E402

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "versions"
UI = "mkga_versions.ui"


def no_kompas():
    from mkga.core.kompas import KompasNotAvailable
    raise KompasNotAvailable("КОМПАС не запущен (тест)")


needs_window = unittest.skipUnless(display_available() and GIT is not None, "нужны дисплей для tkinter и git")


@needs_window
class LockWindowTests(LockCase):
    def setUp(self):
        super().setUp()
        if str(MOD_DIR) not in sys.path:
            sys.path.insert(0, str(MOD_DIR))
        self.win = None

    def tearDown(self):
        if self.win is not None:
            self.win.close()
            self.win = None
        gc.collect()

    def open(self, repo: Repo):
        from mkga.runner import ModContext
        from mkga.vcs.credentials import MemoryCredentialStore
        from mkga_versions.ui import VersionsWindow
        ctx = ModContext(mod_dir=self.tmp, data_dir=self.tmp / "data", backups=self.store, mod_id="versions",
                         connect=no_kompas)
        self.win = VersionsWindow(ctx, repo.folder, git=GIT, auto_kompas=False, credentials=MemoryCredentialStore(),
                                  open_url=lambda _u: None)
        self.idle()
        return self.win

    def idle(self, timeout=30.0):
        for _ in range(6):
            self.win.wait_idle(timeout)
            self.win.root.update()
        self.win.wait_idle(timeout)

    def logged(self) -> str:
        return self.win.log_text.get("1.0", "end")

    def test_page_take_check_and_release(self):
        win = self.open(self.ivan)
        win.show_page("locks")
        self.assertTrue(win.locks_page.winfo_ismapped() or win.locks_page.grid_info())
        self.assertIn("не проверялся", win.locks_view.checked_var.get())
        with mock.patch(f"{UI}.locks_ui.filedialog.askopenfilenames", return_value=[str(self.ivan.folder / PART)]):
            win.locks_view.take()
            self.idle()
        self.assertIn("Взято в работу", self.logged())
        self.assertEqual([lock.path for lock in win.lock_list], [PART])
        rows = win.locks_view.tree.get_children()
        self.assertEqual(win.locks_view.tree.item(rows[0], "text"), PART)
        self.assertEqual(win.locks_view.tree.set(rows[0], "who"), "вы")
        win.locks_view.tree.selection_set(rows[0])
        win.root.update()
        win.locks_view.release()
        self.idle()
        self.assertEqual(win.lock_list, [])
        self.assertEqual(self.server_refs_locks(), [])

    def server_refs_locks(self):
        return [r for r in self.server_refs() if r.startswith(LOCKS_NS)]

    def test_marks_and_question_before_commit_and_forced_release(self):
        self.li.lock([WASHER])
        self.write(self.petr, WASHER, b"\x00WASHER petr")
        win = self.open(self.petr)
        win.fetch_server()
        self.idle()
        self.assertIn("по проверке сервера", win.locks_view.checked_var.get())
        titles = [win.tree.item(iid, "text") for iid in win.items]
        self.assertTrue(any("Шайба плоская.m3d" in t and "занят: Иван Петров" in t for t in titles), titles)
        win.message_var.set("Шайба")
        with mock.patch(f"{UI}.messagebox.askyesno", return_value=False) as asked:
            win.commit()
            self.idle()
        self.assertIn("Иван Петров", asked.call_args[0][1])
        self.assertEqual(len(self.petr.log()), 1)                   # отказался: не зафиксировано
        with mock.patch(f"{UI}.messagebox.askyesno", return_value=True):
            win.commit()
            self.idle()
        self.assertEqual(len(self.petr.log()), 2)
        # снять чужую: отдельный вопрос, «нет» ничего не меняет
        win.show_page("locks")
        row = win.locks_view.tree.get_children()[0]
        win.locks_view.tree.selection_set(row)
        win.root.update()
        with mock.patch(f"{UI}.locks_ui.messagebox.askyesno", return_value=False) as asked:
            win.locks_view.release()
            self.idle()
        self.assertIn("Иван Петров", asked.call_args[0][1])
        self.assertEqual(len(self.server_refs_locks()), 1)
        with mock.patch(f"{UI}.locks_ui.messagebox.askyesno", return_value=True):
            win.locks_view.release()
            self.idle()
        self.assertEqual(self.server_refs_locks(), [])

    def test_push_asks_about_foreign_and_offers_release_of_own(self):
        self.li.lock([PART])
        self.lp.lock([WASHER])
        self.write(self.petr, WASHER, b"\x00WASHER petr")
        self.write(self.petr, PART, b"\x00PART petr")
        self.petr.commit("Пётр: шайба и втулка")
        win = self.open(self.petr)
        win.fetch_server()
        self.idle()
        questions = []
        with mock.patch.object(win, "ask", side_effect=lambda text, q="": questions.append(text) or False):
            win.push()
            self.idle()
        self.assertIn("Иван Петров", questions[0])                  # чужая втулка: вопрос, отказ
        self.assertEqual(self.sp.ahead_behind(), (1, 0))            # не отправлено
        questions.clear()
        with mock.patch.object(win, "ask", side_effect=lambda text, q="": questions.append(text) or True):
            win.push()
            self.idle()
        self.assertEqual(self.sp.ahead_behind(), (0, 0))
        self.assertIn(WASHER, questions[-1])                        # предложение освободить свою шайбу
        self.assertEqual([lock.path for lock in win.lock_list], [PART])
        self.assertIn("Освобождены", self.logged())

    def test_conflicts_dialog_marks_locked_files(self):
        self.li.lock([WASHER])
        self.write(self.ivan, WASHER, b"\x00WASHER ivan")
        self.ivan.commit("Иван: шайба")
        self.si.push()
        self.write(self.petr, WASHER, b"\x00WASHER petr")
        self.petr.commit("Пётр: шайба")
        win = self.open(self.petr)
        win.pull()
        self.idle()
        from mkga_versions.remote_ui import ConflictsDialog
        dialog = next(d for d in win._dialogs if isinstance(d, ConflictsDialog))
        self.assertIn("занят: Иван Петров", dialog.tree.item("c0", "text"))

    def test_fits_small_screen_on_locks_page(self):
        from mkga.ui.bench import find_clipped_widgets
        self.li.lock([PART])
        with mock.patch.dict(os.environ, {"MKGA_FAKE_SCREEN": "1366x768@100"}):
            win = self.open(self.petr)
            win.fetch_server()
            self.idle()
            win.show_page("locks")
            win.fit_min_size()
            self.assertFalse(win.scrolling)
            w, h = win.root.minsize()
            self.assertLessEqual(w, 1366)
            self.assertLessEqual(h, int(768 * 0.92))
            win.root.geometry(f"{w}x{h}")
            for _ in range(10):
                win.root.update()
            self.assertEqual(find_clipped_widgets(win.root), [])


if __name__ == "__main__":
    unittest.main()
