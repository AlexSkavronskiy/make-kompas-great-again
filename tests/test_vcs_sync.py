"""Сервер и ветки проекта (A11, `mkga/vcs/sync.py`): «сервер» это голый репозиторий в папке, сети нет.

Проверяется: отправка и получение, перемотка, расхождение, отказ без `--force`, конфликт двоичной детали и выбор
версий, отмена слияния, получение проекта с сайта, ветки; всё, что меняет файлы, идёт через сессию отката. Отдельно:
git по HTTP с входом по токену через помощника `mkga vcs credential get`, токен не утекает в `.git/config`,
аргументы и окружение процессов.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mkga.core.safe_io import BackupStore
from mkga.vcs import sync as sync_mod
from mkga.vcs.credentials import TEST_FILE_ENV, Account, FileCredentialStore, Secret
from mkga.vcs.git import VcsError, find_git, run_git
from mkga.vcs.repo import Repo
from mkga.vcs.sync import (BOTH, CONFLICTS, FAST_FORWARD, MERGED, MINE, NO_REMOTE_BRANCH, THEIRS, UP_TO_DATE,
                           DirtyError, OpenFilesError, RejectedError, Sync)

GIT = find_git()
requires_git = unittest.skipIf(GIT is None, "git не установлен: тесты сервера пропущены")


class SyncCase(unittest.TestCase):
    """Сервер (голый репозиторий) и рабочая папка A с первой фиксацией, отправленной на сервер."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text("[user]\n\tname = Тест\n\temail = test@example.org\n", encoding="utf-8")
        self.cred_file = self.tmp / "credentials.json"
        env = mock.patch.dict(os.environ, {"MKGA_HOME": str(self.tmp / "home"), "GIT_CONFIG_GLOBAL": str(gitconfig),
                                           "GIT_CONFIG_NOSYSTEM": "1", TEST_FILE_ENV: str(self.cred_file)})
        env.start()
        self.addCleanup(env.stop)
        self.trashed: list[Path] = []
        self.store = BackupStore(self.tmp / "store", trash=self._trash)
        self.server = self.tmp / "server.git"
        run_git(self.tmp, "init", "--bare", "-b", "main", str(self.server), git=GIT)
        self.a = self.project("A")
        self.write(self.a, "Втулка.m3d", b"\x00PART v1")
        self.write(self.a, "Шайба.m3d", b"\x00WASHER v1")
        self.a.commit("Первая версия")
        self.sa = Sync(self.a)
        self.sa.set_remote(str(self.server))
        self.sa.push()

    def _trash(self, path: Path) -> None:
        self.trashed.append(path)
        shutil.move(str(path), str(self.tmp / f"trash-{len(self.trashed)}"))

    def project(self, name: str) -> Repo:
        return Repo(self.tmp / name, git=GIT).init(store=self.store)

    @staticmethod
    def write(repo: Repo, rel: str, data: bytes) -> Path:
        path = repo.folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def summary(self, repo: Repo, rel: str, volume: float) -> None:
        self.write(repo, f".mkga/summaries/{rel}.json",
                   json.dumps({"volume_mm3": volume, "mass_g": volume / 100}).encode("utf-8"))

    def clone_b(self) -> Repo:
        repo = Sync.clone(str(self.server), self.tmp / "B", git=GIT)
        repo.init(store=self.store)
        return repo


