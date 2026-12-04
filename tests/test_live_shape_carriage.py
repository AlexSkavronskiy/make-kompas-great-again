"""ЖИВАЯ проверка формы DIN 603 (болт с полукруглой головкой и квадратным подголовком).

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_carriage -v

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
class LiveCarriageTests(unittest.TestCase):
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
        return create_part(self.ctx, Request(self.catalog.standards["din-603"], size, length, self.folder,
                                             open_after=False))

    def reopen(self, path):
        from mkga.core import com_iface
        doc = self.k.app7.Documents.Open(str(path), False, False)
        props = {int(p.Id): p for p in com_iface.get(self.k.app7, "IPropertyMng", "GetProperties", doc)}
        return doc, props

    def read_property(self, doc, props, pid):
        from mkga.core import com_iface
        import pythoncom
        from win32com.client import VARIANT
        value = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
        from_source = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
        com_iface.call(doc, "IPropertyKeeper", "GetPropertyValue", props[pid], value, True, from_source)
        return value.value

    def check_saved(self, result):
        self.assertTrue(result.path.is_file())
        doc, props = self.reopen(result.path)
        try:
            self.assertEqual(self.read_property(doc, props, 5), result.title)
            self.assertEqual(self.read_property(doc, props, 14), "Стандартное изделие")
            self.assertEqual(doc.TopPart.Threads.Count, 1)
        finally:
            doc.Close(0)

    def test_din603_sizes_build_with_the_exact_volume(self):
        for size, length in (("M5", 30), ("M8", 50), ("M16", 100)):
            with self.subTest(size=size, length=length):
                r = self.create(size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)

    def test_din603_saved_part_keeps_name_and_thread(self):
        r = self.create("M8", 50)
        self.assertEqual(r.path.name, "Болт DIN 603 - M8 x 50.m3d")
        self.check_saved(r)


if __name__ == "__main__":
    unittest.main()
