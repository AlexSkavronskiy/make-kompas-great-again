"""ЖИВАЯ проверка рым-болта DIN 580 (eye_bolt): построение, объём, сохранение и свойства.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_eye_bolt -v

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
class LiveEyeBoltTests(unittest.TestCase):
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

    def create(self, size):
        from mkga_components.builder import Request, create_part
        return create_part(self.ctx, Request(self.catalog.standards["din-580"], size, None, self.folder,
                                             open_after=False))

    def read_property(self, doc, props, pid):
        from mkga.core import com_iface
        import pythoncom
        from win32com.client import VARIANT
        value = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
        from_source = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
        com_iface.call(doc, "IPropertyKeeper", "GetPropertyValue", props[pid], value, True, from_source)
        return value.value

    def test_din580_sizes_are_built_and_the_volume_matches(self):
        for size in ("M6", "M12", "M24"):
            with self.subTest(size=size):
                r = self.create(size)
                self.assertTrue(r.path.is_file())
                self.assertEqual(r.path.name, f"Рым-болт DIN 580 - {size}.m3d")
                self.assertEqual(r.title, f"Рым-болт DIN 580 - {size}")
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)

    def test_saved_part_has_title_type_and_thread(self):
        from mkga.core import com_iface
        r = self.create("M8")
        doc = self.k.app7.Documents.Open(str(r.path), False, False)
        try:
            props = {int(p.Id): p for p in com_iface.get(self.k.app7, "IPropertyMng", "GetProperties", doc)}
            self.assertEqual(self.read_property(doc, props, 5), "Рым-болт DIN 580 - M8")
            self.assertEqual(self.read_property(doc, props, 14), "Стандартное изделие")
            self.assertEqual(doc.TopPart.Threads.Count, 1)
        finally:
            doc.Close(0)


if __name__ == "__main__":
    unittest.main()