@requires_git
class RemoteTests(SyncCase):
    def test_remote_url_with_token_is_refused(self):
        for url in ("https://x:SECRET@github.com/a/b.git", "https://user@gitlab.com/a/b", "git@github.com:a/b.git",
                    "http://github.com/a/b", "https://github.com/onlyowner", "-c x=y"):
            with self.subTest(url=url):
                with self.assertRaises(VcsError):
                    self.sa.set_remote(url)
        self.assertEqual(self.sa.remote_url(), str(self.server))
        self.assertEqual(self.sa.set_remote("https://github.com/owner/Проект"), "https://github.com/owner/Проект.git")
        self.assertNotIn("SECRET", (self.a.folder / ".git" / "config").read_text(encoding="utf-8"))

    def test_first_push_sets_upstream_and_state(self):
        state = self.sa.state()
        self.assertEqual((state.branch, state.upstream, state.ahead, state.behind), ("main", "origin/main", 0, 0))
        self.assertEqual(state.text(), "синхронно с сервером")
        self.write(self.a, "Ось.m3d", b"AXIS")
        self.a.commit("Ось")
        self.assertEqual(self.sa.state().text(), "↑1")
        self.sa.push()
        self.assertEqual(self.sa.ahead_behind(), (0, 0))

    def test_state_without_remote(self):
        repo = self.project("C")
        st = Sync(repo).state()
        self.assertFalse(st.connected)
        self.assertEqual(st.text(), "сервер не подключён")
        with self.assertRaises(VcsError):
            Sync(repo).push()

    def test_clone_gets_files_and_refuses_non_empty_folder(self):
        b = self.clone_b()
        self.assertEqual((b.folder / "Втулка.m3d").read_bytes(), b"\x00PART v1")
        self.assertEqual(Sync(b).state().upstream, "origin/main")
        busy = self.tmp / "busy"
        busy.mkdir()
        (busy / "моё.txt").write_text("не трогать", encoding="utf-8")
        with self.assertRaises(VcsError):
            Sync.clone(str(self.server), busy, git=GIT)
        self.assertEqual(sorted(p.name for p in busy.iterdir()), ["моё.txt"])

    def test_pull_fast_forward_goes_through_undoable_session(self):
        b = self.clone_b()
        self.write(self.a, "Втулка.m3d", b"\x00PART v2")
        self.write(self.a, "Ось.m3d", b"AXIS")
        (self.a.folder / "Шайба.m3d").unlink()
        self.a.commit("v2")
        self.sa.push()
        sb = Sync(b)
        result = sb.pull(self.store, is_open=lambda p: False)
        self.assertEqual(result.kind, FAST_FORWARD)
        self.assertEqual(result.files, sorted(["Ось.m3d", "Втулка.m3d", "Шайба.m3d"]))
        self.assertEqual((b.folder / "Втулка.m3d").read_bytes(), b"\x00PART v2")
        self.assertFalse((b.folder / "Шайба.m3d").exists())
        session = self.store.sessions()[0]
        self.assertEqual((session.id, session.mod_id), (result.session_id, "versions"))
        self.assertTrue(self.store.undo(session.id).ok)            # отмена из хаба возвращает файлы
        self.assertEqual((b.folder / "Втулка.m3d").read_bytes(), b"\x00PART v1")
        self.assertEqual((b.folder / "Шайба.m3d").read_bytes(), b"\x00WASHER v1")
        self.assertFalse((b.folder / "Ось.m3d").exists())
        with self.assertRaises(DirtyError):         # история git осталась новой: отменённое видно как изменения
            sb.pull(self.store)
        run_git(b.folder, "reset", "-q", "--hard", git=GIT)        # тест сам возвращает папку к фиксации
        (b.folder / "Шайба.m3d").unlink()                           # возвращённый отменой файл стал новым
        self.assertEqual(sb.pull(self.store).kind, UP_TO_DATE)

    def test_pull_refuses_dirty_folder_and_open_files(self):
        b = self.clone_b()
        self.write(self.a, "Втулка.m3d", b"\x00PART v2")
        self.a.commit("v2")
        self.sa.push()
        sb = Sync(b)
        self.write(b, "Втулка.m3d", b"\x00LOCAL")
        with self.assertRaises(DirtyError) as err:
            sb.pull(self.store)
        self.assertEqual((err.exception.files, err.exception.project), (["Втулка.m3d"], True))
        self.assertEqual((b.folder / "Втулка.m3d").read_bytes(), b"\x00LOCAL")
        run_git(b.folder, "checkout", "--", "Втулка.m3d", git=GIT)   # тест сам убирает правку
        opened = []
        with self.assertRaises(OpenFilesError) as err:
            sb.pull(self.store, is_open=lambda p: opened.append(p.name) or p.name == "Втулка.m3d")
        self.assertEqual(err.exception.files, ["Втулка.m3d"])
        self.assertEqual((b.folder / "Втулка.m3d").read_bytes(), b"\x00PART v1")
        self.assertEqual([x for x in self.store.sessions() if x.mod_id == "versions"], [])

    def test_diverged_push_is_rejected_then_pull_merges(self):
        b = self.clone_b()
        sb = Sync(b)
        self.write(self.a, "Втулка.m3d", b"\x00PART A")
        self.a.commit("A: втулка")
        self.sa.push()
        self.write(b, "Шайба.m3d", b"\x00WASHER B")
        b.commit("B: шайба")
        with self.assertRaises(RejectedError):
            sb.push()
        result = sb.pull(self.store, is_open=lambda p: False)
        self.assertEqual(result.kind, MERGED)
        self.assertEqual((b.folder / "Втулка.m3d").read_bytes(), b"\x00PART A")
        self.assertEqual((b.folder / "Шайба.m3d").read_bytes(), b"\x00WASHER B")
        sb.push()
        self.assertEqual(sb.ahead_behind(), (0, 0))

    def test_pull_without_remote_branch(self):
        repo = self.project("C")
        self.write(repo, "Ось.m3d", b"AXIS")
        repo.commit("Ось")
        empty = self.tmp / "empty.git"
        run_git(self.tmp, "init", "--bare", "-b", "main", str(empty), git=GIT)
        s = Sync(repo)
        s.set_remote(str(empty))
        self.assertEqual(s.pull(self.store).kind, NO_REMOTE_BRANCH)

    def test_failed_operation_rolls_back_session(self):
        path = self.write(self.a, "Втулка.m3d", b"\x00PART v1")

        def broken():
            path.write_bytes(b"half-written")
            raise VcsError("сбой")

        with self.assertRaises(VcsError):
            self.sa._guarded(self.store, "сбой", ["Втулка.m3d"], broken)
        self.assertEqual(path.read_bytes(), b"\x00PART v1")
        self.assertEqual(self.store.sessions()[0].status, "rolled_back")

    def test_push_warns_about_big_files(self):
        self.write(self.a, "Большая.m3d", b"x" * 2048)
        self.a.commit("большая")
        with mock.patch.object(sync_mod, "FILE_LIMIT", 1024):
            warnings = self.sa.push_warnings()
        self.assertEqual(len(warnings), 1)
        self.assertIn("Большая.m3d", warnings[0])
        self.assertIn("100 МБ", warnings[0])


