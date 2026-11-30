"""Тесты контроля версий (задача A06): настоящий git во временной папке, MinGit с подставного сервера.

Настоящая корзина Windows и настоящий конфиг git разработчика не трогаются: `MKGA_HOME` смотрит во временную
папку (хранилище откатов и MinGit), `GIT_CONFIG_GLOBAL` на пустой файл, `GIT_CONFIG_NOSYSTEM=1`. Корзина
подменена, поэтому на Linux тесты тоже идут. Без git тесты репозитория пропускаются, а не падают.
"""

import argparse
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from mkga.core.safe_io import BackupStore
from mkga.vcs import cli as vcs_cli
from mkga.vcs.git import (
    VcsError, download_prompt, ensure_git, find_git, git_candidates, git_install_dir, git_version, load_pin,
    run_git,
)
from mkga.vcs.repo import Repo, _parse_log, _parse_name_status, _parse_status

GIT = shutil.which("git")
requires_git = unittest.skipIf(GIT is None, "git не установлен: тесты репозитория пропущены")


def make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


class _QuietHandler(SimpleHTTPRequestHandler):
    """Подставной сервер: считает запросы, чтобы проверить «без согласия ничего не скачивается»."""

    def log_message(self, *args):  # noqa: A003 (подавляем вывод в stderr)
        pass

    def do_GET(self):
        self.server.requests = getattr(self.server, "requests", 0) + 1
        return super().do_GET()


