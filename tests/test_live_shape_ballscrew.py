"""ЖИВАЯ проверка форм «ballscrew_nut» и «screw_support_bk»: детали строятся в КОМПАС, объём совпадает с расчётом.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_ballscrew -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС; файлы пишутся только во временную папку.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveBallscrewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
        from tests.test_shape_ballscrew import register_extra
        register_extra()
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga_components.catalog import load_catalog

        cls.k = connect()
        cls.catalog = load_catalog(MOD_DIR / "data")
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.folder = Path(cls._tmp.name)
        cls.ctx = ModContext(mod_dir=MOD_DIR, data_dir=cls.folder / "data", connect=lambda: cls.k, mod_id="components",
                             backups=BackupStore(cls.folder / "store"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        sys.path.remove(str(MOD_DIR))

    def setUp(self):
        self.count = self.k.app7.Documents.Count
        self.folder = Path(tempfile.mkdtemp(dir=self.__class__.folder))

    def tearDown(self):
        self.assertEqual(self.k.app7.Documents.Count, self.count)     # тест не оставил документов

    def create(self, std_id, size):
        from mkga_components.builder import Request, create_part
        return create_part(self.ctx, Request(self.catalog.standards[std_id], size, None, Path(tempfile.mkdtemp(dir=self.folder)),
                                             open_after=False))

    def check_saved(self, result):
        from mkga.core import com_iface
        import pythoncom
        from win32com.client import VARIANT
        self.assertTrue(result.path.is_file())
        doc = self.k.app7.Documents.Open(str(result.path), False, False)
        try:
            props = {int(p.Id): p for p in com_iface.get(self.k.app7, "IPropertyMng", "GetProperties", doc)}
            value = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
            from_source = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
            com_iface.call(doc, "IPropertyKeeper", "GetPropertyValue", props[5], value, True, from_source)
            self.assertEqual(value.value, result.title)               # Наименование
            self.assertEqual(doc.TopPart.Threads.Count, 0)
        finally:
            doc.Close(0)

    def test_ballscrew_nuts_build_with_the_exact_volume(self):
        cases = (("hiwin-fsi-ballscrew-nut", "SFU1605 (R16-5T3)"),
                 ("hiwin-fsi-ballscrew-nut", "R25-10T4-FSI"),
                 ("hiwin-din69051-ballscrew-nut", "R20-05K4-FSCDIN"),
                 ("hiwin-din69051-ballscrew-nut", "R25-10K4-FSCDIN"))
        results = []
        for std_id, size in cases:
            std = self.catalog.standards[std_id]
            with self.subTest(standard=std_id, size=size):
                r = self.create(std_id, size)
                results.append(r)
                names = std.names(size, None)
                self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                self.assertEqual(r.title, names.title)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.check_saved(results[0])

    def test_screw_supports_build_with_the_exact_volume(self):
        cases = (("tbi-bk-support-unit", "BK10"), ("tbi-bk-support-unit", "BK40"),
                 ("thk-bf-support-unit", "BF12"), ("thk-bf-support-unit", "BF40"))
        results = []
        for std_id, size in cases:
            std = self.catalog.standards[std_id]
            with self.subTest(standard=std_id, size=size):
                r = self.create(std_id, size)
                results.append(r)
                names = std.names(size, None)
                self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                self.assertEqual(r.title, names.title)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.check_saved(results[0])


if __name__ == "__main__":
    unittest.main()