@requires_git
class ConflictTests(SyncCase):
    def setUp(self):
        super().setUp()
        self.b = self.clone_b()
        self.sb = Sync(self.b)
        self.write(self.a, "Втулка.m3d", b"\x00PART A")
        self.summary(self.a, "Втулка.m3d", 100)
        self.write(self.a, "Ось.m3d", b"AXIS A")
        self.a.commit("A: втулка")
        self.sa.push()
        self.write(self.b, "Втулка.m3d", b"\x00PART B")
        self.summary(self.b, "Втулка.m3d", 200)
        self.b.commit("B: втулка")

    def pull_conflict(self):
        result = self.sb.pull(self.store, is_open=lambda p: False)
        self.assertEqual(result.kind, CONFLICTS)
        self.assertEqual(result.conflicts, [".mkga/summaries/Втулка.m3d.json", "Втулка.m3d"])
        self.assertTrue(self.sb.merging())
        items = self.sb.conflict_items()
        self.assertEqual([(i.path, i.mine, i.theirs, i.choices) for i in items],
                         [("Втулка.m3d", True, True, (MINE, THEIRS, BOTH))])
        self.assertEqual(self.sb.theirs_label(), "с сервера")
        self.assertEqual((self.b.folder / "Ось.m3d").read_bytes(), b"AXIS A")   # без конфликта: уже пришло
        return result

    def test_keep_both_writes_copy_with_suffix_and_commits_merge(self):
        self.pull_conflict()
        self.assertEqual(self.sb.both_name("Втулка.m3d"), "Втулка (с сервера).m3d")
        commit = self.sb.resolve_conflicts({"Втулка.m3d": BOTH}, self.store, is_open=lambda p: False)
        self.assertFalse(self.sb.merging())
        self.assertEqual((self.b.folder / "Втулка.m3d").read_bytes(), b"\x00PART B")
        self.assertEqual((self.b.folder / "Втулка (с сервера).m3d").read_bytes(), b"\x00PART A")
        copy_summary = json.loads((self.b.folder / ".mkga/summaries/Втулка (с сервера).m3d.json").read_text("utf-8"))
        self.assertEqual(copy_summary["volume_mm3"], 100)
        mine_summary = json.loads((self.b.folder / ".mkga/summaries/Втулка.m3d.json").read_text("utf-8"))
        self.assertEqual(mine_summary["volume_mm3"], 200)
        self.assertEqual(self.b.log(limit=1)[0].id, commit)
        self.assertIn("обе: 1", self.b.log(limit=1)[0].message)
        self.assertFalse(self.b.status())
        self.sb.push()

    def test_take_theirs_replaces_mine_through_session(self):
        self.pull_conflict()
        self.sb.resolve_conflicts({"Втулка.m3d": THEIRS}, self.store)
        self.assertEqual((self.b.folder / "Втулка.m3d").read_bytes(), b"\x00PART A")
        session = self.store.sessions()[0]
        self.assertIn("Конфликт", session.title)
        self.assertIn(str((self.b.folder / "Втулка.m3d").resolve()), [op.path for op in session.operations])
        summary = json.loads((self.b.folder / ".mkga/summaries/Втулка.m3d.json").read_text("utf-8"))
        self.assertEqual(summary["volume_mm3"], 100)

    def test_every_file_needs_a_choice(self):
        self.pull_conflict()
        with self.assertRaises(VcsError):
            self.sb.resolve_conflicts({}, self.store)
        with self.assertRaises(VcsError):
            self.sb.resolve_conflicts({"Ось.m3d": MINE, "Втулка.m3d": MINE}, self.store)
        self.assertTrue(self.sb.merging())

    def test_resolve_refused_for_open_file(self):
        self.pull_conflict()
        with self.assertRaises(OpenFilesError):
            self.sb.resolve_conflicts({"Втулка.m3d": THEIRS}, self.store, is_open=lambda p: True)
        self.assertTrue(self.sb.merging())

    def test_abort_merge_restores_files(self):
        self.pull_conflict()
        session_id = self.sb.abort_merge(self.store)
        self.assertIsNotNone(session_id)
        self.assertFalse(self.sb.merging())
        self.assertEqual((self.b.folder / "Втулка.m3d").read_bytes(), b"\x00PART B")
        self.assertFalse((self.b.folder / "Ось.m3d").exists())
        self.assertFalse(self.b.status())


