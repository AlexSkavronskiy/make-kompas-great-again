"""ЖИВАЯ проверка форм «washer_tab» (DIN 93) и шайб DIN 6798 A/J: деталь строится в КОМПАС, объём совпадает с
расчётом, файл сохраняется.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_tab_washer -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС. Файлы пишутся только во временную папку.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveTabWasherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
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

    def create(self, std_id, size, length=None):
        from mkga_components.builder import Request, create_part
        std = self.catalog.standards[std_id]
        return create_part(self.ctx, Request(std, size, length, self.folder, open_after=False))

    def check_saved(self, result, threads=0):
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
            self.assertEqual(doc.TopPart.Threads.Count, threads)
        finally:
            doc.Close(0)

    def test_din93_tab_washers(self):
        for size in ("M3", "M8", "M24"):
            with self.subTest(size=size):
                r = self.create("din-93", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.folder = Path(tempfile.mkdtemp(dir=self.__class__.folder))   # тот же типоразмер ещё раз: новая папка
        r = self.create("din-93", "M8")
        self.assertEqual(r.path.name, "Шайба DIN 93 - M8.m3d")
        self.assertEqual(r.title, "Шайба стопорная с лапкой DIN 93 - M8")
        self.check_saved(r)

    def test_din6798_a_washers(self):
        for size in ("M3", "M8", "M16"):
            with self.subTest(size=size):
                r = self.create("din-6798-a", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.folder = Path(tempfile.mkdtemp(dir=self.__class__.folder))   # тот же типоразмер ещё раз: новая папка
        r = self.create("din-6798-a", "M8")
        self.assertEqual(r.path.name, "Шайба DIN 6798 A - M8.m3d")
        self.assertEqual(r.title, "Шайба зубчатая с наружными зубьями DIN 6798 A - M8")
        self.check_saved(r)

    def test_din6798_j_washers(self):
        for size in ("M3", "M10", "M24"):
            with self.subTest(size=size):
                r = self.create("din-6798-j", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.folder = Path(tempfile.mkdtemp(dir=self.__class__.folder))   # тот же типоразмер ещё раз: новая папка
        r = self.create("din-6798-j", "M12")
        self.assertEqual(r.path.name, "Шайба DIN 6798 J - M12.m3d")
        self.assertEqual(r.title, "Шайба зубчатая с внутренними зубьями DIN 6798 J - M12")
        self.check_saved(r)


if __name__ == "__main__":
    unittest.main()
