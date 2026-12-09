"""A23: карточка созданной модели, ссылки на документы КОМПАС и решение окна подтверждения.

Без КОМПАСа: фейк, временные папки и подставные процессы. Тесты Tk пропускаются без дисплея.
"""

from __future__ import annotations

import base64
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mkga.ai import result_card
from mkga.ai.result_card import CreatedModel, find_created, find_paths, open_in_kompas, show_in_folder
from mkga.core.fake import make_fake_kompas
from mkga.mcp import confirm
from mkga.mcp.tools import DATA_MARKER, ToolEnv

ROOT = Path(__file__).resolve().parent.parent
MOD_DIR = ROOT / "mods" / "agent"


class FindCreatedTests(unittest.TestCase):
    def test_recipe_create(self):
        path = Path("/tmp/MKGA-AI/Втулка.m3d")
        data = {"path": str(path), "files": [str(path), "/tmp/MKGA-AI/Втулка.mkga.json"],
                "summary": {"props": {"title": "Втулка 20x6x20"}}}
        model = find_created("recipe_create", data)
        self.assertEqual(model, CreatedModel("Втулка 20x6x20", path, None))

    def test_standard_uses_path_stem_without_summary(self):
        path = Path("/tmp/MKGA-AI/Винт DIN 912 - M8 x 25.m3d")
        model = find_created("part_create_from_standard", {"path": str(path)})
        self.assertIsNotNone(model)
        self.assertEqual(model.name, "Винт DIN 912 - M8 x 25")
        self.assertEqual(model.path, path)

    def test_assembly_and_old_result_without_path(self):
        path = Path("/tmp/project/Сборка.a3d")
        data = {"files": ["/tmp/project/Деталь.m3d", "/tmp/project/Сборка.a3d",
                           "/tmp/project/Сборка.mkga.json"],
                "summary": {"props": {"title": "Сборка"}}}
        model = find_created("assembly_create", data)
        self.assertEqual(model, CreatedModel("Сборка", path, None))

    def test_tool_result_with_image_block(self):
        payload = {"path": "/tmp/x.m3d", "summary": {"props": {"title": "X"}}}
        text = "Создана деталь\n" + DATA_MARKER + "\n" + json.dumps(payload, ensure_ascii=False)
        png = b"\x89PNG\r\n\x1a\n" + b"data"
        result = {"content": [{"type": "text", "text": text},
                              {"type": "image", "data": base64.b64encode(png).decode("ascii"),
                               "mimeType": "image/png"}]}
        model = find_created("mcp__mkga__recipe_create", result)
        self.assertEqual(model.name, "X")
        self.assertEqual(model.path, Path("/tmp/x.m3d"))
        self.assertEqual(model.image, png)
        self.assertEqual(model.image_bytes, png)

    def test_not_a_creation_or_no_path(self):
        self.assertIsNone(find_created("recipe_preview", {"path": "/tmp/x.m3d"}))
        self.assertIsNone(find_created("recipe_create", {"files": []}))
        self.assertIsNone(find_created("recipe_create", {"content": [
            {"type": "text", "text": "ошибка"}]}))
        self.assertIsNone(find_created("другой_инструмент", {"path": "/tmp/x.m3d"}))


class FindPathsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()   # CI Windows: TEMP в форме 8.3 (RUNNER~1)
        self.part = self.tmp / "Деталь 1.m3d"
        self.part.write_bytes(b"part")
        self.assembly = self.tmp / "Сборка.A3D"
        self.assembly.write_bytes(b"assembly")
        self.drawing = self.tmp / "Чертёж.cdw"
        self.drawing.write_bytes(b"drawing")
        self.fragment = self.tmp / "Фрагмент.frw"
        self.fragment.write_bytes(b"fragment")
        self.spec = self.tmp / "Спецификация.spw"
        self.spec.write_bytes(b"spec")
        (self.tmp / "текст.txt").write_text("не модель", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_native_paths_and_spans(self):
        text = f"Готово: {self.part}, затем {self.assembly}; {self.drawing}."
        found = find_paths(text, [self.tmp])
        self.assertEqual([item[2] for item in found], [self.part.resolve(), self.assembly.resolve(),
                                                       self.drawing.resolve()])
        for start, end, path in found:
            self.assertEqual(text[start:end], str(path))
        self.assertTrue(text[found[0][0]:found[0][1]].endswith("Деталь 1.m3d"))

    def test_all_supported_suffixes_and_posix_separators(self):
        text = " ".join(str(p) for p in (self.part, self.assembly, self.drawing, self.fragment, self.spec))
        found = find_paths(text, [self.tmp])
        self.assertEqual({p.suffix.lower() for _, _, p in found},
                         {".m3d", ".a3d", ".cdw", ".frw", ".spw"})

    def test_file_uri_with_encoded_spaces(self):
        uri = self.part.as_uri()
        text = f"Ссылка: <{uri}>"
        found = find_paths(text, [self.tmp])
        self.assertEqual(len(found), 1)
        start, end, path = found[0]
        self.assertEqual(text[start:end], uri)
        self.assertEqual(path, self.part.resolve())

    def test_file_uri_and_posix_path_do_not_duplicate(self):
        uri = self.part.as_uri()
        found = find_paths(uri, [self.tmp])
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], self.part.resolve())

    def test_http_url_is_not_a_local_path(self):
        self.assertEqual(find_paths(f"https://example.com{self.part}", [self.tmp]), [])

    def test_outside_missing_and_wrong_suffix_are_ignored(self):
        outside_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(outside_dir, ignore_errors=True))
        outside = outside_dir / "Чужая.m3d"
        outside.write_bytes(b"x")
        missing = self.tmp / "Нет.m3d"
        text = f"{outside} {missing} {self.tmp / 'текст.txt'}"
        self.assertEqual(find_paths(text, [self.tmp]), [])

    def test_symlink_outside_is_not_allowed(self):
        outside_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(outside_dir, ignore_errors=True))
        outside = outside_dir / "Чужая.m3d"
        outside.write_bytes(b"x")
        link = self.tmp / "Ссылка.m3d"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError) as e:
            self.skipTest(f"символические ссылки недоступны: {e}")
        self.assertEqual(find_paths(str(link), [self.tmp]), [])

    def test_repeated_path_has_both_spans(self):
        text = f"{self.part} и ещё раз {self.part}"
        found = find_paths(text, [self.tmp])
        self.assertEqual(len(found), 2)
        self.assertEqual([text[start:end] for start, end, _ in found], [str(self.part), str(self.part)])

    def test_extension_prefix_of_another_name_is_not_a_link(self):
        self.assertEqual(find_paths(f"{self.part}.bak", [self.tmp]), [])
        self.assertEqual(find_paths(f"{self.part}-old", [self.tmp]), [])
        self.assertEqual(len(find_paths(f"{self.part}.", [self.tmp])), 1)

    def test_empty_allowed_dirs(self):
        self.assertEqual(find_paths(str(self.part), []), [])
        self.assertEqual(find_paths(str(self.part), None), [])

    @unittest.skipUnless(sys.platform == "win32", "путь Windows проверяется на Windows")
    def test_windows_drive_path_with_slashes(self):
        text = self.part.as_posix()
        found = find_paths(text, [self.tmp])
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], self.part.resolve())


