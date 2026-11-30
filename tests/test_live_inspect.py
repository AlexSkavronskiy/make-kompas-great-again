"""ЖИВАЯ проверка чтения детали: сводка (`summarize`) и картинка (`render_image`) без показа окна.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_inspect -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС. Тест строит СВОЮ деталь (цилиндр R10 x 20 со сквозным
отверстием R3), сохраняет её во временную папку через сессию отката (`BackupStore` + `Part.save_as`), закрывает и читает
файл с диска: документы пользователя не трогаются, активный документ КОМПАСа не меняется. Проверено на КОМПАС-3D v25
(30.11.2026); на v24 прогон делает человек (docs/COMPATIBILITY.md).
"""

import math
import os
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
VOLUME = math.pi * (10 ** 2 - 3 ** 2) * 20          # цилиндр R10 x 20 со сквозным отверстием R3
BBOX = (-10.0, -10.0, 0.0, 10.0, 10.0, 20.0)


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveInspectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        cls.k = connect()
        cls._tmp = tempfile.TemporaryDirectory(prefix="mkga-live-inspect-", ignore_cleanup_errors=True)
        cls.folder = Path(cls._tmp.name)
        cls.store = BackupStore(cls.folder / "backups", trash=lambda p: p.unlink())

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.count = self.k.app7.Documents.Count

    def tearDown(self):
        # скрытый документ не оставлен открытым, документы пользователя не закрыты
        self.assertEqual(self.k.app7.Documents.Count, self.count)

    # --- помощники -------------------------------------------------------------------------------
    def saved_sample(self, name: str = "образец.m3d") -> Path:
        """Построить цилиндр R10 x 20 с отверстием R3, сохранить в новую папку и закрыть документ."""
        from mkga.core.model3d import Part

        folder = Path(tempfile.mkdtemp(dir=self.folder))
        target = folder / name
        with Part.new(self.k) as part:
            with part.sketch("XOY") as sk:
                sk.circle(0, 0, 10)
            part.extrude(sk, 20)
            with part.sketch("XOY") as hole:
                hole.circle(0, 0, 3)
            part.cut_extrude(hole, direction="both")
            part.verify_volume(VOLUME, 1e-6)
            # Своя деталь в свою временную папку: запись только через сессию отката (Part.save_as -> Kompas.save_as).
            with self.store.begin("live-inspect", "сохранить образец") as session:
                part.save_as(session, target)
        self.assertTrue(target.is_file())
        return target

    # --- сводка ----------------------------------------------------------------------------------
    def test_summarize_reads_a_saved_part_without_changing_the_documents(self):
        from mkga.core.inspect3d import summarize

        path = self.saved_sample()
        summary = summarize(self.k, path)

        self.assertEqual(summary["schema"], 1)
        self.assertEqual(summary["file"], path.name)
        self.assertGreaterEqual(len(summary["kompas_version"]), 2)
        self.assertAlmostEqual(summary["volume_mm3"], VOLUME, delta=VOLUME * 1e-6)
        self.assertGreater(summary["mass_g"], 0.0)
        self.assertEqual(len(summary["bbox_mm"]), 6)
        for got, want in zip(summary["bbox_mm"], BBOX):
            self.assertAlmostEqual(got, want, delta=1e-6)

        props = summary["props"]
        self.assertEqual(set(props), {"title", "marking", "material", "density_g_cm3", "spec_section"})
        self.assertGreater(props["density_g_cm3"], 0.0)
        # масса и объём согласованы с плотностью из сводки (масса в граммах, плотность г/см3)
        self.assertAlmostEqual(summary["mass_g"], summary["volume_mm3"] * props["density_g_cm3"] / 1000.0,
                               delta=summary["mass_g"] * 1e-6)

        self.assertIsInstance(summary["variables"], list)

    def test_summary_tree_has_two_sketches_and_two_extrusions_in_order(self):
        from mkga.core.inspect3d import summarize

        tree = summarize(self.k, self.saved_sample())["tree"]

        self.assertEqual([item["kind"] for item in tree], ["sketch", "extrusion", "sketch", "extrusion"])
        first, boss, hole_sketch, cut = tree
        # Имена элементов в разных версиях и языках КОМПАСа отличаются, поэтому проверяем не точный текст,
        # а то, что имена есть и у двух эскизов и двух операций они разные (порядок задаёт дерево).
        self.assertTrue(all(item["name"] for item in tree))
        self.assertNotEqual(first["name"], hole_sketch["name"])
        self.assertNotEqual(boss["name"], cut["name"])
        self.assertIn("XOY", first["plane"])              # тип берётся из коллекции, а не из FeatureType
        self.assertIn("XOY", hole_sketch["plane"])
        self.assertEqual(boss["result"], 1)                # 1 тело
        self.assertEqual(cut["result"], 2)                 # 2 вырез
        # Как в исходном исследовании (tools/probe_ai_api.py): операция ссылается на эскиз по имени.
        self.assertEqual(boss["sketch"]["name"], first["name"])
        self.assertEqual(cut["sketch"]["name"], hole_sketch["name"])

    def test_summarize_does_not_change_the_active_document(self):
        from mkga.core.inspect3d import summarize

        path = self.saved_sample()
        before = self.k.app7.ActiveDocument
        summarize(self.k, path)
        self.assertEqual(self.k.app7.ActiveDocument, before)

    def test_summarize_refuses_a_document_that_is_already_open(self):
        from mkga.core.inspect3d import summarize
        from mkga.core.kompas import KompasError

        path = self.saved_sample()
        doc = self.k.app7.Documents.Open(str(path), False, True)      # «пользователь открыл деталь»
        try:
            with self.assertRaises(KompasError) as cm:
                summarize(self.k, path)
            self.assertIn("открыт", str(cm.exception).lower())
        finally:
            doc.Close(0)                                              # свой документ закрываем сами

    def test_summarize_reports_a_missing_file(self):
        from mkga.core.inspect3d import summarize
        from mkga.core.kompas import KompasError

        with self.assertRaises(KompasError):
            summarize(self.k, self.folder / "нет-такого-файла.m3d")
        self.assertEqual(self.k.app7.Documents.Count, self.count)

    # --- картинка --------------------------------------------------------------------------------
    def test_render_image_png_and_jpg_without_showing_a_window(self):
        from mkga.core.inspect3d import render_image

        path = self.saved_sample()
        folder = path.parent
        before = self.k.app7.ActiveDocument                      # активный документ не переключается
        png = folder / "вид.png"
        # Своя сессия во временном хранилище теста: без неё картинка попала бы в настоящую историю MKGA.
        with self.store.begin("live-inspect", "картинка PNG") as session:
            render_image(self.k, path, png, fmt="png", dpi=150, session=session)
        self.assertTrue(png.is_file())
        self.assertGreater(png.stat().st_size, 2000)                     # PNG простой детали ~12 КБ
        self.assertEqual(png.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")     # формат задаёт поле format, а не расширение

        jpg = folder / "вид.jpg"
        with self.store.begin("live-inspect", "картинка JPG") as session:
            render_image(self.k, path, jpg, fmt="jpg", session=session)
        self.assertTrue(jpg.is_file())
        self.assertGreater(jpg.stat().st_size, 1000)
        self.assertEqual(jpg.read_bytes()[:2], b"\xff\xd8")              # JPEG: SOI
        self.assertEqual(self.k.app7.ActiveDocument, before)

    def test_render_image_refuses_a_document_that_is_already_open(self):
        from mkga.core.inspect3d import render_image
        from mkga.core.kompas import KompasError

        path = self.saved_sample()
        doc = self.k.app7.Documents.Open(str(path), False, True)
        try:
            with self.assertRaises(KompasError) as cm:
                with self.store.begin("live-inspect", "картинка открытого") as session:
                    render_image(self.k, path, path.parent / "вид.png", session=session)
            self.assertIn("открыт", str(cm.exception).lower())
            self.assertFalse((path.parent / "вид.png").exists())
        finally:
            doc.Close(0)

    def test_render_image_reports_a_missing_file(self):
        from mkga.core.inspect3d import render_image
        from mkga.core.kompas import KompasError

        target = Path(tempfile.mkdtemp(dir=self.folder)) / "вид.png"
        with self.assertRaises(KompasError):
            with self.store.begin("live-inspect", "картинка без файла") as session:
                render_image(self.k, self.folder / "нет-такого-файла.m3d", target, session=session)
        self.assertFalse(target.exists())
        self.assertEqual(self.k.app7.Documents.Count, self.count)


if __name__ == "__main__":
    unittest.main()
