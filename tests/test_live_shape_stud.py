"""ЖИВАЯ проверка формы «stud» (DIN 976-1): шпилька строится в КОМПАС, объём совпадает с расчётом, файл сохраняется.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_stud -v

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
class LiveStudTests(unittest.TestCase):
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

    def create(self, size, length, strength=None):
        from mkga_components.builder import Request, create_part
        std = self.catalog.standards["din-976"]
        return create_part(self.ctx, Request(std, size, length, self.folder, strength, open_after=False))

    def check_saved(self, result):
        from mkga.core import com_iface
        self.assertTrue(result.path.is_file())
        doc = self.k.app7.Documents.Open(str(result.path), False, False)
        try:
            props = {int(p.Id): p for p in com_iface.get(self.k.app7, "IPropertyMng", "GetProperties", doc)}
            import pythoncom
            from win32com.client import VARIANT
            value = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
            from_source = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
            com_iface.call(doc, "IPropertyKeeper", "GetPropertyValue", props[5], value, True, from_source)
            self.assertEqual(value.value, result.title)               # Наименование
            self.assertEqual(doc.TopPart.Threads.Count, 1)            # резьба по всей длине
        finally:
            doc.Close(0)

    def test_din976_m8x100(self):
        r = self.create("M8", 100)
        self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.assertEqual(r.path.name, "Шпилька DIN 976-1 - M8 x 100.m3d")
        self.assertEqual(r.title, "Шпилька резьбовая DIN 976-1 - M8 x 100")
        self.check_saved(r)

    def test_din976_m12x200_with_class(self):
        r = self.create("M12", 200, "8.8")
        self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.assertEqual(r.path.name, "Шпилька DIN 976-1 - M12 x 200 - 8.8.m3d")
        self.check_saved(r)

    def test_din976_m24x300(self):
        r = self.create("M24", 300)
        self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.check_saved(r)


if __name__ == "__main__":
    unittest.main()
