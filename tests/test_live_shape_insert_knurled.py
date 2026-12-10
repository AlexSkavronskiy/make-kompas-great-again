"""ЖИВАЯ проверка вплавляемой резьбовой вставки (insert-heatset): деталь строится в КОМПАС, объём сверяется с расчётом,
файл сохраняется и открывается заново.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_insert_knurled -v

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
class LiveInsertKnurledTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga_components import drawing  # noqa: F401  (грузим чертежи раньше форм: см. тест без КОМПАС)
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
        return create_part(self.ctx, Request(self.catalog.standards["insert-heatset"], size, None, self.folder,
                                             open_after=False))

    def test_inserts_build_with_exact_volume(self):
        for size in ("M2 x 2.5", "M4 x 6.4", "M8 x 12.7"):
            with self.subTest(size=size):
                result = self.create(size)
                self.assertAlmostEqual(result.volume_mm3, result.expected_mm3, delta=result.expected_mm3 * 1e-6)
                self.assertTrue(result.path.is_file())

    def test_saved_insert_keeps_its_title_and_has_one_thread(self):
        from mkga.core import com_iface
        import pythoncom
        from win32com.client import VARIANT

        result = self.create("M4 x 6.4")
        self.assertTrue(result.path.is_file())
        doc = self.k.app7.Documents.Open(str(result.path), False, False)
        try:
            props = {int(p.Id): p for p in com_iface.get(self.k.app7, "IPropertyMng", "GetProperties", doc)}
            value = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
            from_source = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
            com_iface.call(doc, "IPropertyKeeper", "GetPropertyValue", props[5], value, True, from_source)
            self.assertEqual(value.value, result.title)
            self.assertEqual(doc.TopPart.Threads.Count, 1)
        finally:
            doc.Close(0)


if __name__ == "__main__":
    unittest.main()
