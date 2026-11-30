"""Тесты предложения и окна подтверждения (A05, docs/AI_AND_VERSIONS.md 6.3).

Логика окна проверяется чистыми функциями без дисплея; тесты, создающие Tk, пропускаются без него.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from mkga.mcp import confirm

try:
    import tkinter as tk
except ImportError:  # на некоторых Linux tkinter не установлен
    tk = None

try:
    from mkga.ui import confirm_window
except ImportError:  # без tkinter логику окна проверить нельзя
    confirm_window = None


def make_proposal(**overrides) -> dict:
    data = {
        "schema": 1,
        "title": "Втулка",
        "tool": "recipe_create",
        "changes": [
            {"kind": "create", "path": r"C:\Users\user\Documents\MKGA-AI\Втулка.m3d"},
            {"kind": "create", "path": r"C:\Users\user\Documents\MKGA-AI\Втулка.mkga.json"},
        ],
    }
    data.update(overrides)
    return data


def display_available() -> bool:
    if tk is None:
        return False
    try:
        root = tk.Tk()
        root.destroy()
        return True
    except tk.TclError:
        return False


class FakeProcess:
    """Подставной процесс окна: код выхода, таймаут и признак kill."""

    def __init__(self, code: int = 0, timeout: bool = False):
        self.code = code
        self.timeout = timeout
        self.killed = False
        self.waits: list[float | None] = []

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.timeout and not self.killed:
            raise subprocess.TimeoutExpired("mkga confirm", timeout)
        return -9 if self.killed else self.code

    def kill(self) -> None:
        self.killed = True


class ProposalTests(unittest.TestCase):
    def test_write_and_load_roundtrip(self):
        proposal = make_proposal(note="Создаю втулку по рецепту.", image_png_base64="iVBORw0KGgo=")
        with tempfile.TemporaryDirectory() as tmp:
            path = confirm.write_proposal(proposal, Path(tmp))
            self.assertEqual(path.parent, Path(tmp) / "proposals")
            self.assertTrue(path.name.endswith(".json"))
            self.assertEqual(len(path.name), 32 + len(".json"))  # uuid4().hex
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), proposal)
            self.assertEqual(confirm.load_proposal(path), proposal)

    def test_write_rejects_invalid_and_creates_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(confirm.ProposalError):
                confirm.write_proposal(make_proposal(schema=2), Path(tmp))
            self.assertFalse((Path(tmp) / "proposals").exists())

    def test_validation_errors(self):
        cases = [
            [],
            {"title": "x", "tool": "t", "changes": [{"kind": "create", "path": "a"}]},  # нет схемы
            make_proposal(schema=True),
            make_proposal(schema="1"),
            make_proposal(title=""),
            make_proposal(tool=1),
            make_proposal(changes=[]),
            make_proposal(changes="file"),
            make_proposal(changes=[{"kind": "delete", "path": "a"}]),
            make_proposal(changes=[{"kind": "create", "path": "  "}]),
            make_proposal(image_png_base64=123),
            make_proposal(note=["не строка"]),
        ]
        for data in cases:
            with self.subTest(data=data), self.assertRaises(confirm.ProposalError):
                confirm.validate_proposal(data)

    def test_newer_schema_is_rejected_with_clear_message(self):
        with self.assertRaises(confirm.ProposalError) as ctx:
            confirm.validate_proposal(make_proposal(schema=2))
        self.assertIn("более новой версией", str(ctx.exception))
        with self.assertRaises(confirm.ProposalError) as ctx:
            confirm.validate_proposal(make_proposal(schema=0))
        self.assertIn("неизвестная схема", str(ctx.exception))

    def test_load_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "нет.json"
            with self.assertRaises(confirm.ProposalError) as ctx:
                confirm.load_proposal(missing)
            self.assertIn("не найден", str(ctx.exception))

            broken = Path(tmp) / "broken.json"
            broken.write_text("{не json", encoding="utf-8")
            with self.assertRaises(confirm.ProposalError) as ctx:
                confirm.load_proposal(broken)
            self.assertIn("повреждён", str(ctx.exception))

            newer = Path(tmp) / "newer.json"
            newer.write_text(json.dumps(make_proposal(schema=3)), encoding="utf-8")
            with self.assertRaises(confirm.ProposalError) as ctx:
                confirm.load_proposal(newer)
            self.assertIn("схема 3", str(ctx.exception))


class ConfirmCommandTests(unittest.TestCase):
    def test_from_sources(self):
        with mock.patch.object(confirm.sys, "frozen", False, create=True), \
                mock.patch.object(confirm.sys, "executable", "/usr/bin/python3"):
            command = confirm.confirm_command(Path("/tmp/proposal.json"))
        # Путь в команде записывается по правилам текущей ОС (на Windows «\tmp\proposal.json»).
        self.assertEqual(command, ["/usr/bin/python3", "-m", "mkga", "confirm", str(Path("/tmp/proposal.json"))])

    def test_frozen_uses_cli_next_to_mkga_exe(self):
        with mock.patch.object(confirm.sys, "frozen", True, create=True), \
                mock.patch.object(confirm.sys, "executable", r"C:\Program Files\MKGA\MKGA.exe"):
            command = confirm.confirm_command(Path(r"C:\Temp\proposal.json"))
        self.assertEqual(command, [
            r"C:\Program Files\MKGA\mkga-cli.exe", "confirm", r"C:\Temp\proposal.json",
        ])

    def test_frozen_does_not_use_mkga_exe_itself(self):
        with mock.patch.object(confirm.sys, "frozen", True, create=True), \
                mock.patch.object(confirm.sys, "executable", r"C:\MKGA\mkga-cli.exe"):
            command = confirm.confirm_command(Path("/tmp/p.json"))
        self.assertEqual(command[0], r"C:\MKGA\mkga-cli.exe")


class GuiAvailableTests(unittest.TestCase):
    def test_posix_needs_display(self):
        with mock.patch.object(confirm.os, "name", "posix"):
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertFalse(confirm.gui_available())
            with mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True):
                self.assertTrue(confirm.gui_available())
            with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True):
                self.assertTrue(confirm.gui_available())

    def test_windows_is_always_possible(self):
        with mock.patch.object(confirm.os, "name", "nt"), \
                mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(confirm.gui_available())


class RequestConfirmationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _call(self, code: int = 0, timeout: bool = False, timeout_arg: float = 180):
        process = FakeProcess(code=code, timeout=timeout)
        with mock.patch.object(confirm, "gui_available", return_value=True), \
                mock.patch.object(confirm.subprocess, "Popen", return_value=process) as popen:
            with redirect_stderr(io.StringIO()):
                result = confirm.request_confirmation(make_proposal(), self.work, timeout=timeout_arg)
        return result, process, popen

    def test_allow_exit_zero_and_proposal_removed(self):
        result, process, popen = self._call(code=0)
        self.assertTrue(result)
        command = popen.call_args.args[0]
        self.assertEqual(command[-1][-5:], ".json")
        self.assertFalse(Path(command[-1]).exists())
        kwargs = popen.call_args.kwargs
        self.assertFalse(kwargs["shell"])
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(kwargs["stdout"], subprocess.DEVNULL)
        self.assertIs(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(process.waits, [190.0])  # timeout + 10 с запасом на запуск окна

    def test_refuse_exit_one(self):
        result, _process, _popen = self._call(code=1)
        self.assertFalse(result)
        self.assertEqual(list((self.work / "proposals").glob("*.json")), [])

    def test_timeout_kills_process_and_refuses(self):
        result, process, popen = self._call(timeout=True, timeout_arg=5)
        self.assertFalse(result)
        self.assertTrue(process.killed)
        self.assertEqual(process.waits, [15.0, None])
        self.assertFalse(Path(popen.call_args.args[0][-1]).exists())

    def test_subprocess_error_refuses_and_removes_proposal(self):
        with mock.patch.object(confirm, "gui_available", return_value=True), \
                mock.patch.object(confirm.subprocess, "Popen", side_effect=OSError("нет места")):
            with redirect_stderr(io.StringIO()) as err:
                result = confirm.request_confirmation(make_proposal(), self.work)
        self.assertFalse(result)
        self.assertIn("Окно подтверждения не открылось", err.getvalue())
        self.assertEqual(list((self.work / "proposals").glob("*.json")), [])

    def test_write_error_refuses(self):
        with mock.patch.object(confirm, "gui_available", return_value=True), \
                mock.patch.object(confirm, "write_proposal", side_effect=confirm.ProposalError("плохо")):
            with redirect_stderr(io.StringIO()) as err:
                result = confirm.request_confirmation(make_proposal(), self.work)
        self.assertFalse(result)
        self.assertIn("Окно подтверждения не открылось", err.getvalue())

    def test_no_display_refuses_before_writing(self):
        with mock.patch.object(confirm, "gui_available", return_value=False), \
                mock.patch.object(confirm.subprocess, "Popen") as popen:
            with redirect_stderr(io.StringIO()) as err:
                result = confirm.request_confirmation(make_proposal(), self.work)
        self.assertFalse(result)
        popen.assert_not_called()
        self.assertFalse((self.work / "proposals").exists())
        self.assertIn("нет графического дисплея", err.getvalue())


class RunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = confirm.write_proposal(make_proposal(), Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def args(self, **overrides):
        data = {"proposal": self.path, "timeout": 20.0}
        data.update(overrides)
        return argparse.Namespace(**data)

    def test_register_adds_confirm_command(self):
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="cmd", required=True)
        confirm.register(sub)
        args = parser.parse_args(["confirm", str(self.path)])
        self.assertEqual(args.proposal, self.path)
        self.assertEqual(args.timeout, 180.0)
        self.assertIs(args.func, confirm.run)

    def test_allow_returns_zero(self):
        with mock.patch.object(confirm, "_ask", return_value=True) as ask:
            self.assertEqual(confirm.run(self.args()), 0)
        proposal, timeout = ask.call_args.args
        self.assertEqual(proposal["title"], "Втулка")
        self.assertEqual(timeout, 20.0)

    def test_refuse_returns_one(self):
        with mock.patch.object(confirm, "_ask", return_value=False):
            self.assertEqual(confirm.run(self.args()), 1)

    def test_window_error_returns_one(self):
        with mock.patch.object(confirm, "_ask", side_effect=RuntimeError("нет Tk")):
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(confirm.run(self.args()), 1)
        self.assertIn("Ошибка окна подтверждения", err.getvalue())

    def test_bad_proposal_returns_one(self):
        bad = Path(self._tmp.name) / "bad.json"
        bad.write_text("{}", encoding="utf-8")
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(confirm.run(self.args(proposal=bad)), 1)
        self.assertIn("Ошибка:", err.getvalue())

    def test_missing_timeout_uses_default(self):
        args = self.args()
        del args.timeout
        with mock.patch.object(confirm, "_ask", return_value=True) as ask:
            self.assertEqual(confirm.run(args), 0)
        self.assertEqual(ask.call_args.args[1], confirm.DEFAULT_TIMEOUT)


@unittest.skipIf(confirm_window is None, "нужен tkinter")
class WindowLogicTests(unittest.TestCase):
    """Чистая логика окна: без Tk и без дисплея."""

    def test_split_path_windows_and_posix(self):
        self.assertEqual(
            confirm_window.split_path(r"C:\Users\u\Documents\MKGA-AI\Втулка.m3d"),
            ("Втулка.m3d", r"C:\Users\u\Documents\MKGA-AI"),
        )
        self.assertEqual(confirm_window.split_path("/home/u/Деталь.m3d"), ("Деталь.m3d", "/home/u"))
        self.assertEqual(confirm_window.split_path("file.m3d"), ("file.m3d", ""))
        self.assertEqual(confirm_window.split_path("/file.m3d"), ("file.m3d", "/"))
        self.assertEqual(confirm_window.split_path(r"C:\file.m3d"), ("file.m3d", "C:\\"))

    def test_change_texts(self):
        create = confirm_window.change_text({"kind": "create", "path": r"C:\A\Деталь.m3d"})
        self.assertIn("Создать файл", create)
        self.assertIn("Деталь.m3d", create)
        self.assertIn(r"C:\A", create)
        replace = confirm_window.change_text({"kind": "replace", "path": "/tmp/Деталь.m3d"})
        self.assertIn("Заменить существующий файл (прежний уйдёт в корзину)", replace)
        self.assertIn("/tmp", replace)

    def test_replace_detection_and_allow_rule(self):
        self.assertFalse(confirm_window.proposal_has_replace(make_proposal()))
        self.assertTrue(confirm_window.proposal_has_replace(
            make_proposal(changes=[{"kind": "replace", "path": "a"}])))
        self.assertTrue(confirm_window.allow_enabled(False, False))
        self.assertFalse(confirm_window.allow_enabled(True, False))
        self.assertTrue(confirm_window.allow_enabled(True, True))

    def test_countdown_text(self):
        self.assertEqual(confirm_window.countdown_text(180), "Окно закроется через 180 с")
        self.assertEqual(confirm_window.countdown_text(0.2), "Окно закроется через 1 с")
        self.assertEqual(confirm_window.countdown_text(59.2), "Окно закроется через 60 с")
        self.assertIn("Время истекло", confirm_window.countdown_text(0))
        self.assertIn("Время истекло", confirm_window.countdown_text(-3))

    def test_subsample_factor(self):
        self.assertEqual(confirm_window.subsample_factor(100, 200, 360), 1)
        self.assertEqual(confirm_window.subsample_factor(720, 720, 360), 2)
        self.assertEqual(confirm_window.subsample_factor(1000, 500, 360), 3)
        self.assertEqual(confirm_window.subsample_factor(0, 0, 360), 1)
        self.assertEqual(confirm_window.subsample_factor(1000, 1000, 0), 1000)

    def test_summary_and_note_height(self):
        self.assertEqual(confirm_window.summary_text(make_proposal()), "Файлов: 2 (создать: 2)")
        self.assertEqual(
            confirm_window.summary_text(make_proposal(changes=[
                {"kind": "create", "path": "a"}, {"kind": "replace", "path": "b"}])),
            "Файлов: 2 (создать: 1, заменить: 1)",
        )
        self.assertEqual(confirm_window._text_height(""), 2)
        self.assertEqual(confirm_window._text_height("x" * 400), 6)


@unittest.skipUnless(confirm_window is not None and display_available(), "нет дисплея для tkinter")
class ConfirmWindowTests(unittest.TestCase):
    def _window(self, data=None, timeout=30):
        window = confirm_window.ConfirmWindow(data or make_proposal(), timeout=timeout)
        self.addCleanup(window.close)
        return window

    def test_create_is_allowed_immediately(self):
        window = self._window()
        self.assertFalse(window.allow_button.instate(["disabled"]))
        window._allow()
        self.assertTrue(window.result)

    def test_replace_requires_checkbox(self):
        data = make_proposal(changes=[{"kind": "replace", "path": r"C:\A\Деталь.m3d"}])
        window = self._window(data)
        self.assertTrue(window.allow_button.instate(["disabled"]))
        window._allow()  # до галочки «Разрешить» ничего не делает
        self.assertFalse(window.result)
        window.replace_var.set(True)
        window._update_allow()
        self.assertFalse(window.allow_button.instate(["disabled"]))
        window._allow()
        self.assertTrue(window.result)

    def test_decline_and_timeout_refuse(self):
        window = self._window()
        window._refuse()
        self.assertFalse(window.result)
        window = self._window(timeout=0)
        window._tick()
        self.assertFalse(window.result)


if __name__ == "__main__":
    unittest.main()
