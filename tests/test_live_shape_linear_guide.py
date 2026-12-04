"""ЖИВАЯ проверка форм «рельс» и «каретка» линейной направляющей HIWIN.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_linear_guide -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС; файлы пишутся только во временную папку.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"


def register_extra():
    """Подключить формы модуля, пока оркестратор не добавил его в shapes.EXTRA_MODULES."""
    import importlib
    from mkga_components import drawing, shapes
    module = importlib.import_module("mkga_components.shape_linear_guide")
    for shape_id, shape in module.SHAPES.items():
        if shape_id not in shapes.SHAPES:
            shapes.SHAPES[shape_id] = shape
    drawing.DRAWERS.update(module.DRAWERS)
    drawing.LEGENDS.update(module.LEGENDS)


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveLinearGuideTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga_components.catalog import load_catalog

        register_extra()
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

    def create(self, std_id, size, length=None):
        from mkga_components.builder import Request, create_part
        return create_part(self.ctx, Request(self.catalog.standards[std_id], size, length, Path(tempfile.mkdtemp(dir=self.folder)),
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
            self.assertEqual(doc.TopPart.Threads.Count, 0)
        finally:
            doc.Close(0)

    def test_rails_build_with_the_exact_volume(self):
        for std_id, size, length in (("hiwin-hgr-rail", "HGR20", 550), ("hiwin-hgr-rail", "HGR35", 1000),
                                     ("hiwin-mgn-rail", "MGN12", 300)):
            with self.subTest(standard=std_id, size=size, length=length):
                r = self.create(std_id, size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        r = self.create("hiwin-hgr-rail", "HGR20", 550)
        self.assertEqual(r.path.name, "Рельс HIWIN HGR - HGR20 x 550.m3d")
        self.check_saved(r)

    def test_blocks_build_with_the_exact_volume(self):
        for std_id, size in (("hiwin-hgh-block", "HGH25CA"), ("hiwin-hgw-block", "HGW20CC"),
                             ("hiwin-mgn-block", "MGN12H")):
            with self.subTest(standard=std_id, size=size):
                r = self.create(std_id, size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        r = self.create("hiwin-hgh-block", "HGH25CA")
        self.assertEqual(r.path.name, "Каретка HIWIN HGH - HGH25CA.m3d")
        self.check_saved(r)


if __name__ == "__main__":
    unittest.main()
