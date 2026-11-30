"""Командная строка рецепта (`mkga recipe ...`): проверка, построение, схема.

Тесты идут с настоящим `mkga.core.recipe` (разбор, выражения, каноническая запись) и настоящим
исполнителем `mkga.core.recipe_build` на фейковом КОМПАСе (`mkga.core.fake`). Проверяются имена
файлов, канонический ИСХОДНЫЙ рецепт с выражениями, столкновения (в том числе появившиеся во время
построения), символические ссылки, закрытие документа и единая транзакция отката.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import sys
import sysconfig
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from mkga import recipe_cli
from mkga.core.fake import FakeDocument, make_fake_kompas
from mkga.core.model3d import Part
from mkga.core.recipe import RecipeError, parse, to_text
from mkga.core.safe_io import BackupStore, SafeIOError, Session

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "docs" / "recipes" / "01-bushing.mkga.json"

#: Объём втулки 20x6x20 (r = D/2 = 10, L = 20) — его же получает фейковая деталь.
VOLUME = math.pi * 100 * 20
BBOX = (-10.0, -10.0, 0.0, 10.0, 10.0, 20.0)

RECIPE_TEXT = """{
  "schema": 1,
  "name": "Втулка 20x6x20",
  "params": {"D": 20, "L": 20},
  "ops": [
    {
      "op": "sketch",
      "id": "outer",
      "plane": "XOY",
      "shapes": [{"circle": {"x": 0, "y": 0, "r": "D/2"}}]
    },
    {"op": "extrude", "sketch": "outer", "depth": "L"}
  ],
  "expect": {
    "volume_mm3": 6283.185307179586,
    "bbox_mm": [-10, -10, 0, 10, 10, 20]
  }
}"""

INVALID_TEXT = """{
  "schema": 1,
  "ops": [
    {"op": "sketch", "id": "outer", "plane": "XOY",
     "shapes": [{"circle": {"x": 0, "y": 0, "r": 10}}]},
    {"op": "extrude", "sketch": "outer", "depth": 0}
  ]
}"""

#: Канонический рецепт из того же исходника: выражения не вычислены.
CANONICAL = to_text(parse(RECIPE_TEXT))


def recipe_text(name: str = "Втулка 20x6x20") -> str:
    data = json.loads(RECIPE_TEXT)
    data["name"] = name
    return json.dumps(data, ensure_ascii=False)


class RecipeCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store = BackupStore(self.tmp / "backups", trash=lambda p: p.unlink())
        self.kompas, self.documents = self.make_fake()

    def tearDown(self):
        self._tmp.cleanup()

    # --- вспомогательное -------------------------------------------------------------------
    def parser(self) -> argparse.ArgumentParser:
        p = argparse.ArgumentParser(prog="mkga")
        sub = p.add_subparsers(dest="cmd", required=True)
        recipe_cli.register(sub)
        return p

    def call(self, argv: list[str]) -> tuple[int, str, str]:
        """Разбор и вызов через `func(args)` — так это будет вызывать `mkga/__main__.py`."""
        args = self.parser().parse_args(argv)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = args.func(args)
        return rc, out.getvalue(), err.getvalue()

    def recipe_file(self, name: str = "Втулка.mkga.json", text: str = RECIPE_TEXT) -> Path:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return path

    def make_fake(self, volume: float = VOLUME, bbox=BBOX):
        """Фейковый КОМПАС: новые детали получают заданные объём и габарит."""
        kompas = make_fake_kompas()
        create = kompas.new_document
        documents = []

        def new_document(doc_type, visible=True):
            doc = create(doc_type, visible)
            doc.TopPart.fake_volume_mm3 = volume
            doc.TopPart.fake_bbox_mm = bbox
            documents.append(doc)
            return doc

        kompas.new_document = new_document
        return kompas, documents

    def symlink(self, link: Path, target: Path, *, directory: bool = False) -> None:
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as e:  # Windows без прав на symlink
            self.skipTest(f"символические ссылки недоступны: {e}")

    # --- имена файлов ----------------------------------------------------------------------
    def test_safe_stem_uses_input_name_and_strips_recipe_suffix(self):
        self.assertEqual(recipe_cli.safe_stem("Втулка 20x6.mkga.json"), "Втулка 20x6")
        self.assertEqual(recipe_cli.safe_stem("part.MKGA.JSON"), "part")
        self.assertEqual(recipe_cli.safe_stem("plain.json"), "plain")

    def test_safe_stem_removes_paths_bad_chars_and_reserved_names(self):
        self.assertEqual(recipe_cli.safe_stem("../../evil.mkga.json"), "evil")
        self.assertEqual(recipe_cli.safe_stem("ab:c*d?.mkga.json"), "ab_c_d_")
        self.assertEqual(recipe_cli.safe_stem("CON.mkga.json"), "_CON")
        self.assertEqual(recipe_cli.safe_stem("a\x01b.mkga.json"), "a_b")
        self.assertEqual(recipe_cli.safe_stem(".mkga.json"), "recipe")
        self.assertEqual(len(recipe_cli.safe_stem("я" * 200 + ".mkga.json")), recipe_cli.MAX_STEM)

    def test_output_paths_default_to_new_folder_near_recipe(self):
        out_dir, m3d, recipe = recipe_cli.output_paths(self.tmp / "Втулка.mkga.json", None)
        self.assertEqual(out_dir, self.tmp / "Втулка")
        self.assertEqual(m3d, self.tmp / "Втулка" / "Втулка.m3d")
        self.assertEqual(recipe, self.tmp / "Втулка" / "Втулка.mkga.json")

    # --- validate --------------------------------------------------------------------------
    def test_validate_prints_summary_without_kompas(self):
        rc, out, err = self.call(["recipe", "validate", str(self.recipe_file())])
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        self.assertIn("OK: Втулка 20x6x20", out)
        self.assertIn("операций: 2", out)
        self.assertIn("параметров: 2", out)
        self.assertIn("ожидаемый объём: 6283.19", out)
        self.assertIn("ожидаемый габарит: [-10, -10, 0, 10, 10, 20] мм", out)

    def test_validate_real_sample_recipe(self):
        rc, out, err = self.call(["recipe", "validate", str(SAMPLE)])
        self.assertEqual(rc, 0, err)
        self.assertIn("OK: Втулка 20x6x20", out)
        self.assertIn("операций: 4", out)
        self.assertIn("параметров: 3", out)
        self.assertIn("ожидаемый объём: 5717.7", out)
        self.assertIn("ожидаемый габарит: [-10, -10, 0, 10, 10, 20] мм", out)

    def test_validate_reports_recipe_error_without_traceback(self):
        path = self.recipe_file(text=INVALID_TEXT)
        rc, out, err = self.call(["recipe", "validate", str(path)])
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertIn("операция 2 (extrude)", err)
        self.assertNotIn("Traceback", err)

    def test_validate_missing_file_is_clear_error(self):
        rc, out, err = self.call(["recipe", "validate", str(self.tmp / "нет.mkga.json")])
        self.assertEqual(rc, 1)
        self.assertIn("не найден", err)

    def test_validate_accepts_utf8_bom(self):
        path = self.tmp / "bom.mkga.json"
        path.write_text(RECIPE_TEXT, encoding="utf-8-sig")
        rc, out, err = self.call(["recipe", "validate", str(path)])
        self.assertEqual(rc, 0, err)
        self.assertIn("OK: Втулка 20x6x20", out)

    # --- build -----------------------------------------------------------------------------
    def test_build_saves_canonical_source_in_one_session_and_closes_document(self):
        path = self.recipe_file()
        with mock.patch.object(recipe_cli, "_connect", lambda args: self.kompas), \
                mock.patch.object(recipe_cli, "_make_store", lambda: self.store):
            rc, out, err = self.call(["recipe", "build", str(path)])

        out_dir = self.tmp / "Втулка"
        saved = (out_dir / "Втулка.mkga.json").read_text(encoding="utf-8")
        self.assertEqual(rc, 0, err)
        self.assertEqual((out_dir / "Втулка.m3d").read_bytes(), FakeDocument.CONTENT)
        self.assertFalse((out_dir / ".mkga-build.lock").exists())   # замок сборки снят
        # Сохраняется ИСХОДНЫЙ рецепт с выражениями, а не вычисленный словарь.
        self.assertEqual(saved, CANONICAL)
        self.assertIn('"r": "D/2"', saved)
        self.assertIn('"depth": "L"', saved)
        self.assertNotIn('"r": 10', saved)
        self.assertEqual(self.kompas.app7.Documents.Count, 0)  # документ закрыт без сохранения
        self.assertEqual(self.documents[0].closed_with, 0)
        self.assertIn("Построено:", out)
        self.assertIn("Объём:     6283.19 мм3", out)
        self.assertIn("Габарит:   [-10, -10, 0, 10, 10, 20] мм", out)
        self.assertIn("Откат:     python -m mkga undo", out)

        sessions = self.store.sessions()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].status, "committed")
        self.assertEqual(len(sessions[0].operations), 2)  # .m3d и .mkga.json — одна транзакция

    def test_build_does_not_use_recipe_name_for_filename(self):
        path = self.recipe_file("Деталь.mkga.json", recipe_text(name="../../../etc/passwd"))
        with mock.patch.object(recipe_cli, "_connect", lambda args: self.kompas), \
                mock.patch.object(recipe_cli, "_make_store", lambda: self.store):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 0, err)
        self.assertTrue((self.tmp / "Деталь" / "Деталь.m3d").is_file())
        self.assertTrue((self.tmp / "Деталь" / "Деталь.mkga.json").is_file())
        self.assertFalse((self.tmp / "etc").exists())

    def test_build_uses_explicit_out_folder(self):
        path = self.recipe_file("Втулка.mkga.json")
        out_dir = self.tmp / "куда"
        with mock.patch.object(recipe_cli, "_connect", lambda args: self.kompas), \
                mock.patch.object(recipe_cli, "_make_store", lambda: self.store):
            rc, out, err = self.call(["recipe", "build", str(path), "--out", str(out_dir)])
        self.assertEqual(rc, 0, err)
        self.assertTrue((out_dir / "Втулка.m3d").is_file())
        self.assertTrue((out_dir / "Втулка.mkga.json").is_file())
        self.assertFalse((self.tmp / "Втулка").exists())

    def test_build_refuses_out_path_that_is_a_file_before_connecting(self):
        path = self.recipe_file("Втулка.mkga.json")
        (self.tmp / "Втулка").write_text("не папка", encoding="utf-8")
        with mock.patch.object(recipe_cli, "_connect",
                               lambda args: self.fail("КОМПАС не должен подключаться")):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 1)
        self.assertIn("не папка", err)

    def test_build_refuses_existing_recipe_output_before_connecting(self):
        path = self.recipe_file("Втулка.mkga.json")
        out_dir = self.tmp / "Втулка"
        out_dir.mkdir()
        old = out_dir / "Втулка.mkga.json"
        old.write_text("старый рецепт", encoding="utf-8")
        with mock.patch.object(recipe_cli, "_connect",
                               lambda args: self.fail("КОМПАС не должен подключаться")):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 1)
        self.assertIn("файлы уже есть", err)
        self.assertEqual(old.read_text(encoding="utf-8"), "старый рецепт")
        self.assertFalse((out_dir / "Втулка.m3d").exists())

    def test_build_refuses_existing_m3d_before_connecting(self):
        path = self.recipe_file("Втулка.mkga.json")
        out_dir = self.tmp / "Втулка"
        out_dir.mkdir()
        (out_dir / "Втулка.m3d").write_bytes(b"OLD-M3D")
        with mock.patch.object(recipe_cli, "_connect",
                               lambda args: self.fail("КОМПАС не должен подключаться")):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 1)
        self.assertIn("Втулка.m3d", err)

    def test_build_replace_overwrites_both_and_can_be_undone(self):
        path = self.recipe_file("Втулка.mkga.json")
        out_dir = self.tmp / "Втулка"
        out_dir.mkdir()
        (out_dir / "Втулка.m3d").write_bytes(b"OLD-M3D")
        (out_dir / "Втулка.mkga.json").write_text("OLD-RECIPE", encoding="utf-8")
        with mock.patch.object(recipe_cli, "_connect", lambda args: self.kompas), \
                mock.patch.object(recipe_cli, "_make_store", lambda: self.store):
            rc, out, err = self.call(["recipe", "build", str(path), "--replace"])
        self.assertEqual(rc, 0, err)
        self.assertEqual((out_dir / "Втулка.m3d").read_bytes(), FakeDocument.CONTENT)
        self.assertEqual((out_dir / "Втулка.mkga.json").read_text(encoding="utf-8"), CANONICAL)

        report = self.store.undo(self.store.sessions()[0].id)
        self.assertTrue(report.ok)
        self.assertEqual((out_dir / "Втулка.m3d").read_bytes(), b"OLD-M3D")
        self.assertEqual((out_dir / "Втулка.mkga.json").read_text(encoding="utf-8"), "OLD-RECIPE")

    def test_build_failure_leaves_no_files_and_no_created_folder(self):
        path = self.recipe_file()
        kompas, documents = self.make_fake(volume=0.0)  # исполнитель отвергнет нулевой объём
        with mock.patch.object(recipe_cli, "_connect", lambda args: kompas), \
                mock.patch.object(recipe_cli, "_make_store", lambda: self.store):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 1)
        self.assertIn("объём", err)
        self.assertFalse((self.tmp / "Втулка").exists())
        self.assertEqual(kompas.app7.Documents.Count, 0)
        self.assertEqual(documents[0].closed_with, 0)
        self.assertFalse((self.tmp / "Втулка" / ".mkga-build.lock").exists())

    def test_build_is_all_or_nothing_if_recipe_write_fails(self):
        path = self.recipe_file()
        closed_at_rollback = []
        begin = self.store.begin

        def recording_begin(*args, **kwargs):
            session = begin(*args, **kwargs)
            rollback = session.rollback

            def recording_rollback():
                closed_at_rollback.append(self.kompas.app7.Documents.Count)
                return rollback()

            session.rollback = recording_rollback
            return session

        with mock.patch.object(recipe_cli, "_connect", lambda args: self.kompas), \
                mock.patch.object(recipe_cli, "_make_store", lambda: self.store), \
                mock.patch.object(self.store, "begin", recording_begin), \
                mock.patch.object(Session, "write_text", side_effect=SafeIOError("на диске нет места")):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 1)
        self.assertIn("нет места", err)
        out_dir = self.tmp / "Втулка"
        self.assertFalse((out_dir / "Втулка.m3d").exists())   # созданный .m3d убран откатом
        self.assertFalse((out_dir / "Втулка.mkga.json").exists())
        self.assertFalse(out_dir.exists())                      # и пустая папка тоже
        self.assertEqual(closed_at_rollback, [0])               # документ закрыт ДО отката
        self.assertEqual(self.kompas.app7.Documents.Count, 0)

    def test_build_unexpected_error_still_closes_rolls_back_and_cleans_up(self):
        path = self.recipe_file()
        rollbacks = []
        original = recipe_cli._rollback_session

        def spy(session):
            rollbacks.append(session)
            return original(session)

        with mock.patch.object(recipe_cli, "_connect", lambda args: self.kompas), \
                mock.patch.object(recipe_cli, "_make_store", lambda: self.store), \
                mock.patch.object(recipe_cli, "_rollback_session", spy), \
                mock.patch.object(Session, "write_text", side_effect=RuntimeError("неожиданный сбой")):
            with self.assertRaises(RuntimeError) as cm:
                self.call(["recipe", "build", str(path)])

        self.assertEqual(str(cm.exception), "неожиданный сбой")     # причину не скрываем
        self.assertFalse((self.tmp / "Втулка").exists())            # папку и файлы убрали
        self.assertEqual(self.kompas.app7.Documents.Count, 0)       # документ закрыт
        self.assertEqual(self.documents[0].closed_with, 0)
        self.assertEqual(len(rollbacks), 1)                         # сессия откатилась
        self.assertEqual(self.store.sessions()[0].status, "rolled_back")

    def test_build_original_error_survives_failure_to_close_the_document(self):
        path = self.recipe_file()
        rollbacks = []
        original = recipe_cli._rollback_session

        def spy(session):
            rollbacks.append(session)
            return original(session)

        with mock.patch.object(recipe_cli, "_connect", lambda args: self.kompas), \
                mock.patch.object(recipe_cli, "_make_store", lambda: self.store), \
                mock.patch.object(recipe_cli, "_rollback_session", spy), \
                mock.patch.object(Session, "write_text", side_effect=SafeIOError("на диске нет места")), \
                mock.patch.object(Part, "close", side_effect=RuntimeError("COM: закрытие не удалось")):
            rc, out, err = self.call(["recipe", "build", str(path)])

        self.assertEqual(rc, 1)
        self.assertIn("нет места", err)                 # исходная ошибка важнее ошибки закрытия
        self.assertNotIn("закрытие", err)
        self.assertEqual(len(rollbacks), 1)             # ошибка закрытия не пропустила откат
        self.assertFalse((self.tmp / "Втулка").exists())

    def test_build_refuses_when_another_build_holds_the_lock(self):
        path = self.recipe_file()
        out_dir = self.tmp / "Втулка"
        out_dir.mkdir()
        lock = out_dir / ".mkga-build.lock"
        lock.write_text("pid=1", encoding="utf-8")
        try:
            with mock.patch.object(recipe_cli, "_connect", lambda args: self.kompas), \
                    mock.patch.object(recipe_cli, "_make_store", lambda: self.store):
                rc, out, err = self.call(["recipe", "build", str(path)])
            self.assertEqual(rc, 1)
            self.assertIn("уже идёт сборка", err)
            self.assertEqual(lock.read_text(encoding="utf-8"), "pid=1")  # чужой замок не тронут
            self.assertFalse((out_dir / "Втулка.m3d").exists())
            self.assertEqual(self.kompas.app7.Documents.Count, 0)
        finally:
            lock.unlink(missing_ok=True)

    def test_build_does_not_overwrite_recipe_that_appeared_during_save_as(self):
        path = self.recipe_file()
        out_dir = self.tmp / "Втулка"
        intruder = out_dir / "Втулка.mkga.json"
        original = Part.save_as

        def save_then_intrude(part, session, target):
            original(part, session, target)
            intruder.write_text("CHUZHOY-RECIPE", encoding="utf-8")

        with mock.patch.object(recipe_cli, "_connect", lambda args: self.kompas), \
                mock.patch.object(recipe_cli, "_make_store", lambda: self.store), \
                mock.patch.object(Part, "save_as", save_then_intrude):
            rc, out, err = self.call(["recipe", "build", str(path)])

        self.assertEqual(rc, 1)
        self.assertIn("файлы уже есть", err)
        self.assertEqual(intruder.read_text(encoding="utf-8"), "CHUZHOY-RECIPE")
        self.assertFalse((out_dir / "Втулка.m3d").exists())          # .m3d убран откатом
        self.assertFalse((out_dir / ".mkga-build.lock").exists())    # замок снят
        self.assertEqual(self.kompas.app7.Documents.Count, 0)

    def test_build_detects_collision_that_appeared_while_building(self):
        path = self.recipe_file()
        out_dir = self.tmp / "Втулка"
        intruder = out_dir / "Втулка.m3d"
        create = self.kompas.new_document

        def new_document(doc_type, visible=True):
            doc = create(doc_type, visible)
            intruder.write_bytes(b"CHUZHOY-FILE")
            return doc

        self.kompas.new_document = new_document
        with mock.patch.object(recipe_cli, "_connect", lambda args: self.kompas), \
                mock.patch.object(recipe_cli, "_make_store", lambda: self.store):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 1)
        self.assertIn("файлы уже есть", err)
        self.assertEqual(intruder.read_bytes(), b"CHUZHOY-FILE")  # чужой файл не тронут
        self.assertFalse((out_dir / "Втулка.mkga.json").exists())
        self.assertEqual(self.kompas.app7.Documents.Count, 0)
        self.assertEqual(self.documents[0].closed_with, 0)

    def test_build_refuses_symlink_output_folder_before_connecting(self):
        path = self.recipe_file()
        real = self.tmp / "real"
        real.mkdir()
        self.symlink(self.tmp / "Втулка", real, directory=True)
        with mock.patch.object(recipe_cli, "_connect",
                               lambda args: self.fail("КОМПАС не должен подключаться")):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 1)
        self.assertIn("символическая ссылка", err)
        self.assertEqual(list(real.iterdir()), [])

    def test_build_detects_symlink_output_folder_that_appeared_while_building(self):
        path = self.recipe_file()
        out_dir = self.tmp / "Втулка"
        real = self.tmp / "real"
        real.mkdir()
        create = self.kompas.new_document

        def new_document(doc_type, visible=True):
            doc = create(doc_type, visible)
            out_dir.rmdir()
            self.symlink(out_dir, real, directory=True)
            return doc

        self.kompas.new_document = new_document
        with mock.patch.object(recipe_cli, "_connect", lambda args: self.kompas), \
                mock.patch.object(recipe_cli, "_make_store", lambda: self.store):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 1)
        self.assertIn("символическая ссылка", err)
        self.assertEqual(list(real.iterdir()), [])
        self.assertEqual(self.kompas.app7.Documents.Count, 0)
        self.assertEqual(self.documents[0].closed_with, 0)

    def test_build_refuses_symlink_output_file_before_connecting(self):
        path = self.recipe_file()
        out_dir = self.tmp / "Втулка"
        out_dir.mkdir()
        target = self.tmp / "target.json"
        target.write_text("чужой файл", encoding="utf-8")
        self.symlink(out_dir / "Втулка.mkga.json", target)
        with mock.patch.object(recipe_cli, "_connect",
                               lambda args: self.fail("КОМПАС не должен подключаться")):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 1)
        self.assertIn("символическая ссылка", err)
        self.assertEqual(target.read_text(encoding="utf-8"), "чужой файл")

    def test_build_serializes_before_touching_kompas(self):
        path = self.recipe_file()

        def broken_text(recipe):
            raise RecipeError("рецепт нельзя записать")

        with mock.patch.object(recipe_cli, "to_text", broken_text), \
                mock.patch.object(recipe_cli, "_connect",
                                  lambda args: self.fail("КОМПАС не должен подключаться")):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 1)
        self.assertIn("нельзя записать", err)
        self.assertFalse((self.tmp / "Втулка").exists())

    def test_build_evaluates_expressions_before_touching_kompas(self):
        path = self.recipe_file(text=RECIPE_TEXT.replace('"depth": "L"', '"depth": "L/0"'))
        with mock.patch.object(recipe_cli, "_connect",
                               lambda args: self.fail("КОМПАС не должен подключаться")):
            rc, out, err = self.call(["recipe", "build", str(path)])
        self.assertEqual(rc, 1)
        self.assertIn("операция 2 (extrude)", err)
        self.assertFalse((self.tmp / "Втулка").exists())

    # --- schema ----------------------------------------------------------------------------
    def test_schema_candidates_include_source_wheel_and_exe(self):
        candidates = recipe_cli.schema_candidates()
        self.assertIn(ROOT / "docs" / "recipe.schema.json", candidates)
        data = sysconfig.get_path("data")
        if data:
            self.assertIn(Path(data) / "share" / "mkga" / "recipe.schema.json", candidates)
        with mock.patch.object(sys, "_MEIPASS", str(self.tmp), create=True):
            self.assertIn(self.tmp / "docs" / "recipe.schema.json", recipe_cli.schema_candidates())

    def test_schema_real_file_is_draft_2020_12(self):
        schema = ROOT / "docs" / "recipe.schema.json"
        with mock.patch.object(recipe_cli, "schema_candidates", lambda: [schema]):
            rc, out, err = self.call(["recipe", "schema"])
        self.assertEqual(rc, 0, err)
        self.assertIn("https://json-schema.org/draft/2020-12/schema", out)

    def test_schema_missing_is_clear_error(self):
        missing = self.tmp / "нет" / "recipe.schema.json"
        with mock.patch.object(recipe_cli, "schema_candidates", lambda: [missing]):
            rc, out, err = self.call(["recipe", "schema"])
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertIn("не найдена", err)
        self.assertIn("tools/mkga.spec", err)

    def test_schema_broken_json_is_reported(self):
        schema = self.tmp / "recipe.schema.json"
        schema.write_text("{это не json", encoding="utf-8")
        with mock.patch.object(recipe_cli, "schema_candidates", lambda: [schema]):
            rc, out, err = self.call(["recipe", "schema"])
        self.assertEqual(rc, 1)
        self.assertIn("повреждён", err)

    # --- интерфейс для __main__ ------------------------------------------------------------
    def test_register_sets_func_for_each_action(self):
        p = self.parser()
        self.assertIs(p.parse_args(["recipe", "validate", "x"]).func, recipe_cli._cmd_validate)
        self.assertIs(p.parse_args(["recipe", "build", "x"]).func, recipe_cli._cmd_build)
        self.assertIs(p.parse_args(["recipe", "schema"]).func, recipe_cli._cmd_schema)
        self.assertIs(p.parse_args(["recipe"]).func, recipe_cli.run)

    def test_run_dispatches_by_recipe_action(self):
        path = self.recipe_file()
        args = self.parser().parse_args(["recipe", "validate", str(path)])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = recipe_cli.run(args)
        self.assertEqual(rc, 0, err.getvalue())
        self.assertIn("OK: Втулка 20x6x20", out.getvalue())

    def test_run_without_action_explains_usage(self):
        args = self.parser().parse_args(["recipe"])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = recipe_cli.run(args)
        self.assertEqual(rc, 2)
        self.assertIn("recipe validate", err.getvalue())

    def test_build_options_are_parsed(self):
        args = self.parser().parse_args([
            "recipe", "build", "x.mkga.json", "--out", "куда", "--replace", "--fake-kompas",
        ])
        self.assertEqual(args.file, Path("x.mkga.json"))
        self.assertEqual(args.out, Path("куда"))
        self.assertTrue(args.replace)
        self.assertTrue(args.fake_kompas)


if __name__ == "__main__":
    unittest.main()
