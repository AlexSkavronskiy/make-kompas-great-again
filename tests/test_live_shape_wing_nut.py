"""ЖИВАЯ проверка формы «Гайка барашковая» DIN 315: деталь строится в КОМПАС, объём сверяется с расчётом, файл
сохраняется и открывается заново.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_wing_nut -v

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
class LiveWingNutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
        import mkga_components.drawing  # noqa: F401  (первым: drawing обходит EXTRA_MODULES при загрузке)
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
        std = self.catalog.standards["din-315"]
        return create_part(self.ctx, Request(std, size, None, self.folder, open_after=False))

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

    def test_sizes_build_and_the_volume_matches(self):
        for size in ("M6", "M12", "M20"):
            with self.subTest(size=size):
                r = self.create(size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
                self.assertTrue(r.path.is_file())

    def test_name_title_object_type_and_thread_are_saved(self):
        r = self.create("M8")
        self.assertEqual(r.path.name, "Гайка DIN 315 - M8.m3d")
        self.assertEqual(r.title, "Гайка барашковая DIN 315 - M8")
        doc, props = self.reopen(r.path)
        try:
            self.assertEqual(self.read_property(doc, props, 5), r.title)               # Наименование
            self.assertEqual(self.read_property(doc, props, 14), "Стандартное изделие")
            self.assertEqual(doc.TopPart.Threads.Count, 1)                             # условная резьба
        finally:
            doc.Close(0)


if __name__ == "__main__":
    unittest.main()
