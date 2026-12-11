"""Тесты обновления хаба (mkga/updater.py и кнопки в окне): без сети, GitHub и скачивание подменены.

Замена папки проверяется НАСТОЯЩИМ скриптом PowerShell на временных папках (Windows); окно хаба нужен дисплей.
"""

import gc
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from mkga import updater
from tests.test_ui import display_available

ZIP_NAME = "MKGA-9.9.9-windows.zip"


def make_zip(files: dict[str, bytes], top: str = "MKGA") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(f"{top}/{name}" if top else name, data)
    return buf.getvalue()


def release_json(tag="v9.9.9", draft=False, prerelease=False, with_assets=True, body="Что нового"):
    version = tag.lstrip("v")
    assets = []
    if with_assets:
        assets = [{"name": f"MKGA-{version}-windows.zip", "browser_download_url": f"https://example.test/{tag}/MKGA.zip",
                   "size": 1000},
                  {"name": "SHA256SUMS.txt", "browser_download_url": f"https://example.test/{tag}/SHA256SUMS.txt", "size": 100}]
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "body": body,
            "html_url": f"https://github.com/o/r/releases/tag/{tag}", "assets": assets}


class FakeResponse:
    def __init__(self, data: bytes, length=True):
        self._buf = io.BytesIO(data)
        self.headers = {"Content-Length": str(len(data))} if length else {}

    def read(self, n=-1):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_opener(routes: dict[str, bytes]):
    def opener(req, timeout=0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url not in routes:
            raise OSError(f"нет маршрута {url}")
        return FakeResponse(routes[url])
    return opener


class VersionTests(unittest.TestCase):
    def test_parse_and_compare(self):
        self.assertEqual(updater.parse_version("v0.2.10"), (0, 2, 10))
        self.assertEqual(updater.parse_version("1.0.0-beta"), (1, 0, 0))
        self.assertEqual(updater.parse_version("мусор"), ())
        self.assertTrue(updater.is_newer("0.2.10", "0.2.9"))      # по числам, а не по строкам
        self.assertTrue(updater.is_newer("v1.0", "0.9.9"))
        self.assertFalse(updater.is_newer("0.2.0", "0.2"))         # 0.2 и 0.2.0 одно и то же
        self.assertFalse(updater.is_newer("0.1.9", "0.2.0"))
        self.assertFalse(updater.is_newer("dev", "0.2.0"))

    def test_check_is_due_once_a_day(self):
        now = 1_000_000.0
        self.assertTrue(updater.due(None, now))
        self.assertFalse(updater.due(now - 3600, now))
        self.assertTrue(updater.due(now - 25 * 3600, now))
        self.assertTrue(updater.due(now + 5000, now))              # часы переведены назад: проверяем


class CheckTests(unittest.TestCase):
    def test_drafts_and_releases_without_our_assets_are_skipped(self):
        data = [release_json("v9.0.0", draft=True), release_json("v8.0.0", with_assets=False), release_json("v1.0.0"),
                {"tag_name": "не версия", "assets": []}, "мусор"]
        found = updater.releases_from_json(data)
        self.assertEqual([r.version for r in found], ["1.0.0"])
        self.assertEqual(found[0].zip_name, "MKGA-1.0.0-windows.zip")

    def test_non_https_assets_are_ignored(self):
        item = release_json("v2.0.0")
        item["assets"][0]["browser_download_url"] = "http://example.test/a.zip"
        self.assertEqual(updater.releases_from_json([item]), [])

    def test_newest_release_wins_and_only_if_newer(self):
        fetch = lambda url: [release_json("v0.2.0"), release_json("v0.3.1", prerelease=True), release_json("v0.3.0")]  # noqa: E731
        rel = updater.check("0.2.0", "o/r", fetch)
        self.assertEqual((rel.version, rel.prerelease), ("0.3.1", True))
        self.assertIsNone(updater.check("0.3.1", "o/r", fetch))
        self.assertIsNone(updater.check("0.2.0", "o/r", lambda url: []))

    def test_request_goes_to_the_releases_api_of_the_repo(self):
        urls = []
        updater.check("0.1.0", "owner/name", lambda url: urls.append(url) or [])
        self.assertEqual(urls, ["https://api.github.com/repos/owner/name/releases?per_page=15"])

    def test_network_errors_become_update_errors(self):
        def broken(url):
            raise ConnectionError("нет сети")
        with self.assertRaises(updater.UpdateError) as cm:
            updater.check("0.1.0", "o/r", broken)
        self.assertIn("Не удалось проверить", str(cm.exception))

    def test_release_dict_roundtrip_and_damaged_cache(self):
        rel = updater.releases_from_json([release_json("v1.2.3")])[0]
        self.assertEqual(updater.release_from_dict(updater.release_to_dict(rel)), rel)
        self.assertIsNone(updater.release_from_dict({}))
        self.assertIsNone(updater.release_from_dict({**updater.release_to_dict(rel), "zip_url": "file:///c:/x.zip"}))

    def test_short_notes_strip_links_and_cut(self):
        self.assertEqual(updater.short_notes("Смотри [здесь](http://x.y) тут"), "Смотри здесь тут")
        self.assertTrue(updater.short_notes("а" * 3000).endswith("…"))
        self.assertEqual(updater.short_notes(""), "")


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.target = self.root / "apps" / "MKGA"
        self.target.mkdir(parents=True)
        (self.target / "MKGA.exe").write_bytes(b"old")
        self.work = self.root / "updates"
        self.release = updater.releases_from_json([release_json("v9.9.9")])[0]

    def routes(self, archive: bytes, sums: str | None = None):
        digest = hashlib.sha256(archive).hexdigest()
        return {self.release.zip_url: archive,
                self.release.sums_url: (sums if sums is not None else f"{digest}  {ZIP_NAME}\n").encode()}

    def prepare(self, routes, progress=None):
        return updater.prepare(self.release, self.target, progress=progress, opener=fake_opener(routes), work_dir=self.work)

    def test_download_verify_and_stage_next_to_the_installation(self):
        archive = make_zip({"MKGA.exe": b"new", "_internal/lib.dll": b"dll", "bundled/index.json": b"{}"})
        seen = []
        prepared = self.prepare(self.routes(archive), progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(prepared.staged, self.root / "apps" / "MKGA.new")
        self.assertEqual((prepared.staged / "MKGA.exe").read_bytes(), b"new")
        self.assertEqual((prepared.staged / "_internal" / "lib.dll").read_bytes(), b"dll")
        self.assertEqual((self.target / "MKGA.exe").read_bytes(), b"old")        # установленная версия не тронута
        self.assertTrue(seen and seen[-1][0] == seen[-1][1] == len(archive))
        self.assertEqual([p.name for p in (self.root / "apps").iterdir() if p.name.startswith(".mkga")], [])   # без мусора

    def test_wrong_checksum_stops_everything(self):
        archive = make_zip({"MKGA.exe": b"new"})
        with self.assertRaises(updater.UpdateError) as cm:
            self.prepare(self.routes(archive, sums=f"{'0' * 64}  {ZIP_NAME}\n"))
        self.assertIn("не совпала", str(cm.exception))
        self.assertFalse((self.root / "apps" / "MKGA.new").exists())
        self.assertFalse((self.work / ZIP_NAME).exists())
        self.assertEqual((self.target / "MKGA.exe").read_bytes(), b"old")

    def test_sums_file_without_our_archive_stops(self):
        archive = make_zip({"MKGA.exe": b"new"})
        with self.assertRaises(updater.UpdateError):
            self.prepare(self.routes(archive, sums=f"{'a' * 64}  другое.zip\n"))

    def test_archive_without_the_app_folder_is_rejected(self):
        for archive in (make_zip({"readme.txt": b"x"}), make_zip({"MKGA.exe": b"x"}, top="")):
            with self.subTest():
                with self.assertRaises(updater.UpdateError):
                    self.prepare(self.routes(archive))
                self.assertFalse((self.root / "apps" / "MKGA.new").exists())

    def test_zip_slip_is_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("MKGA/MKGA.exe", b"new")
            zf.writestr("MKGA/../../evil.txt", b"x")
        with self.assertRaises(Exception):
            self.prepare(self.routes(buf.getvalue()))
        self.assertFalse((self.root / "evil.txt").exists())
        self.assertFalse((self.root / "apps" / "MKGA.new").exists())

    def test_download_error_is_an_update_error(self):
        with self.assertRaises(updater.UpdateError) as cm:
            self.prepare({})
        self.assertIn("Не удалось скачать", str(cm.exception))
        self.assertEqual((self.target / "MKGA.exe").read_bytes(), b"old")

    def test_expected_hash_formats(self):
        h = "ab" * 32
        self.assertEqual(updater.expected_hash(f"{h}  f.zip\n", "f.zip"), h)
        self.assertEqual(updater.expected_hash(f"{h} *f.zip\r\n", "f.zip"), h)           # бинарный режим sha256sum
        self.assertEqual(updater.expected_hash(f"{h.upper()}  f.zip", "f.zip"), h)
        with self.assertRaises(updater.UpdateError):
            updater.expected_hash("не хеш  f.zip", "f.zip")

    def test_can_replace_reports_unwritable_parent(self):
        self.assertEqual(updater.can_replace(self.target), "")
        with mock.patch("tempfile.mkdtemp", side_effect=PermissionError("нет прав")):
            self.assertIn("Нет прав на запись", updater.can_replace(self.target))


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell"), "скрипт замены написан для PowerShell (Windows)")
class ApplyScriptTests(unittest.TestCase):
    """Настоящий скрипт замены на временных папках (приложение не перезапускается: -NoRestart)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "папка с пробелами"          # пробелы и кириллица в пути, как у людей
        self.target = self.root / "MKGA"
        self.staged = self.root / "MKGA.new"
        for folder, marker in ((self.target, b"old"), (self.staged, b"new")):
            (folder / "_internal").mkdir(parents=True)
            (folder / "MKGA.exe").write_bytes(marker)
            (folder / "_internal" / "data.txt").write_bytes(marker)
        self.work = self.root / "updates"
        self.log = self.work / "apply-update.log"

    def run_script(self, target=None, staged=None, wait=20):
        script = updater.write_script(self.work)
        args = updater.script_arguments(target or self.target, staged or self.staged, self.log, wait_seconds=wait,
                                        no_restart=True)
        return subprocess.run(updater.powershell_command(script, args), capture_output=True, text=True, timeout=120)

    def test_swaps_folders_and_keeps_the_old_one(self):
        run = self.run_script()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual((self.target / "MKGA.exe").read_bytes(), b"new")
        self.assertEqual((self.target / "_internal" / "data.txt").read_bytes(), b"new")
        self.assertEqual((self.root / "MKGA.old" / "MKGA.exe").read_bytes(), b"old")       # прежняя версия цела
        self.assertFalse(self.staged.exists())
        self.assertIn("готово", self.log.read_text(encoding="utf-8-sig"))

    def test_second_update_replaces_the_previous_backup(self):
        self.assertEqual(self.run_script().returncode, 0)
        (self.root / "MKGA.new" / "_internal").mkdir(parents=True)
        (self.root / "MKGA.new" / "MKGA.exe").write_bytes(b"newer")
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual((self.target / "MKGA.exe").read_bytes(), b"newer")
        self.assertEqual((self.root / "MKGA.old" / "MKGA.exe").read_bytes(), b"new")

    def test_missing_staged_folder_restores_the_old_one(self):
        shutil.rmtree(self.staged)
        run = self.run_script()
        self.assertEqual(run.returncode, 1)
        self.assertEqual((self.target / "MKGA.exe").read_bytes(), b"old")                  # программа на месте, как была
        self.assertIn("ОШИБКА", self.log.read_text(encoding="utf-8-sig"))

    def test_waits_for_running_programs_and_gives_up_without_touching_anything(self):
        ping = shutil.which("ping")
        shutil.copy(ping, self.target / "MKGA.exe")                                        # «запущенный MKGA.exe»
        proc = subprocess.Popen([str(self.target / "MKGA.exe"), "-n", "12", "127.0.0.1"], stdout=subprocess.DEVNULL)
        try:
            run = self.run_script(wait=2)
        finally:
            proc.kill()
            proc.wait()
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertTrue((self.target / "_internal" / "data.txt").is_file())                # ничего не заменено
        self.assertFalse((self.root / "MKGA.old").exists())
        self.assertTrue(self.staged.exists())
        self.assertIn("ещё запущены", self.log.read_text(encoding="utf-8-sig"))

    def test_stops_mcp_servers_instead_of_waiting_for_them(self):
        # Регресс 06.12.2026: MCP-сервер (mkga-cli.exe mcp), который держит ИИ-клиент, не давал заменить папку; хаб
        # открывался через минуты (срок ожидания), обновление не ставилось.
        cli = self.target / "mkga-cli.exe"
        shutil.copy(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe", cli)
        proc = subprocess.Popen(f'"{cli}" /c ping -n 60 127.0.0.1 >nul & rem mcp', stdout=subprocess.DEVNULL,
                                creationflags=0x08000000)
        try:
            started = time.monotonic()
            run = self.run_script(wait=60)
            elapsed = time.monotonic() - started
        finally:
            proc.kill()
            proc.wait()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr + self.log.read_text(encoding="utf-8-sig"))
        self.assertLess(elapsed, 30)
        self.assertEqual((self.target / "MKGA.exe").read_bytes(), b"new")
        self.assertIn("MCP-сервер", self.log.read_text(encoding="utf-8-sig"))

    def test_running_programs_sees_processes_from_the_folder(self):
        ping = shutil.which("ping")
        shutil.copy(ping, self.target / "MKGA.exe")
        shutil.copy(ping, self.target / "mkga-cli.exe")
        procs = [subprocess.Popen([str(self.target / n), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL)
                 for n in ("MKGA.exe", "mkga-cli.exe")]
        try:
            found = updater.running_programs(self.target)
            blocking = updater.blocking_programs(self.target)
            other = updater.running_programs(self.staged)
        finally:
            for proc in procs:
                proc.kill()
                proc.wait()
        self.assertEqual(sorted(name for _, name in found), ["MKGA.exe", "mkga-cli.exe"])
        self.assertEqual(blocking, [(procs[0].pid, "MKGA.exe")])     # MCP-серверы скрипт остановит сам
        self.assertEqual(other, [])
        self.assertEqual(updater.blocking_programs(self.target, exclude_pid=procs[0].pid), [])

    def test_script_restarts_the_hub_as_a_normal_window_marked_after_update(self):
        self.assertIn("-WindowStyle Normal", updater.APPLY_SCRIPT)
        self.assertIn("$env:MKGA_AFTER_UPDATE = '1'", updater.APPLY_SCRIPT)

    def test_script_is_written_with_a_bom_so_powershell_reads_cyrillic(self):
        path = updater.write_script(self.work)
        self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_apply_launches_the_script_detached_and_reports_the_log(self):
        calls = []
        prepared = updater.Prepared(updater.releases_from_json([release_json()])[0], self.work / "x.zip", self.staged)
        with mock.patch.dict(os.environ, {"MKGA_HOME": str(self.root / "home")}):
            log = updater.apply(prepared, self.target, launcher=lambda cmd, **kw: calls.append((cmd, kw)))
        (cmd, kw), = calls
        self.assertEqual(cmd[0], "powershell.exe")
        self.assertIn(str(self.target), cmd)
        self.assertIn(str(self.staged), cmd)
        self.assertEqual(log.name, "apply-update.log")
        self.assertTrue(kw["creationflags"] & 0x08000000)                                  # без окна консоли
        self.assertFalse(kw["creationflags"] & 0x00000008)        # DETACHED_PROCESS: PowerShell с ним ничего не выполняет

    def test_apply_really_starts_the_script_and_it_swaps_the_folders(self):
        # Регресс 30.11.2026: с флагом DETACHED_PROCESS скрипт молча не запускался, замены не было.
        prepared = updater.Prepared(updater.releases_from_json([release_json()])[0], self.work / "x.zip", self.staged)
        with mock.patch.dict(os.environ, {"MKGA_HOME": str(self.root / "home")}):
            log = updater.apply(prepared, self.target, restart=False)
        for _ in range(100):
            try:                                   # скрипт переименовывает папку: файла может на миг не быть
                if (self.target / "MKGA.exe").read_bytes() == b"new":
                    break
            except OSError:
                pass
            time.sleep(0.3)
        self.assertEqual((self.target / "MKGA.exe").read_bytes(), b"new", log.read_text("utf-8-sig") if log.exists() else "нет журнала")
        self.assertEqual((self.root / "MKGA.old" / "MKGA.exe").read_bytes(), b"old")

    def test_apply_refuses_when_not_a_built_exe(self):
        prepared = updater.Prepared(updater.releases_from_json([release_json()])[0], self.work / "x.zip", self.staged)
        with self.assertRaises(updater.UpdateError):
            updater.apply(prepared, None, launcher=lambda *a, **k: None)


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class HubUpdateTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.safe_io import BackupStore
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.store = BackupStore(self.base / "backups", trash=lambda p: p.unlink())
        self.win = None
        self.release = updater.releases_from_json([release_json("v9.9.9", body="Исправлено меню КОМПАС")])[0]
        self.calls = []

    def tearDown(self):
        if self.win is not None:
            self.win.close()
            self.win = None
        gc.collect()
        self._tmp.cleanup()

    def ops(self, check=None, app=None, can="", blocking=()):
        return updater.UpdateOps(blocking=lambda folder: list(blocking),
            check=check or (lambda: self.release),
            prepare=lambda release, target, progress=None: self.calls.append(("prepare", target)) or
            updater.Prepared(release, self.base / "x.zip", self.base / "MKGA.new"),
            apply=lambda prepared: self.calls.append(("apply", prepared.release.version)) or self.base / "apply.log",
            app_dir=lambda: app, can_replace=lambda folder: can)

    def hub(self, ops, settings=None, state=None, **kw):
        from mkga.ui.hub import HubWindow
        if settings:
            (self.base / "data" / "hub").mkdir(parents=True, exist_ok=True)
            (self.base / "data" / "hub" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        kw.setdefault("loader", lambda s: [])
        self.win = HubWindow(mods_dir=self.base / "mods", registry="demo", store=self.store, theme_name="light",
                             bundled=[], update_ops=ops, state=state if state is not None else {"entries": [], "catalog_loaded": True},
                             **kw)
        return self.win

    def write_mod(self, mod_id, version):
        from tests.helpers import good_manifest
        data = good_manifest(id=mod_id, version=version, name=mod_id.title(), kompas_versions=[24])
        folder = self.base / "mods" / mod_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "mkga-mod.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        (folder / "main.py").write_text("def run(ctx):\n    pass\n", encoding="utf-8")

    def fake_installer(self, entry, mods_dir):
        from mkga.manifest import parse_manifest
        self.write_mod(entry.id, entry.tag.lstrip("v"))
        self.calls.append(("install", entry.id, entry.tag))
        return parse_manifest(json.loads((self.base / "mods" / entry.id / "mkga-mod.json").read_text(encoding="utf-8")))

    def settle(self, condition, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.win.root.update()
            if condition():
                return
            time.sleep(0.01)
        self.fail("условие не выполнилось за отведённое время")

    def banner_visible(self):
        return bool(self.win._upd_btn.winfo_ismapped())

    def test_no_updater_means_no_widgets_and_no_network(self):
        win = self.hub(None)
        win.root.update()
        self.assertFalse(self.banner_visible())

    def test_new_version_shows_a_message_and_the_time_of_the_check_is_saved(self):
        win = self.hub(self.ops())
        self.settle(self.banner_visible)
        self.assertIn("9.9.9", win._upd_label.cget("text"))
        self.assertIn("Доступна новая версия", win.log_text.get("1.0", "end"))
        self.assertGreater(win.ctx.settings.get("last_update_check"), 0)
        self.assertEqual(win.ctx.settings.get("update_release")["version"], "9.9.9")            # запомнено до следующего запуска

    def test_no_new_version_stays_quiet_on_the_automatic_check(self):
        win = self.hub(self.ops(check=lambda: None))
        self.settle(lambda: win.ctx.settings.get("last_update_check") is not None)
        self.assertFalse(self.banner_visible())
        self.assertNotIn("последняя версия", win.log_text.get("1.0", "end"))

    def test_manual_check_says_when_there_is_nothing_new_and_when_it_failed(self):
        win = self.hub(self.ops(check=lambda: None), settings={"auto_update_check": False})
        win._check_updates(force=True)
        self.settle(lambda: "последняя версия" in win.log_text.get("1.0", "end"))
        def broken():
            raise updater.UpdateError("Не удалось проверить обновления: нет сети")
        win._update_ops = self.ops(check=broken)
        win._check_updates(force=True)
        self.settle(lambda: "нет сети" in win.log_text.get("1.0", "end"))

    def test_automatic_check_can_be_turned_off_and_is_rate_limited(self):
        win = self.hub(self.ops(check=lambda: self.calls.append("check") or self.release), settings={"auto_update_check": False})
        win.root.update()
        time.sleep(0.2)
        win.root.update()
        self.assertNotIn("check", self.calls)
        self.win.close()
        self.win = None
        win = self.hub(self.ops(check=lambda: self.calls.append("check") or self.release),
                       settings={"last_update_check": time.time()})                     # проверяли только что
        win.root.update()
        time.sleep(0.2)
        win.root.update()
        self.assertNotIn("check", self.calls)

    def test_message_from_an_earlier_check_is_shown_at_start_without_the_network(self):
        cached = updater.release_to_dict(self.release)
        win = self.hub(self.ops(check=lambda: self.calls.append("check") or self.release),
                       settings={"update_release": cached, "last_update_check": time.time()})
        win.root.update()
        self.assertTrue(self.banner_visible())
        self.assertNotIn("check", self.calls)

    def test_cached_message_disappears_when_the_version_is_already_installed(self):
        cached = updater.release_to_dict(updater.releases_from_json([release_json("v0.0.1")])[0])
        self.hub(self.ops(check=lambda: None), settings={"update_release": cached, "last_update_check": time.time()})
        self.win.root.update()
        self.assertFalse(self.banner_visible())

    def test_skipping_a_version_hides_it_until_a_manual_check(self):
        win = self.hub(self.ops())
        self.settle(self.banner_visible)
        win._skip_update()
        self.assertFalse(self.banner_visible())
        self.assertEqual(win.ctx.settings.get("skipped_update"), "9.9.9")
        win._check_updates(force=False)                                # автопроверка про пропущенную версию молчит
        time.sleep(0.2)
        win.root.update()
        self.assertFalse(self.banner_visible())
        win._check_updates(force=True)
        self.settle(self.banner_visible)

    def test_from_source_the_hub_explains_instead_of_replacing(self):
        win = self.hub(self.ops(app=None))
        self.settle(self.banner_visible)
        with mock.patch("tkinter.messagebox.showinfo") as info:
            win._update_clicked()
        self.assertIn("из исходников", info.call_args[0][1])
        self.assertEqual(self.calls, [])

    def test_unwritable_folder_is_explained_and_nothing_is_downloaded(self):
        win = self.hub(self.ops(app=self.base / "MKGA", can="Нет прав на запись в папку X"))
        self.settle(self.banner_visible)
        with mock.patch("tkinter.messagebox.showwarning") as warn:
            win._update_clicked()
        self.assertIn("Нет прав", warn.call_args[0][1])
        self.assertEqual(self.calls, [])

    def test_declining_the_question_changes_nothing(self):
        win = self.hub(self.ops(app=self.base / "MKGA"))
        self.settle(self.banner_visible)
        with mock.patch("tkinter.messagebox.askyesno", return_value=False) as ask:
            win._update_clicked()
        text = ask.call_args[0][1]
        for part in ("9.9.9", "Исправлено меню КОМПАС", "контрольная сумма", ".old", "%APPDATA%"):
            self.assertIn(part, text)
        self.assertEqual(self.calls, [])
        self.assertFalse(win.update_started)

    def test_agreeing_downloads_applies_and_closes_the_hub(self):
        target = self.base / "MKGA"
        win = self.hub(self.ops(app=target))
        self.settle(self.banner_visible)
        with mock.patch("tkinter.messagebox.askyesno", return_value=True):
            win._update_clicked()
            self.settle(lambda: win.update_started)
        self.assertEqual(self.calls, [("prepare", target), ("apply", "9.9.9")])

    def test_failed_download_keeps_the_hub_open_and_says_so(self):
        target = self.base / "MKGA"
        ops = self.ops(app=target)
        def failing(release, target_dir, progress=None):
            raise updater.UpdateError("Контрольная сумма архива не совпала")
        ops.prepare = failing
        win = self.hub(ops)
        self.settle(self.banner_visible)
        with mock.patch("tkinter.messagebox.askyesno", return_value=True):
            win._update_clicked()
            self.settle(lambda: "не совпала" in win.log_text.get("1.0", "end"))
        self.assertFalse(win.update_started)
        self.assertIn("Установленная версия не изменена", win.log_text.get("1.0", "end"))
        self.assertFalse(win._busy)

    # --- обновление модов ---------------------------------------------------------------------------
    def registry_entries(self, version="v0.2.0"):
        from mkga.registry import RegistryEntry
        return [RegistryEntry("fasteners", "Метизы", "Винты и гайки", "o/r", version, "0" * 64, ("каталог",))]

    def mods_hub(self, settings=None):
        self.write_mod("fasteners", "0.1.0")
        return self.hub(self.ops(check=lambda: None), settings={"auto_update_check": False, **(settings or {})}, state={},
                        loader=lambda s: self.registry_entries(), installer=self.fake_installer)

    def test_newer_mod_versions_are_offered_and_installed_after_agreement(self):
        with mock.patch("tkinter.messagebox.askyesno", return_value=True) as ask:
            win = self.mods_hub()
            self.settle(lambda: ("install", "fasteners", "v0.2.0") in self.calls)
        text = ask.call_args[0][1]
        self.assertIn("Fasteners: 0.1.0 → 0.2.0", text)
        self.assertIn("не затрагиваются", text)
        self.settle(lambda: not win._busy)
        self.assertEqual(json.loads((self.base / "mods" / "fasteners" / "mkga-mod.json").read_text("utf-8"))["version"], "0.2.0")

    def test_declining_is_remembered_for_this_set_of_versions(self):
        with mock.patch("tkinter.messagebox.askyesno", return_value=False) as ask:
            win = self.mods_hub()
            self.settle(lambda: win.catalog_loaded)
            self.settle(lambda: win.ctx.settings.get("mods_update_declined") is not None)
        self.assertEqual(win.ctx.settings.get("mods_update_declined"), "fasteners=v0.2.0")
        self.assertEqual([c for c in self.calls if c[0] == "install"], [])
        self.win.close()
        self.win = None
        with mock.patch("tkinter.messagebox.askyesno", return_value=True) as ask:                  # тот же набор: больше не спрашиваем
            win = self.mods_hub(settings={"mods_update_declined": "fasteners=v0.2.0"})
            self.settle(lambda: "Есть новые версии модов" in win.log_text.get("1.0", "end"))
        ask.assert_not_called()

    def test_up_to_date_mods_do_not_trigger_a_question(self):
        self.write_mod("fasteners", "0.2.0")
        with mock.patch("tkinter.messagebox.askyesno", return_value=True) as ask:
            win = self.hub(self.ops(check=lambda: None), settings={"auto_update_check": False}, state={},
                           loader=lambda s: self.registry_entries(), installer=self.fake_installer)
            self.settle(lambda: win.catalog_loaded)
        ask.assert_not_called()

    def test_without_the_updater_nothing_is_offered(self):
        self.write_mod("fasteners", "0.1.0")
        with mock.patch("tkinter.messagebox.askyesno", return_value=True) as ask:
            win = self.hub(None, state={}, loader=lambda s: self.registry_entries(), installer=self.fake_installer)
            self.settle(lambda: win.catalog_loaded)
        ask.assert_not_called()

    def test_message_survives_the_theme_restart(self):
        win = self.hub(self.ops())
        self.settle(self.banner_visible)
        self.assertEqual(win.export_state()["update"].version, "9.9.9")


if __name__ == "__main__":
    unittest.main()


class WarnBlockingTests(unittest.TestCase):
    """Проверка открытых окон модов перед обновлением (без окна хаба)."""

    def call(self, blocking):
        from mkga.ui.hub import HubWindow
        fake = types.SimpleNamespace(_update_ops=types.SimpleNamespace(blocking=blocking), root=None)
        with mock.patch("tkinter.messagebox.showwarning") as warn:
            result = HubWindow._warn_blocking(fake, Path("MKGA"))
        return result, warn

    def test_open_mod_windows_stop_the_update_with_a_message(self):
        result, warn = self.call(lambda folder: [(1, "MKGA.exe"), (2, "MKGA.exe")])
        self.assertTrue(result)
        self.assertIn("(2)", warn.call_args[0][1])

    def test_nothing_open_or_a_failing_check_lets_the_update_go(self):
        self.assertEqual(self.call(lambda folder: [])[0], False)
        def broken(folder):
            raise OSError("нет доступа")
        result, warn = self.call(broken)
        self.assertFalse(result)
        warn.assert_not_called()