class OpenInKompasTests(unittest.TestCase):
    def test_opens_once_and_returns_already_open_document(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        path = tmp / "Деталь.m3d"
        path.write_bytes(b"fake")
        kompas = make_fake_kompas()

        first = open_in_kompas(kompas, path)
        self.assertIn("КОМПАС", first)
        self.assertIn(str(path), first)
        self.assertEqual(kompas.app7.Documents.Count, 1)
        self.assertEqual([doc.Path for doc in kompas.app7.documents], [str(path.resolve())])
        again = open_in_kompas(kompas, path)
        self.assertIn("КОМПАС", again)
        self.assertEqual(kompas.app7.Documents.Count, 1, "уже открытый файл не открывается второй вкладкой")

    def test_error_is_a_message_not_exception(self):
        kompas = mock.Mock()
        kompas.open_document.side_effect = RuntimeError("КОМПАС занят")
        message = open_in_kompas(kompas, "/tmp/нет.m3d")
        self.assertIn("Не удалось открыть", message)
        self.assertIn("КОМПАС занят", message)


class ShowInFolderTests(unittest.TestCase):
    def test_non_windows_is_noop(self):
        with mock.patch.object(result_card.sys, "platform", "linux"), \
                mock.patch.object(result_card.subprocess, "Popen") as popen:
            self.assertFalse(show_in_folder("/tmp/a.m3d"))
        popen.assert_not_called()

    def test_windows_uses_explorer_with_list_args(self):
        with mock.patch.object(result_card.sys, "platform", "win32"), \
                mock.patch.object(result_card.subprocess, "Popen") as popen:
            self.assertTrue(show_in_folder(r"C:\Users\u\Деталь.m3d"))
        popen.assert_called_once_with(["explorer", r"/select,C:\Users\u\Деталь.m3d"], shell=False)

    def test_windows_spawn_error_is_false(self):
        with mock.patch.object(result_card.sys, "platform", "win32"), \
                mock.patch.object(result_card.subprocess, "Popen", side_effect=OSError("нет")):
            self.assertFalse(show_in_folder("a.m3d"))


class DecisionTests(unittest.TestCase):
    def test_decision_is_bool_and_has_open_after(self):
        self.assertTrue(confirm.Decision(True))
        self.assertFalse(confirm.Decision(False))
        self.assertIsNone(confirm.Decision(True).open_after)
        self.assertFalse(confirm.Decision(True, False).open_after)
        self.assertTrue(confirm.Decision(True, False))  # открытие не влияет на разрешение записи
        self.assertEqual(confirm._coerce_decision(True), confirm.Decision(True))

    def test_no_display_is_refusal(self):
        with mock.patch.object(confirm, "gui_available", return_value=False):
            decision = confirm.request_confirmation({})
        self.assertFalse(decision)
        self.assertIsNone(decision.open_after)

    def test_child_decision_is_read_by_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            proposal = {"schema": 1, "title": "T", "tool": "recipe_create",
                        "changes": [{"kind": "create", "path": "a.m3d"}], "open": True}
            written = {}

            class Process:
                def __init__(self, command, **kwargs):
                    written["path"] = Path(command[-1])

                def wait(self, timeout=None):
                    path = written["path"]
                    data = json.loads(path.read_text(encoding="utf-8"))
                    data["decision"] = {"allowed": True, "open_after": False}
                    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                    return 0

            with mock.patch.object(confirm, "gui_available", return_value=True), \
                    mock.patch.object(confirm.subprocess, "Popen", Process):
                decision = confirm.request_confirmation(proposal, work)
            self.assertTrue(decision)
            self.assertFalse(decision.open_after)
            self.assertFalse(written["path"].exists(), "файл предложения убирается")

    def test_run_stores_decision_for_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = confirm.write_proposal({"schema": 1, "title": "T", "tool": "recipe_create",
                                           "changes": [{"kind": "create", "path": "a.m3d"}]},
                                          Path(tmp))
            args = type("Args", (), {"proposal": path, "timeout": 1.0})()
            with mock.patch.object(confirm, "_ask", return_value=confirm.Decision(True, False)):
                self.assertEqual(confirm.run(args), 0)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["decision"], {"allowed": True, "open_after": False})

    def test_settings_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"MKGA_HOME": tmp}, clear=False):
                self.assertTrue(confirm.load_open_after())
                self.assertIsNone(confirm.read_open_after())
                confirm.save_open_after(False)
                self.assertFalse(confirm.load_open_after())
                self.assertFalse(confirm.read_open_after())