class _TmpCase(unittest.TestCase):
    """Временная папка, изолированное окружение MKGA и git, подставная корзина."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.gitconfig = self.tmp / "gitconfig"
        self.gitconfig.write_text("", encoding="utf-8")
        self._env = mock.patch.dict(os.environ, {
            "MKGA_HOME": str(self.home),
            "GIT_CONFIG_GLOBAL": str(self.gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
        })
        self._env.start()
        self.addCleanup(self._env.stop)
        self.addCleanup(self._tmp.cleanup)
        self.recycle = self.tmp / "recycle"
        self.recycle.mkdir()
        self.trashed: list[Path] = []

    def fake_trash(self, path: Path) -> None:
        self.trashed.append(path)
        shutil.move(str(path), str(self.recycle / path.name))

    def store(self) -> BackupStore:
        return BackupStore(self.tmp / "store", trash=self.fake_trash)

    def write(self, base: Path, rel: str, data: bytes) -> Path:
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


@requires_git
class RepoTests(_TmpCase):
    def setUp(self):
        super().setUp()
        self.project = self.tmp / "проект деталей"
        self.repo = Repo(self.project).init()

    def git(self, *args) -> str:
        return run_git(self.project, *args, git=GIT).decode("utf-8", "replace")

    # --- init -------------------------------------------------------------------------
    def test_init_creates_repository_layout(self):
        self.assertTrue(self.repo.is_repo())
        self.assertTrue(self.repo.init_report.created)
        self.assertEqual(self.repo.init_report.branch, "main")
        attrs = (self.project / ".gitattributes").read_text(encoding="utf-8").splitlines()
        for line in ("*.m3d binary", "*.a3d binary", "*.cdw binary", "*.frw binary", "*.spw binary"):
            self.assertIn(line, attrs)
        cfg = json.loads((self.project / ".mkga" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["schema"], 1)
        self.assertEqual(cfg["include"], ["*.m3d", "*.a3d", "*.cdw", "*.frw", "*.spw", "*.mkga.json"])
        self.assertEqual(cfg["exclude"], ["~$*", "*.bak"])
        self.assertTrue((self.project / ".mkga" / "summaries").is_dir())
        exclude = (self.project / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        self.assertIn("~$*", exclude.splitlines())
        self.assertIn("*.bak", exclude.splitlines())
        self.assertEqual(self.git("config", "--local", "--get", "user.name").strip(), "MKGA")
        self.assertEqual(self.git("config", "--local", "--get", "user.email").strip(), "mkga@localhost")

    def test_init_twice_does_not_break_repository(self):
        attrs_before = (self.project / ".gitattributes").read_bytes()
        cfg_before = (self.project / ".mkga" / "config.json").read_bytes()
        exclude_before = (self.project / ".git" / "info" / "exclude").read_bytes()
        again = Repo(self.project).init()
        self.assertFalse(again.init_report.created)
        self.assertEqual(again.init_report.branch, "main")
        self.assertEqual(again.init_report.gitattributes_added, [])
        self.assertEqual((self.project / ".gitattributes").read_bytes(), attrs_before)
        self.assertEqual((self.project / ".mkga" / "config.json").read_bytes(), cfg_before)
        self.assertEqual((self.project / ".git" / "info" / "exclude").read_bytes(), exclude_before)
        self.assertEqual((self.project / ".gitattributes").read_text(encoding="utf-8").count("*.m3d binary"), 1)

    def test_existing_repository_and_global_author_untouched(self):
        folder = self.tmp / "чужой репозиторий"
        folder.mkdir()
        run_git(folder, "init", "-b", "trunk", git=GIT)
        self.gitconfig.write_text("[user]\n\tname = Пользователь\n\temail = user@example.org\n", encoding="utf-8")
        self.write(folder, "Чертеж.m3d", "деталь".encode("utf-8"))
        run_git(folder, "add", "Чертеж.m3d", git=GIT)
        run_git(folder, "commit", "-m", "пользовательская фиксация", git=GIT)
        head_before = run_git(folder, "rev-parse", "HEAD", git=GIT)

        repo = Repo(folder).init()
        self.assertFalse(repo.init_report.created)
        self.assertEqual(repo.init_report.branch, "trunk")           # ветка не подменяется
        self.assertFalse(repo.init_report.local_author)             # глобальный автор не подменяется
        self.assertEqual(run_git(folder, "rev-parse", "HEAD", git=GIT), head_before)  # init не коммитит
        with self.assertRaises(VcsError):
            run_git(folder, "config", "--local", "--get", "user.name", git=GIT)
        author = run_git(folder, "log", "-1", "--format=%an", git=GIT).decode("utf-8").strip()
        self.assertEqual(author, "Пользователь")

    # --- status и commit --------------------------------------------------------------
    def test_status_new_modified_deleted(self):
        self.write(self.project, "Втулка 20.m3d", b"v1")
        self.write(self.project, "Ось.m3d", b"o1")
        self.write(self.project, "старое.m3d", b"s1")
        self.repo.commit("исходные")
        self.assertFalse(self.repo.status())

        self.write(self.project, "Новая деталь.m3d", b"n1")
        self.write(self.project, "Ось.m3d", b"o2")
        (self.project / "старое.m3d").unlink()

        status = self.repo.status()
        self.assertEqual(status.new, ["Новая деталь.m3d"])
        self.assertEqual(status.modified, ["Ось.m3d"])
        self.assertEqual(status.deleted, ["старое.m3d"])
        self.assertEqual(status.paths, ["Новая деталь.m3d", "Ось.m3d", "старое.m3d"])

    def test_commit_requires_message_and_rejects_empty_changes(self):
        with self.assertRaises(VcsError):
            self.repo.commit("   ")
        with self.assertRaises(VcsError) as ctx:
            self.repo.commit("пусто")
        self.assertIn("нечего фиксировать", str(ctx.exception))

    def test_commit_does_not_take_file_user_staged(self):
        self.write(self.project, "notes.txt", "заметки".encode("utf-8"))
        run_git(self.project, "add", "notes.txt", git=GIT)          # пользователь сам готовит файл к коммиту
        self.write(self.project, "Втулка.m3d", b"v1")
        commit_id = self.repo.commit("только деталь")
        files = self.repo.show(commit_id)["files"]
        self.assertIn("Втулка.m3d", files)
        self.assertNotIn("notes.txt", files)
        self.assertIn("A  notes.txt", self.git("status", "--porcelain"))  # осталось в индексе пользователя

    def test_summarizer_writes_summary_into_same_commit(self):
        self.write(self.project, "Втулка.m3d", b"v1")
        commit_id = self.repo.commit("со сводкой", summarizer=lambda path: {"schema": 1, "file": path.name,
                                                                          "mass_g": 12.5})
        summary = self.project / ".mkga" / "summaries" / "Втулка.m3d.json"
        self.assertTrue(summary.is_file())
        self.assertEqual(json.loads(summary.read_text(encoding="utf-8"))["mass_g"], 12.5)
        data = self.repo.show(commit_id)
        self.assertIn(".mkga/summaries/Втулка.m3d.json", data["files"])
        self.assertEqual(data["summaries"], [".mkga/summaries/Втулка.m3d.json"])
        self.assertFalse(self.repo.status())

    def test_commit_of_untracked_service_dir_after_init(self):
        self.write(self.project, "Ось.m3d", b"o1")
        commit_id = self.repo.commit("первая")
        files = self.repo.show(commit_id)["files"]
        self.assertIn(".mkga/config.json", files)      # служебные файлы репозитория тоже в коммите
        self.assertIn("Ось.m3d", files)

    # --- история, различия, возврат ---------------------------------------------------
    def test_roundtrip_commit_restore_and_undo(self):
        part = self.write(self.project, "Втулка 20.m3d", "версия 1".encode("utf-8"))
        first = self.repo.commit("первая версия")
        self.assertEqual(len(first), 40)
        part.write_bytes("версия 2".encode("utf-8"))
        second = self.repo.commit("вторая версия")
        self.assertNotEqual(first, second)
        self.assertFalse(self.repo.status())

        store = self.store()
        with store.begin("vcs", "вернуть Втулка 20.m3d") as session:
            self.repo.restore("Втулка 20.m3d", first, session=session)
            session_id = session.info.id
        self.assertEqual(part.read_bytes(), "версия 1".encode("utf-8"))
        self.assertEqual(self.repo.file_bytes(second, "Втулка 20.m3d"), "версия 2".encode("utf-8"))

        report = store.undo(session_id)                 # прежнее содержимое вернулось из журнала
        self.assertTrue(report.ok)
        self.assertEqual(part.read_bytes(), "версия 2".encode("utf-8"))

    def test_restore_requires_session(self):
        self.write(self.project, "Ось.m3d", b"o1")
        self.repo.commit("первая")
        with self.assertRaises(VcsError) as ctx:
            self.repo.restore("Ось.m3d", "HEAD")
        self.assertIn("сессию отката", str(ctx.exception))

    def test_log_show_diff(self):
        self.write(self.project, "Втулка.m3d", b"v1")
        first = self.repo.commit("первая версия")
        self.write(self.project, "Ось.m3d", b"o1")
        self.write(self.project, "Втулка.m3d", b"v2")
        second = self.repo.commit("вторая версия")

        entries = self.repo.log()
        self.assertEqual([e.id for e in entries], [second, first])
        self.assertEqual(entries[0].message, "вторая версия")
        self.assertEqual(entries[0].short, second[:7])
        self.assertEqual(entries[0].author, "MKGA")
        self.assertIn("Ось.m3d", entries[0].files)
        self.assertIn("Втулка.m3d", entries[0].files)
        self.assertEqual(len(self.repo.log(limit=1)), 1)
        self.assertEqual([e.id for e in self.repo.log("Втулка.m3d")], [second, first])
        self.assertEqual([e.id for e in self.repo.log("Ось.m3d")], [second])

        shown = self.repo.show(first)
        self.assertEqual(shown["id"], first)
        self.assertEqual(shown["message"], "первая версия")
        self.assertIn("Втулка.m3d", shown["files"])

        changes = self.repo.diff(first, second)
        self.assertEqual({c["path"]: c["status"] for c in changes}["Ось.m3d"], "new")
        self.assertEqual({c["path"]: c["status"] for c in changes}["Втулка.m3d"], "modified")
        self.assertEqual(self.repo.diff(first, first), [])

    def test_log_on_empty_repository(self):
        self.assertEqual(self.repo.log(), [])
        self.assertFalse(self.repo.status())

    def test_snapshot_before_only_in_project(self):
        self.assertIsNone(self.repo.snapshot_before("нет изменений"))
        self.write(self.project, "Ось.m3d", b"o1")
        commit_id = self.repo.snapshot_before("создать деталь ИИ")
        self.assertEqual(len(commit_id), 40)
        self.assertEqual(self.repo.log(limit=1)[0].message, "до: создать деталь ИИ")

        plain = self.tmp / "обычный репозиторий"
        plain.mkdir()
        run_git(plain, "init", "-b", "main", git=GIT)
        self.assertIsNone(Repo(plain).snapshot_before("действие"))   # нет .mkga/config.json

    def test_index_lock_gives_clear_error(self):
        self.write(self.project, "Ось.m3d", b"o1")
        lock = self.project / ".git" / "index.lock"
        lock.write_bytes(b"")
        with self.assertRaises(VcsError) as ctx:
            self.repo.commit("не пройдёт")
        text = str(ctx.exception)
        self.assertIn("index.lock", text)
        self.assertIn("занят", text)
        lock.unlink()
        self.repo.commit("после снятия замка")   # репозиторий не сломан
        self.assertIn(".mkga/config.json", self.repo.show("HEAD")["files"])

    # --- пути -------------------------------------------------------------------------
    def test_checked_path(self):
        repo = self.repo
        self.assertEqual(repo.checked_path("sub dir/Втулка.m3d"), "sub dir/Втулка.m3d")
        self.assertEqual(repo.checked_path("./sub/./a.m3d"), "sub/a.m3d")
        self.assertEqual(repo.checked_path("sub\\a.m3d"), "sub/a.m3d")
        self.assertEqual(repo.checked_path(self.project / "sub" / "a.m3d"), "sub/a.m3d")
        for bad in ("../вне.m3d", "sub/../../вне.m3d", "-опасный.m3d", "C:/вне.m3d", ""):
            with self.assertRaises(VcsError):
                repo.checked_path(bad)
        with self.assertRaises(VcsError):
            repo.checked_path(self.tmp / "вне.m3d")

    def test_repository_opens_with_plain_git(self):
        self.write(self.project, "Втулка.m3d", b"v1")
        self.repo.commit("первая версия")
        log = subprocess.run([GIT, "log", "--oneline"], cwd=self.project, capture_output=True, shell=False)
        self.assertEqual(log.returncode, 0, log.stderr.decode("utf-8", "replace"))
        self.assertIn("первая версия", log.stdout.decode("utf-8"))
        status = subprocess.run([GIT, "status"], cwd=self.project, capture_output=True, shell=False)
        self.assertEqual(status.returncode, 0, status.stderr.decode("utf-8", "replace"))

    def test_parts_are_binary_in_gitattributes(self):
        self.write(self.project, "Втулка.m3d", b"\x00\x01" + "бинарные данные".encode("utf-8"))
        self.assertEqual(self.git("check-attr", "binary", "Втулка.m3d").strip(),
                         "Втулка.m3d: binary: set")


class ParseTests(unittest.TestCase):
    """Разбор вывода git без запуска git (юнит-тесты, критерий A06)."""

    def test_parse_status_porcelain(self):
        data = (b"?? new.m3d\0 M old.m3d\0 D gone.m3d\0A  added.m3d\0"
                b"R  newname.m3d\0oldname.m3d\0")
        self.assertEqual(_parse_status(data), [
            ("new", "new.m3d"), ("modified", "old.m3d"), ("deleted", "gone.m3d"),
            ("new", "added.m3d"), ("modified", "newname.m3d"),
        ])
        self.assertEqual(_parse_status(b""), [])

    def test_parse_name_status(self):
        data = b"M\0a.m3d\0A\0b.m3d\0D\0c.m3d\0R100\0old.m3d\0new.m3d\0"
        self.assertEqual(_parse_name_status(data), [
            ("modified", "a.m3d"), ("new", "b.m3d"), ("deleted", "c.m3d"), ("modified", "new.m3d"),
        ])
        self.assertEqual(_parse_name_status(b""), [])

    def test_parse_log(self):
        data = ("H1\x1fh1\x1fАвтор\x1f2026-12-01T00:00:00+03:00\x1fПервая\x1e\0\n"
                "a.m3d\0sub/б.m3d\0"
                "H2\x1fh2\x1fАвтор\x1f2026-12-01T00:01:00+03:00\x1fВторая\x1e\0").encode("utf-8")
        entries = _parse_log(data)
        self.assertEqual([e.id for e in entries], ["H1", "H2"])
        self.assertEqual(entries[0].files, ["a.m3d", "sub/б.m3d"])
        self.assertEqual(entries[0].message, "Первая")
        self.assertEqual(entries[1].files, [])
        self.assertEqual(_parse_log(b""), [])


class FindGitTests(_TmpCase):
    def test_candidates_order(self):
        candidates = git_candidates(env={"MKGA_HOME": str(self.home)}, which=lambda name: "/usr/bin/git")
        self.assertEqual(candidates[0], self.home / "git" / "cmd" / "git.exe")
        self.assertEqual(candidates[1], Path("/usr/bin/git"))
        self.assertIn(Path(r"C:\Program Files\Git\cmd\git.exe"), candidates)
        self.assertEqual(candidates[-1], self.home / "Programs" / "Git" / "cmd" / "git.exe")

    def test_find_git_uses_installed_minigit_first(self):
        exe = self.write(self.home / "git" / "cmd", "git.exe", b"fake")
        self.assertEqual(find_git(which=lambda name: "/usr/bin/git"), exe)

    def test_find_git_uses_path(self):
        exe = self.write(self.tmp / "bin", "git", b"fake")
        env = {"MKGA_HOME": str(self.tmp / "пусто")}
        self.assertEqual(find_git(env=env, which=lambda name: str(exe)), exe)

    def test_find_git_returns_none(self):
        # Ни одного кандидата нет: на Windows с Git for Windows «C:\Program Files\Git» существует, поэтому
        # проверку существования подменяем (тест про порядок и пустой результат, а не про эту машину).
        with mock.patch("mkga.vcs.git.Path.is_file", return_value=False):
            self.assertIsNone(find_git(env={"MKGA_HOME": str(self.tmp / "пусто")}, which=lambda name: None))

    @requires_git
    def test_git_version(self):
        self.assertRegex(git_version(GIT), r"^\d+\.\d+")


class CliTests(_TmpCase):
    """Командная строка `python -m mkga vcs ...` (разбор аргументов и коды выхода)."""

    def setUp(self):
        super().setUp()
        self.project = self.tmp / "детали"
        self.parser = argparse.ArgumentParser(prog="mkga")
        sub = self.parser.add_subparsers(dest="cmd", required=True)
        vcs_cli.register(sub)

    def run_cli(self, *argv) -> tuple[int, str]:
        args = self.parser.parse_args(["vcs", *argv])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = args.func(args)
        return code, buf.getvalue()

    def test_bare_vcs_prints_hint(self):
        code, text = self.run_cli()
        self.assertEqual(code, 2)
        self.assertIn("Укажите действие", text)

    @requires_git
    def test_full_flow(self):
        code, text = self.run_cli("init", str(self.project))
        self.assertEqual(code, 0, text)
        self.assertIn("создан", text)
        self.assertIn(".gitattributes", text)

        self.write(self.project, "Втулка 20.m3d", b"v1")
        code, text = self.run_cli("status", str(self.project))
        self.assertEqual(code, 0, text)
        self.assertIn("Втулка 20.m3d", text)

        code, text = self.run_cli("commit", "первая версия", str(self.project))
        self.assertEqual(code, 0, text)
        self.assertIn("Зафиксировано", text)

        code, text = self.run_cli("status", str(self.project))
        self.assertEqual(code, 0, text)
        self.assertIn("Изменений нет", text)

        code, text = self.run_cli("commit", "опять", str(self.project))   # нечего фиксировать
        self.assertEqual(code, 1)
        self.assertIn("нечего фиксировать", text)

        code, text = self.run_cli("log", str(self.project))
        self.assertEqual(code, 0, text)
        self.assertIn("первая версия", text)
        self.assertIn("Втулка 20.m3d", text)

        code, text = self.run_cli("show", "HEAD", str(self.project))
        self.assertEqual(code, 0, text)
        self.assertIn("Втулка 20.m3d", text)

        self.write(self.project, "Втулка 20.m3d", b"v2")
        self.run_cli("commit", "вторая версия", str(self.project))
        code, text = self.run_cli("diff", "HEAD~1", "HEAD", str(self.project))
        self.assertEqual(code, 0, text)
        self.assertIn("изменён", text)
        self.assertIn("Втулка 20.m3d", text)

        code, text = self.run_cli("restore", "Втулка 20.m3d", str(self.project), "--commit", "HEAD~1")
        self.assertEqual(code, 0, text)
        self.assertIn("python -m mkga undo", text)
        self.assertEqual((self.project / "Втулка 20.m3d").read_bytes(), b"v1")
        session_id = text.rsplit("python -m mkga undo ", 1)[1].strip()
        report = BackupStore(self.home / "backups", trash=self.fake_trash).undo(session_id)
        self.assertTrue(report.ok)
        self.assertEqual((self.project / "Втулка 20.m3d").read_bytes(), b"v2")

    def test_init_without_git_is_clear_error(self):
        with mock.patch.object(vcs_cli, "ensure_git", side_effect=VcsError("git нужен")):
            code, text = self.run_cli("init", str(self.project))
        self.assertEqual(code, 1)
        self.assertIn("git нужен", text)

    @requires_git
    def test_git_status_reports_git(self):
        code, text = self.run_cli("git-status")
        self.assertEqual(code, 0, text)
        self.assertIn("Git:", text)

    def test_git_status_without_git(self):
        with mock.patch.object(vcs_cli, "find_git", return_value=None):
            code, text = self.run_cli("git-status")
        self.assertEqual(code, 1)
        self.assertIn("Git не найден", text)
        self.assertIn("MinGit", text)


class EnsureGitTests(_TmpCase):
    """Скачивание MinGit: подставной http-сервер, маленький архив, проверка суммы и zip-slip."""

    def setUp(self):
        super().setUp()
        self.serve = self.tmp / "serve"
        self.serve.mkdir()
        self.work = self.tmp / "work"
        self.target = self.work / "git"

    def start_server(self) -> str:
        handler = partial(_QuietHandler, directory=str(self.serve))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.server = server
        return f"http://127.0.0.1:{server.server_address[1]}/"

    def pin(self, name: str, data: bytes, sha: str | None = None) -> dict:
        base = self.start_server()
        (self.serve / name).write_bytes(data)
        return {"version": "9.9.9", "tag": "v9.9.9", "file": name,
                "url": f"{base}{name}", "size": len(data),
                "sha256": sha or hashlib.sha256(data).hexdigest(),
                "source": "тест", "checked": "2026-12-01"}

    def test_pinned_version_values(self):
        pin = load_pin()
        self.assertEqual(pin["version"], "2.56.1.2")
        self.assertEqual(pin["tag"], "v2.56.1.windows.2")
        self.assertEqual(pin["file"], "MinGit-2.56.1.2-64-bit.zip")
        self.assertTrue(pin["url"].startswith(
            "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/"))
        self.assertEqual(pin["size"], 52686313)
        self.assertEqual(pin["sha256"], "e9a9cad9be796c049d2bf709aadb728d85615011675b8e0c67548bda66f30d28")
        self.assertEqual(pin["checked"], "2026-12-01")

    def test_without_consent_nothing_is_downloaded(self):
        pin = self.pin("MinGit-9.9.9-64-bit.zip", make_zip({"cmd/git.exe": b"fake"}))
        messages: list[str] = []
        with self.assertRaises(VcsError):
            ensure_git(lambda text: messages.append(text) or False, find=lambda: None, pin=pin, target=self.target)
        self.assertFalse(self.target.exists())
        self.assertEqual(getattr(self.server, "requests", 0), 0)
        self.assertIn(pin["url"], messages[0])
        self.assertIn("размер", messages[0])
        self.assertIn("SHA-256", messages[0])

    def test_bad_sha256_stops_and_leaves_nothing(self):
        pin = self.pin("MinGit-9.9.9-64-bit.zip", make_zip({"cmd/git.exe": b"fake"}), sha="0" * 64)
        with self.assertRaises(VcsError) as ctx:
            ensure_git(lambda text: True, find=lambda: None, pin=pin, target=self.target)
        self.assertIn("Контрольная сумма", str(ctx.exception))
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.work.iterdir()), [])       # ни архива, ни временных файлов

    def test_zip_slip_is_rejected(self):
        data = make_zip({"cmd/git.exe": b"fake", "../../вне/evil.txt": "плохой".encode("utf-8")})
        pin = self.pin("MinGit-9.9.9-64-bit.zip", data)
        with self.assertRaises(VcsError) as ctx:
            ensure_git(lambda text: True, find=lambda: None, pin=pin, target=self.target)
        self.assertIn("небезопасн", str(ctx.exception))
        self.assertFalse(self.target.exists())
        self.assertFalse((self.tmp / "вне" / "evil.txt").exists())
        self.assertEqual(list(self.work.iterdir()), [])

    def test_installs_minigit_and_find_git_sees_it(self):
        data = make_zip({"cmd/git.exe": b"fake", "mingw64/bin/lib.dll": b"x"})
        pin = self.pin("MinGit-9.9.9-64-bit.zip", data)
        exe = ensure_git(lambda text: True, find=lambda: None, pin=pin, target=git_install_dir())
        self.assertEqual(exe, self.home / "git" / "cmd" / "git.exe")
        self.assertTrue(exe.is_file())
        self.assertEqual(find_git(which=lambda name: None), exe)
        self.assertFalse((self.home / "MinGit-9.9.9-64-bit.zip.download").exists())
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), ["git"])

    def test_existing_git_is_returned_without_question(self):
        asked: list[str] = []
        result = ensure_git(lambda text: asked.append(text) or True, find=lambda: Path(GIT or "/usr/bin/git"))
        self.assertEqual(result, Path(GIT or "/usr/bin/git"))
        self.assertEqual(asked, [])

    def test_download_prompt_mentions_size_and_url(self):
        pin = load_pin()
        text = download_prompt(pin, self.target)
        self.assertIn(pin["url"], text)
        self.assertIn("МБ", text)
        self.assertIn(pin["sha256"], text)
        self.assertIn(str(self.target), text)


if __name__ == "__main__":
    unittest.main()
