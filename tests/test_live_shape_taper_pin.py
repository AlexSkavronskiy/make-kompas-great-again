"""ЖИВАЯ проверка конического штифта ISO 2339: деталь строится в КОМПАС, объём сверяется с расчётом, файл сохраняется.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_taper_pin -v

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
class LiveTaperPinTests(unittest.TestCase):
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
        self.assertEqual(self.k.app7.Documents.Count, self.count)

    def create(self, size, length):
        from mkga_components.builder import Request, create_part
        return create_part(self.ctx, Request(self.catalog.standards["iso-2339"], size, length, self.folder,
                                             open_after=False))

    def read_property(self, doc, props, pid):
        from mkga.core import com_iface
        import pythoncom
        from win32com.client import VARIANT
        value = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
        from_source = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
        com_iface.call(doc, "IPropertyKeeper", "GetPropertyValue", props[pid], value, True, from_source)
        return value.value

    def test_taper_pins_build_with_exact_volume(self):
        for size, length in (("Ø3", 20), ("Ø8", 50), ("Ø16", 100)):
            with self.subTest(size=size, length=length):
                r = self.create(size, length)
                self.assertTrue(r.path.is_file())
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)

    def test_saved_part_has_the_right_names_and_no_thread(self):
        from mkga.core import com_iface
        r = self.create("Ø8", 50)
        self.assertEqual(r.path.name, "Штифт ISO 2339 - Ø8 x 50.m3d")
        self.assertEqual(r.title, "Штифт конический ISO 2339 - Ø8 x 50")
        doc = self.k.app7.Documents.Open(str(r.path), False, False)
        try:
            props = {int(p.Id): p for p in com_iface.get(self.k.app7, "IPropertyMng", "GetProperties", doc)}
            self.assertEqual(self.read_property(doc, props, 5), r.title)           # Наименование
            self.assertEqual(self.read_property(doc, props, 14), "Стандартное изделие")  # Тип объекта
            self.assertEqual(doc.TopPart.Threads.Count, 0)
        finally:
            doc.Close(0)


if __name__ == "__main__":
    unittest.main()