class AssemblyCreateOpenTests(unittest.TestCase):
    """`assembly_create` получил `open` и возвращает путь отдельным полем."""

    BLOCK = {"schema": 1, "name": "Брусок 40x30x10",
             "ops": [{"op": "sketch", "id": "s", "plane": "XOY",
                      "shapes": [{"rect": {"x": -20, "y": -15, "w": 40, "h": 30}}]},
                     {"op": "extrude", "sketch": "s", "depth": 10}],
             "props": {"material": {"name": "Сталь 45", "density_g_cm3": 7.85}},
             "expect": {"volume_mm3": 12000, "bbox_mm": [-20, -15, 0, 20, 15, 10]}}

    def setUp(self):
        from mkga.core.model3d import Part
        from mkga.core.safe_io import BackupStore
        from mkga.mcp.assembly_tools import TOOLS

        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.kompas = make_fake_kompas((25, 0, 5, 0))
        self.env = ToolEnv(
            kompas=lambda: self.kompas,
            confirm=lambda proposal: True,
            store=BackupStore(self.tmp / "backups", trash=lambda p: p.unlink()),
            work_dir=self.tmp / "work", output_dir=self.tmp / "out", log=lambda text: None)
        self.tools = TOOLS
        for name in ("verify_volume", "verify_planar_area"):
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def recipe(self):
        return {"schema": 1, "type": "assembly", "name": "Брусок",
                "parts": {"block": {"recipe": self.BLOCK}},
                "components": [{"id": "b", "part": "block", "fixed": True}]}

    def call(self, **arguments):
        from mkga.mcp.tools import call_tool
        args = {"recipe": self.recipe()}
        args.update(arguments)
        return call_tool(self.env, self.tools, "assembly_create", args)

    def test_open_false(self):
        result = self.call(open=False)
        self.assertFalse(result.is_error, result.text())
        data = json.loads(result.text().split(DATA_MARKER, 1)[1])
        self.assertFalse(data["opened"])
        self.assertEqual(data["path"], str(self.tmp / "out" / "Брусок.a3d"))
        self.assertTrue(Path(data["path"]).is_file())
        self.assertEqual(self.kompas.app7.Documents.Count, 0)

    def test_open_true_by_default(self):
        result = self.call()
        self.assertFalse(result.is_error, result.text())
        data = json.loads(result.text().split(DATA_MARKER, 1)[1])
        self.assertTrue(data["opened"])
        self.assertEqual(self.kompas.app7.Documents.Count, 1)
        self.assertIn("open", next(t for t in self.tools if t.name == "assembly_create")
                      .input_schema["properties"])


try:
    import tkinter as tk  # noqa: F401
except ImportError:  # на некоторых Linux tkinter не установлен
    tk = None


@unittest.skipIf(tk is None, "нужен tkinter")
class ResultUiTests(unittest.TestCase):
    def test_open_button_uses_callback(self):
        if str(MOD_DIR) not in sys.path:
            sys.path.insert(0, str(MOD_DIR))
        from tests.test_ui import display_available
        if not display_available():
            self.skipTest("нет дисплея для tkinter")
        import tkinter as tk
        from mkga.ui.theme import LIGHT, apply_theme
        from mkga_agent.result_ui import ResultCard

        import gc
        self.addCleanup(gc.collect)          # последним: картинки Tk удаляются в главном потоке, не в чужом
        root = tk.Tk()
        self.addCleanup(root.destroy)
        theme = apply_theme(root, LIGHT)
        calls = []
        model = CreatedModel("Втулка", Path("/tmp/Втулка.m3d"), None)
        card = ResultCard(root, model, theme, open_callback=calls.append)
        self.addCleanup(card.destroy)
        card.open_button.invoke()
        self.assertEqual(calls, [Path("/tmp/Втулка.m3d")])
        self.assertEqual(str(card.open_button.cget("text")), "Открыть в КОМПАС")
        self.assertEqual(str(card.show_button.cget("text")), "Показать в папке")
        self.assertEqual(str(card.copy_button.cget("text")), "Копировать путь")


if __name__ == "__main__":
    unittest.main()
