"""Проверка ссылок сборок (A13, `mkga/vcs/refs.py`): синтетические `.a3d` (ZIP с записью `Sources` в UTF-16).

Синтетические `Sources` (пути в атрибутах и в тексте элементов) плюс сырая запись настоящей сборки v25
(`tests/data/a13/sources.bin`: несколько корневых `<source>`, теги с цифры, не правильный XML). Без git тесты `.gitignore` и окна пропускаются.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from mkga.vcs import refs
from mkga.vcs.refs import MISSING, OUTSIDE, UNREADABLE, UNVERSIONED, RefFormatError

GIT = shutil.which("git")
requires_git = unittest.skipIf(GIT is None, "git не установлен: проверка .gitignore пропущена")


def sources_xml(paths: list[str], *, as_text: bool = False) -> bytes:
    """`Sources` как на v25: XML в UTF-16 с меткой; рядом с путями служебные суммы (их брать нельзя)."""
    if as_text:
        items = "".join(f"<Component><Hash>9f86d081</Hash><Path>{p}</Path></Component>" for p in paths)
    else:
        items = "".join(f'<Source Index="{i}" FileName="{p}" Checksum="ab12cd34"/>' for i, p in enumerate(paths))
    text = f'<?xml version="1.0" encoding="UTF-16"?>\r\n<Sources Version="1">{items}</Sources>'
    return text.encode("utf-16")       # с BOM, как UTF-16 в Windows


def write_a3d(path: Path, paths: list[str], *, as_text: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("FileInfo", "<FileInfo/>".encode("utf-16"))
        zf.writestr("Sources", sources_xml(paths, as_text=as_text))
        zf.writestr("Contents", b"\x00\x01binary")
    return path


def touch(path: Path, data: bytes = b"part") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class ParseTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_utf16_attributes_and_text_without_duplicates(self):
        raw = sources_xml(["..\\вне\\Покупная деталь.m3d", "Узел 1\\Узел.A3D", "..\\вне\\Покупная деталь.m3d"])
        self.assertEqual(refs.parse_sources(raw), ["..\\вне\\Покупная деталь.m3d", "Узел 1\\Узел.A3D"])
        raw = sources_xml(["Втулка.m3d"], as_text=True)
        self.assertEqual(refs.parse_sources(raw), ["Втулка.m3d"])

    def test_utf16_without_bom_and_utf8(self):
        body = '<Sources><Source FileName="Ось.m3d"/></Sources>'
        self.assertEqual(refs.parse_sources(body.encode("utf-16-le")), ["Ось.m3d"])
        self.assertEqual(refs.parse_sources(body.encode("utf-8")), ["Ось.m3d"])

    def test_unknown_formats_are_reported_not_guessed(self):
        old = touch(self.tmp / "Старая.a3d", b"\xd0\xcf\x11\xe0 old compound file")
        with self.assertRaisesRegex(RefFormatError, "не ZIP"):
            refs.read_assembly_refs(old)
        no_sources = self.tmp / "Без Sources.a3d"
        with zipfile.ZipFile(no_sources, "w") as zf:
            zf.writestr("Contents", b"x")
        with self.assertRaisesRegex(RefFormatError, "нет записи Sources"):
            refs.read_assembly_refs(no_sources)
        broken = self.tmp / "Битая.a3d"
        with zipfile.ZipFile(broken, "w") as zf:
            zf.writestr("Sources", "<Sources><oops".encode("utf-16"))
        with self.assertRaisesRegex(RefFormatError, "не читается как XML"):
            refs.read_assembly_refs(broken)
        empty = write_a3d(self.tmp / "Пустая.a3d", [])
        with self.assertRaisesRegex(RefFormatError, "ни одного пути"):
            refs.read_assembly_refs(empty)

    def test_real_v25_layout_is_not_well_formed_xml(self):
        # Как на живом v25 (06.12.2026): несколько корневых <source>, тег с цифры, путь в <path>, пустой <embPath>
        text = ('<?xml version="1.0" encoding="UTF-16"?>\r\n'
                '<source><path>..\\outside\\Покупная.m3d</path><embPath></embPath><3d_geom crc="1"/></source>'
                '<source><path>Узел 1\\Узел &amp; ось.a3d</path><embPath>C:\\Temp\\копия.m3d</embPath></source>')
        self.assertEqual(refs.parse_sources(text.encode("utf-16")),
                         ["..\\outside\\Покупная.m3d", "Узел 1\\Узел & ось.a3d"])
        path = self.tmp / "Сборка.a3d"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("Sources", text.encode("utf-16"))
        self.assertEqual(len(refs.read_assembly_refs(path)), 2)

    def test_real_v25_sources_file(self):
        # Сырая запись Sources настоящей сборки v25 (tests/data/a13/README.md): proj\\Сборка.a3d
        raw = (Path(__file__).parent / "data" / "a13" / "sources.bin").read_bytes()
        self.assertEqual(refs.parse_sources(raw), ["..\\outside\\Покупная.m3d", "Внутри.m3d", "Пропадёт.m3d"])
        project = self.tmp / "proj"
        touch(project / "Внутри.m3d")
        touch(self.tmp / "outside" / "Покупная.m3d")
        with zipfile.ZipFile(project / "Сборка.a3d", "w") as zf:
            zf.writestr("Sources", raw)
        report = refs.check_project(project, use_git=False)
        kinds = {f.ref: f.kind for f in report.findings}
        self.assertEqual(kinds, {"..\\outside\\Покупная.m3d": OUTSIDE, "Пропадёт.m3d": MISSING})

    def test_doctype_is_refused(self):
        raw = '<!DOCTYPE x [<!ENTITY a "b">]><Sources><S F="&a;.m3d"/></Sources>'.encode("utf-16")
        with self.assertRaisesRegex(RefFormatError, "DOCTYPE"):
            refs.parse_sources(raw)

    def test_resolve_relative_windows_separators(self):
        assembly = self.tmp / "Проект" / "Сборка.a3d"
        local, text = refs.resolve_ref(assembly, "..\\Загрузки\\Гайка М6.m3d")
        self.assertEqual(local, self.tmp / "Загрузки" / "Гайка М6.m3d")
        self.assertEqual(text, str(self.tmp / "Загрузки" / "Гайка М6.m3d"))

    @unittest.skipIf(os.name == "nt", "на Windows путь с диском проверяется на диске")
    def test_drive_and_network_paths_on_other_systems(self):
        assembly = self.tmp / "Сборка.a3d"
        self.assertEqual(refs.resolve_ref(assembly, "D:\\Чужое\\Деталь.m3d"), (None, "D:\\Чужое\\Деталь.m3d"))
        self.assertEqual(refs.resolve_ref(assembly, "\\\\server\\share\\x.m3d")[0], None)
        self.assertTrue(refs.is_network("\\\\server\\share\\x.m3d"))


class CheckProjectTests(unittest.TestCase):
    """Проект «Мой проект» с подсборкой, внешней папкой «Загрузки», разрешённой библиотекой и исключениями."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.gitconfig = self.tmp / "gitconfig"
        self.gitconfig.write_text("", encoding="utf-8")
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(self.gitconfig), "GIT_CONFIG_NOSYSTEM": "1",
                                           "MKGA_HOME": str(self.tmp / "home")})
        env.start()
        self.addCleanup(env.stop)
        self.project = self.tmp / "Мой проект"
        self.downloads = self.tmp / "Загрузки"
        self.library = self.tmp / "Библиотека КБ"
        touch(self.project / "Детали" / "Втулка 20.m3d")
        touch(self.downloads / "Покупная деталь.m3d")
        touch(self.downloads / "Гайка М6.m3d")
        touch(self.library / "Болт М8.m3d")
        touch(self.project / "Корпус.M3D")
        touch(self.project / "Черновики" / "Эскиз.m3d")
        touch(self.project / "Подсборка" / "Шайба.m3d")
        self.write_config(exclude=["~$*", "*.bak", "Черновики/*"], allowed=["../Библиотека КБ", "D:\\Стандартные"])
        write_a3d(self.project / "Сборка общая.a3d", [
            "Детали\\Втулка 20.m3d",                  # в проекте, в версиях: не находка
            "..\\Загрузки\\Покупная деталь.m3d",      # вне проекта
            "Нет такой.m3d",                          # отсутствует
            "Корпус.M3D",                             # расширение заглавными
            "Черновики\\Эскиз.m3d",                   # исключён настройками
            "..\\Библиотека КБ\\Болт М8.m3d",         # разрешённая библиотека
            "D:\\Стандартные\\Шпонка.m3d",            # разрешённая папка с диском (на Linux текстом)
            "Подсборка\\Узел.a3d",                    # вложенная подсборка
        ])
        write_a3d(self.project / "Подсборка" / "Узел.a3d", [
            "Шайба.m3d",
            "..\\..\\Загрузки\\Гайка М6.m3d",
            "..\\Сборка общая.a3d",                   # цикл: не должен зациклить
        ], as_text=True)

    def write_config(self, *, exclude, allowed) -> None:
        cfg = self.project / ".mkga" / "config.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({"schema": 1, "include": ["*.m3d", "*.a3d", "*.cdw", "*.frw", "*.spw",
                                                            "*.mkga.json"],
                                   "exclude": exclude, refs.ALLOWED_KEY: allowed}, ensure_ascii=False),
                       encoding="utf-8")

    def by_ref(self, report) -> dict[str, refs.Finding]:
        return {f.ref: f for f in report.findings}

    def test_finds_outside_missing_unversioned_in_nested_assembly(self):
        report = refs.check_project(self.project, use_git=False)
        self.assertEqual(sorted(report.assemblies), ["Подсборка/Узел.a3d", "Сборка общая.a3d"])
        found = self.by_ref(report)
        self.assertEqual(found["..\\Загрузки\\Покупная деталь.m3d"].kind, OUTSIDE)
        self.assertEqual(found["..\\Загрузки\\Покупная деталь.m3d"].target,
                         str(self.downloads / "Покупная деталь.m3d"))
        self.assertEqual(found["Нет такой.m3d"].kind, MISSING)
        self.assertEqual(found["Корпус.M3D"].kind, UNVERSIONED)
        self.assertIn("заглавными", found["Корпус.M3D"].reason)
        self.assertEqual(found["Черновики\\Эскиз.m3d"].kind, UNVERSIONED)
        self.assertIn("exclude", found["Черновики\\Эскиз.m3d"].reason)
        nested = found["..\\..\\Загрузки\\Гайка М6.m3d"]
        self.assertEqual(nested.kind, OUTSIDE)
        self.assertEqual(nested.assembly, "Подсборка/Узел.a3d")
        self.assertEqual(nested.via, ("Сборка общая.a3d",))   # подсборка найдена через сборку верхнего уровня
        self.assertIn("Сборка общая.a3d → Подсборка/Узел.a3d → ..\\..\\Загрузки", nested.line())
        # Подсборка есть и в обходе проекта: находка всё равно одна.
        self.assertEqual([f.ref for f in report.findings].count("..\\..\\Загрузки\\Гайка М6.m3d"), 1)
        # Разрешённые библиотеки и детали в проекте не показываются.
        self.assertNotIn("..\\Библиотека КБ\\Болт М8.m3d", found)
        self.assertNotIn("D:\\Стандартные\\Шпонка.m3d", found)
        self.assertNotIn("Детали\\Втулка 20.m3d", found)
        self.assertNotIn("Шайба.m3d", found)
        self.assertEqual(len(report.findings), 5)
        text = report.text()
        self.assertIn("Сборка общая.a3d → ..\\Загрузки\\Покупная деталь.m3d → ", text)
        self.assertIn("Вне папки проекта", text)
        self.assertIn("Файла нет (1)", text)
        self.assertIn("Подсборка/Узел.a3d", report.warning())
        self.assertEqual(json.loads(json.dumps(report.as_dict()))["folder"], str(self.project))

    def test_nested_chain_when_subassembly_only_reachable_through_parent(self):
        sub = self.project / "Подсборка" / "Узел.a3d"
        sub.rename(self.project / "Подсборка" / "~$Узел.a3d")      # обход проекта такие имена пропускает
        write_a3d(self.project / "Сборка общая.a3d", ["Подсборка\\~$Узел.a3d"])
        write_a3d(self.project / "Подсборка" / "~$Узел.a3d", ["..\\..\\Загрузки\\Гайка М6.m3d"])
        report = refs.check_project(self.project, use_git=False)
        nested = [f for f in report.findings if f.kind == OUTSIDE]
        self.assertEqual(len(nested), 1)
        self.assertEqual(nested[0].via, ("Сборка общая.a3d",))
        self.assertIn("Сборка общая.a3d → Подсборка/~$Узел.a3d → ", nested[0].line())

    @unittest.skipIf(os.name == "nt", "на Windows путь с диском проверяется на диске")
    def test_other_drive_and_network_are_outside(self):
        write_a3d(self.project / "Сборка общая.a3d", ["D:\\Чужое\\Деталь.m3d", "\\\\srv\\КБ\\Ось.m3d"])
        (self.project / "Подсборка" / "Узел.a3d").unlink()
        report = refs.check_project(self.project, use_git=False)
        reasons = {f.ref: f.reason for f in report.findings}
        self.assertEqual({f.kind for f in report.findings}, {OUTSIDE})
        self.assertIn("другой диск", reasons["D:\\Чужое\\Деталь.m3d"])
        self.assertIn("сетевая", reasons["\\\\srv\\КБ\\Ось.m3d"])

    def test_unreadable_assembly_is_honest(self):
        touch(self.project / "Старая версия.a3d", b"not a zip")
        report = refs.check_project(self.project, use_git=False)
        bad = report.of_kind(UNREADABLE)
        self.assertEqual([f.assembly for f in bad], ["Старая версия.a3d"])
        self.assertIn("не удалось проверить", bad[0].reason)
        self.assertIn("Сборку не удалось проверить", report.text())

    def test_clean_project_and_no_assemblies(self):
        for name in ("Сборка общая.a3d",):
            (self.project / name).unlink()
        (self.project / "Подсборка" / "Узел.a3d").unlink()
        report = refs.check_project(self.project, use_git=False)
        self.assertFalse(report)
        self.assertIn("Сборок (.a3d) в папке проекта нет", report.text())
        write_a3d(self.project / "Чистая.a3d", ["Детали\\Втулка 20.m3d", "..\\Библиотека КБ\\Болт М8.m3d"])
        report = refs.check_project(self.project, use_git=False)
        self.assertFalse(report)
        self.assertEqual(report.warning(), "")
        self.assertIn("Все компоненты лежат в проекте", report.text())

    def test_config_errors(self):
        cfg = self.project / ".mkga" / "config.json"
        cfg.write_text(json.dumps({"schema": 1, refs.ALLOWED_KEY: "D:\\Библиотека"}), encoding="utf-8")
        from mkga.vcs.git import VcsError
        with self.assertRaisesRegex(VcsError, refs.ALLOWED_KEY):
            refs.check_project(self.project, use_git=False)
        cfg.unlink()                                  # без настроек: шаблоны по умолчанию, разрешённых папок нет
        report = refs.check_project(self.project, use_git=False)
        kinds = {f.ref: f.kind for f in report.findings}
        self.assertEqual(kinds["..\\Библиотека КБ\\Болт М8.m3d"], OUTSIDE)
        self.assertNotIn("Черновики\\Эскиз.m3d", kinds)

    def test_allowed_absolute_folder_with_environment_variable(self):
        with mock.patch.dict(os.environ, {"MKGA_TEST_LIB": str(self.downloads)}):
            self.write_config(exclude=["~$*"], allowed=["$MKGA_TEST_LIB" if os.name != "nt" else "%MKGA_TEST_LIB%"])
            report = refs.check_project(self.project, use_git=False)
        self.assertFalse([f for f in report.findings if "Загрузки" in f.ref])

    @requires_git
    def test_gitignore_is_checked_with_git(self):
        from mkga.vcs.repo import Repo
        Repo(self.project, git=GIT).init()
        touch(self.project / "Игнор" / "Деталь.m3d")
        (self.project / ".gitignore").write_text("Игнор/\n", encoding="utf-8")
        write_a3d(self.project / "Сборка общая.a3d", ["Игнор\\Деталь.m3d", "Детали\\Втулка 20.m3d"])
        report = refs.check_project(self.project, git=GIT)
        found = self.by_ref(report)
        self.assertEqual(found["Игнор\\Деталь.m3d"].kind, UNVERSIONED)
        self.assertIn(".gitignore", found["Игнор\\Деталь.m3d"].reason)
        self.assertNotIn("Детали\\Втулка 20.m3d", found)
        self.assertEqual(report.notes, [])

    def test_without_git_gitignore_note(self):
        write_a3d(self.project / "Сборка общая.a3d", ["Детали\\Втулка 20.m3d"])
        (self.project / "Подсборка" / "Узел.a3d").unlink()
        report = refs.check_project(self.project, use_git=False)
        self.assertFalse(report)
        self.assertTrue(any(".gitignore" in note for note in report.notes))

    def test_cli_check_exit_codes(self):
        import argparse
        from mkga.vcs import cli as vcs_cli
        parser = argparse.ArgumentParser()
        vcs_cli.register(parser.add_subparsers(dest="cmd"))
        args = parser.parse_args(["vcs", "check", str(self.project)])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = args.func(args)
        self.assertEqual(code, 3)
        self.assertIn("Покупная деталь.m3d", out.getvalue())
        self.assertIn("Файлы не изменены", out.getvalue())
        for path in (self.project / "Сборка общая.a3d", self.project / "Подсборка" / "Узел.a3d"):
            path.unlink()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(args.func(args), 0)
        args = parser.parse_args(["vcs", "check", str(self.tmp / "нет папки")])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(args.func(args), 1)

    def test_check_does_not_write_anything(self):
        before = {p: p.stat().st_mtime_ns for p in self.tmp.rglob("*") if p.is_file()}
        refs.check_project(self.project, use_git=False)
        after = {p: p.stat().st_mtime_ns for p in self.tmp.rglob("*") if p.is_file()}
        self.assertEqual(before, after)