@requires_git
class BranchTests(SyncCase):
    def test_create_switch_merge_delete(self):
        sa = self.sa
        self.assertEqual(sa.create_branch("эскиз-2"), "эскиз-2")
        self.write(self.a, "Втулка.m3d", b"\x00PART branch")
        self.a.commit("в ветке")
        result = sa.switch_branch("main", self.store, is_open=lambda p: False)
        self.assertEqual(result.files, ["Втулка.m3d"])
        self.assertEqual((self.a.folder / "Втулка.m3d").read_bytes(), b"\x00PART v1")
        self.assertTrue(self.store.sessions()[0].title.startswith("Перейти в ветку main"))
        names = {b.name: b for b in sa.branches()}
        self.assertTrue(names["main"].current)
        self.assertFalse(names["эскиз-2"].merged)
        with self.assertRaises(VcsError):
            sa.delete_branch("эскиз-2")                    # не слита: удалять нельзя
        merged = sa.merge_branch("эскиз-2", self.store, is_open=lambda p: False)
        self.assertEqual(merged.kind, FAST_FORWARD)
        self.assertEqual((self.a.folder / "Втулка.m3d").read_bytes(), b"\x00PART branch")
        sa.delete_branch("эскиз-2")
        self.assertEqual([b.name for b in sa.branches()], ["main"])

    def test_invalid_names_and_current_branch(self):
        for name in ("", "-x", "a b", "a..b", "a:b"):
            with self.subTest(name=name), self.assertRaises(VcsError):
                self.sa.create_branch(name)
        with self.assertRaises(VcsError):
            self.sa.delete_branch("main")
        with self.assertRaises(VcsError):
            self.sa.merge_branch("main", self.store)

    def test_server_branch_is_listed_and_switch_tracks_it(self):
        b = self.clone_b()
        sb = Sync(b)
        sb.create_branch("с-сервера")
        self.write(b, "Ось.m3d", b"AXIS")
        b.commit("ось")
        sb.push()
        self.sa.fetch()
        listed = {br.name: br for br in self.sa.branches()}
        self.assertTrue(listed["с-сервера"].remote_only)
        self.sa.switch_branch("с-сервера", self.store, is_open=lambda p: False)
        self.assertEqual(self.sa.branch(), "с-сервера")
        self.assertEqual(self.sa.upstream(), "origin/с-сервера")
        self.assertEqual((self.a.folder / "Ось.m3d").read_bytes(), b"AXIS")
        self.sa.switch_branch("main", self.store)
        sb.switch_branch("main", self.store)
        sb.delete_remote_branch("с-сервера")
        self.sa.fetch()
        self.assertNotIn("с-сервера", [br.name for br in self.sa.branches() if br.remote_only])

    def test_switch_refuses_dirty(self):
        self.sa.create_branch("b2")
        self.write(self.a, "Ось.m3d", b"AXIS")
        with self.assertRaises(DirtyError):
            self.sa.switch_branch("main", self.store)
        self.assertEqual(self.sa.branch(), "b2")


