"""ЖИВАЯ проверка форм C04 «опора вала SK» и «опора вала SHF».

Детали строятся в КОМПАС, объём сверяется с расчётом (допуск 1e-6: только призмы и цилиндры), файл сохраняется,
открывается заново, читаются «Наименование», раздел спецификации (30, прочие изделия) и отсутствие резьбы.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_shaft_support -v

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
class LiveShaftSupportTests(unittest.TestCase):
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

    def create(self, std_id, size):
        from mkga_components.builder import Request, create_part
        return create_part(self.ctx, Request(self.catalog.standards[std_id], size, None, Path(tempfile.mkdtemp(dir=self.folder)),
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
        from mkga.core import com_iface
        self.assertTrue(result.path.is_file())
        doc, props = self.reopen(result.path)
        try:
            self.assertEqual(self.read_property(doc, props, 5), result.title)
            self.assertEqual(doc.TopPart.Threads.Count, 0)
            xml = com_iface.get(doc, "IPropertyKeeper", "Properties")
            self.assertIn('id="SPCSection" value="30"', xml)          # прочие изделия
        finally:
            doc.Close(0)

    def test_sk_shaft_supports(self):
        for size in ("SK8", "SK16", "SK40"):
            with self.subTest(size=size):
                r = self.create("shaft-support-sk", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.folder = Path(tempfile.mkdtemp(dir=self.__class__.folder))   # тот же типоразмер ещё раз: новая папка
        r = self.create("shaft-support-sk", "SK8")
        self.assertEqual(r.path.name, "Опора вала SK - SK8.m3d")
        self.assertEqual(r.title, "Опора вала стальная с зажимом (Т-образная) SK - SK8")
        self.check_saved(r)

    def test_shf_shaft_supports(self):
        for size in ("SHF10", "SHF20", "SHF40"):
            with self.subTest(size=size):
                r = self.create("shaft-support-shf", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.folder = Path(tempfile.mkdtemp(dir=self.__class__.folder))   # тот же типоразмер ещё раз: новая папка
        r = self.create("shaft-support-shf", "SHF10")
        self.assertEqual(r.path.name, "Опора вала SHF - SHF10.m3d")
        self.assertEqual(r.title, "Опора вала фланцевая стальная с зажимом SHF - SHF10")
        self.check_saved(r)


if __name__ == "__main__":
    unittest.main()