@requires_git
class McpStatusTests(unittest.TestCase):
    """`vcs_status` (только чтение) показывает находки ссылок сборок."""

    def setUp(self):
        from mkga.core.fake import make_fake_kompas
        from mkga.core.safe_io import BackupStore
        from mkga.mcp.tools import ToolEnv
        from mkga.vcs.repo import Repo
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        (self.tmp / "gitconfig").write_text("", encoding="utf-8")
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig"),
                                           "GIT_CONFIG_NOSYSTEM": "1", "MKGA_HOME": str(self.tmp / "home")})
        env.start()
        self.addCleanup(env.stop)
        self.store = BackupStore(self.tmp / "store", trash=lambda p: None)
        self.project = self.tmp / "Проект с пробелом"
        Repo(self.project, git=GIT).init(store=self.store)
        kompas = make_fake_kompas()
        self.env = ToolEnv(kompas=lambda: kompas, confirm=lambda _p: False, store=self.store,
                           work_dir=self.tmp / "work", output_dir=self.tmp / "out", log=lambda _t: None)

    def test_status_reports_references_and_writes_nothing(self):
        from mkga.mcp.tools import call_tool
        from mkga.mcp.vcs_tools import TOOLS
        from tests.test_mcp_vcs import data_of
        touch(self.tmp / "Загрузки" / "Покупная.m3d")
        write_a3d(self.project / "Сборка.a3d", ["..\\Загрузки\\Покупная.m3d", "Пропала.m3d"])
        before = sorted((p, p.stat().st_mtime_ns) for p in self.project.rglob("*") if p.is_file())
        result = call_tool(self.env, TOOLS, "vcs_status", {"folder": str(self.project)})
        self.assertFalse(result.is_error, result.text())
        data = data_of(result)
        kinds = {f["ref"]: f["kind"] for f in data["references"]["findings"]}
        self.assertEqual(kinds, {"..\\Загрузки\\Покупная.m3d": OUTSIDE, "Пропала.m3d": MISSING})
        self.assertIn("Ссылки сборок", result.text())
        self.assertIn("Сборка.a3d → ..\\Загрузки\\Покупная.m3d", result.text())
        after = sorted((p, p.stat().st_mtime_ns) for p in self.project.rglob("*") if p.is_file())
        self.assertEqual(before, after)

    def test_status_without_assemblies_has_empty_references(self):
        from mkga.mcp.tools import call_tool
        from mkga.mcp.vcs_tools import TOOLS
        from tests.test_mcp_vcs import data_of
        result = call_tool(self.env, TOOLS, "vcs_status", {"folder": str(self.project)})
        self.assertEqual(data_of(result)["references"]["findings"], [])
        self.assertNotIn("Ссылки сборок", result.text())