@requires_git
class TokenOverHttpTests(SyncCase):
    """git по HTTP с входом: токен приходит от помощника и нигде не оседает."""

    TOKEN = "ghp_TESTTOKEN_0123456789abcdef"

    def setUp(self):
        super().setUp()
        from tests.fake_servers import GitHttpServer
        root = self.tmp / "http-root"
        root.mkdir()
        run_git(root, "init", "--bare", "-b", "main", str(root / "owner" / "proj.git"), git=GIT)
        self.http = GitHttpServer(root, self.TOKEN, GIT)
        self.addCleanup(self.http.close)
        self.url = f"{self.http.url}/owner/proj.git"

    def login(self):
        FileCredentialStore(self.cred_file).save(
            Account(kind="github", host=self.http.host, login="tester", web_url=self.http.url), Secret(self.TOKEN))

    def test_push_without_login_fails_with_clear_text(self):
        self.sa.set_remote(self.url)
        with self.assertRaises(VcsError) as err:
            self.sa.push(set_upstream=True)
        self.assertIn("не принял вход", str(err.exception))

    def test_push_and_clone_with_token_from_helper_and_no_leaks(self):
        self.login()
        self.sa.set_remote(self.url)
        calls: list[tuple] = []
        real_popen = subprocess.Popen

        def spy(argv, *a, **kw):
            calls.append((list(argv), dict(kw.get("env") or {})))
            return real_popen(argv, *a, **kw)

        lines: list[str] = []
        with mock.patch("subprocess.Popen", spy):
            self.sa.push(set_upstream=True, on_line=lines.append)
            b = Sync.clone(self.url, self.tmp / "B", git=GIT)
        self.assertIn("tester", self.http.auth_seen)
        self.assertEqual((b.folder / "Втулка.m3d").read_bytes(), b"\x00PART v1")
        for argv, env in calls:
            self.assertNotIn(self.TOKEN, " ".join(argv))
            self.assertNotIn(self.TOKEN, " ".join(f"{k}={v}" for k, v in env.items()))
        for folder in (self.a.folder, b.folder):
            config = (folder / ".git" / "config").read_text(encoding="utf-8")
            self.assertNotIn(self.TOKEN, config)
            self.assertIn(self.url, config)
        self.assertNotIn(self.TOKEN, "\n".join(lines))
        for path in (self.tmp / "store").rglob("*") if (self.tmp / "store").exists() else []:
            if path.is_file():
                self.assertNotIn(self.TOKEN.encode(), path.read_bytes())

    def test_helper_answers_only_for_logged_in_host(self):
        self.login()
        env = {**os.environ, **sync_mod.helper_env()}
        cmd = sync_mod.helper_command()
        self.assertTrue(cmd.startswith('!"'))
        argv = [os.sys.executable, "-m", "mkga", "vcs", "credential", "get"]
        out = subprocess.run(argv, input=f"protocol=http\nhost={self.http.host}\n\n", capture_output=True,
                             text=True, encoding="utf-8", env=env, check=True).stdout
        self.assertIn(f"password={self.TOKEN}", out)
        self.assertIn("username=tester", out)
        other = subprocess.run(argv, input="protocol=https\nhost=evil.example\n\n", capture_output=True, text=True,
                               encoding="utf-8", env=env, check=True).stdout
        self.assertEqual(other.strip(), "")
        plain = subprocess.run(argv, input="protocol=http\nhost=github.com\n\n", capture_output=True, text=True,
                               encoding="utf-8", env=env, check=True).stdout
        self.assertEqual(plain.strip(), "")                          # обычный http не получает токен
        erase = subprocess.run([*argv[:-1], "erase"], input=f"protocol=http\nhost={self.http.host}\n\n",
                               capture_output=True, text=True, encoding="utf-8", env=env, check=True)
        self.assertEqual(erase.stdout, "")
        self.assertIsNotNone(FileCredentialStore(self.cred_file).load(self.http.host))   # git не стирает вход


if __name__ == "__main__":
    unittest.main()