def _window_case():
    from tests.test_ui import display_available
    from tests.test_versions_view import ProjectCase
    return ProjectCase, display_available()


_ProjectCase, _DISPLAY = _window_case()


@unittest.skipUnless(_DISPLAY and GIT is not None, "нужны дисплей для tkinter и git")
class WindowTests(_ProjectCase):
    """Окно GitCAD: предупреждение перед «Зафиксировать» и «Отправить», кнопка «Проверить ссылки»."""

    def setUp(self):
        import sys
        mod_dir = Path(__file__).resolve().parent.parent / "mods" / "versions"
        if str(mod_dir) not in sys.path:
            sys.path.insert(0, str(mod_dir))
        super().setUp()
        self.build_history()
        touch(self.tmp / "Загрузки" / "Покупная.m3d")
        write_a3d(self.project / "Сборка.a3d", ["Втулка.m3d", "..\\Загрузки\\Покупная.m3d"])
        self.win = None

    def tearDown(self):
        import gc
        if self.win is not None:
            self.win.close()
            self.win = None
        gc.collect()

    def open(self):
        from mkga.runner import ModContext
        from mkga.vcs.credentials import MemoryCredentialStore
        from mkga_versions.ui import VersionsWindow
        ctx = ModContext(mod_dir=self.tmp, data_dir=self.tmp / "data", backups=self.store, mod_id="versions",
                         connect=lambda: self.kompas)
        self.win = VersionsWindow(ctx, self.project, git=GIT, auto_kompas=False,
                                  credentials=MemoryCredentialStore())
        self.idle()
        return self.win

    def idle(self, timeout=30.0):
        for _ in range(6):
            self.win.wait_idle(timeout)
            self.win.root.update()
        self.win.wait_idle(timeout)

    def logged(self) -> str:
        return self.win.log_text.get("1.0", "end")

    def test_commit_warns_and_can_be_declined_or_continued(self):
        win = self.open()
        win.message_var.set("Сборка")
        questions = []
        with mock.patch.object(win, "ask", side_effect=lambda text, q="": questions.append((text, q)) or False):
            win.commit()
            self.idle()
        self.assertEqual(len(questions), 1)
        self.assertIn("Покупная.m3d", questions[0][0])
        self.assertEqual(questions[0][1], "Всё равно зафиксировать?")
        self.assertEqual(len(self.repo.log()), 2)                 # отказ: ничего не зафиксировано
        self.assertIn("Фиксация отменена", self.logged())
        with mock.patch.object(win, "ask", return_value=True):    # предупреждение, а не запрет
            win.commit()
            self.idle()
        self.assertEqual(self.repo.log()[0].message, "Сборка")

    def test_check_button_shows_findings(self):
        win = self.open()
        self.assertNotIn("disabled", win.refs_btn.state())
        with mock.patch("mkga_versions.ui.messagebox.showwarning") as shown:
            win.check_refs()
            self.idle()
        self.assertTrue(win.last_refs)
        self.assertEqual(shown.call_count, 1)
        self.assertIn("Покупная.m3d", shown.call_args[0][1])
        self.assertIn("Сборка.a3d → ..\\Загрузки\\Покупная.m3d", self.logged())

    def test_push_warning_includes_references(self):
        from mkga.vcs.git import run_git
        from mkga.vcs.sync import Sync
        server = self.tmp / "server.git"
        run_git(self.tmp, "init", "--bare", "-b", "main", str(server), git=GIT)
        Sync(self.repo).set_remote(str(server))
        win = self.open()
        questions = []
        with mock.patch.object(win, "ask", side_effect=lambda text, q="": questions.append((text, q)) or False):
            win.push()
            self.idle()
        self.assertEqual(questions[0][1], "Всё равно отправить?")
        self.assertIn("Покупная.m3d", questions[0][0])
        self.assertIn("Отправка отменена", self.logged())


if __name__ == "__main__":
    unittest.main()
