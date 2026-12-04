"""ЖИВАЯ проверка форм линейных подшипников SAMICK LM/LMF и вала SF: деталь строится в КОМПАС, объём совпадает
с расчётом, файл сохраняется и «Наименование» читается обратно.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_linear_bushing -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС. Файлы пишутся только во временную папку.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"


def register_extra():
    """Формы должны быть в SHAPES до загрузки каталога (пока модуль не добавлен в shapes.EXTRA_MODULES)."""
    import importlib
    from mkga_components import drawing, shapes
    module = importlib.import_module("mkga_components.shape_linear_bushing")
    for shape_id, shape in module.SHAPES.items():
        if shape_id not in shapes.SHAPES:
            shapes.SHAPES[shape_id] = shape
    drawing.DRAWERS.update(module.DRAWERS)
    drawing.LEGENDS.update(module.LEGENDS)


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveLinearBushingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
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

    def create(self, std_id, size, length=None):
        from mkga_components.builder import Request, create_part
        std = self.catalog.standards[std_id]
        return create_part(self.ctx, Request(std, size, length, Path(tempfile.mkdtemp(dir=self.folder)), open_after=False))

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
            self.assertEqual(doc.TopPart.Threads.Count, 0)            # резьбы нет
        finally:
            doc.Close(0)

    def test_lm_bushings(self):
        for size in ("LM8UU", "LM25UU", "LM80UU"):
            with self.subTest(size=size):
                r = self.create("samick-lm-bushing", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        r = self.create("samick-lm-bushing", "LM8UU")
        self.assertEqual(r.path.name, "Подшипник линейный SAMICK LM - LM8UU.m3d")
        self.assertEqual(r.title, "Подшипник линейный SAMICK LM - LM8UU")
        self.check_saved(r)

    def test_lm_flange_bushings(self):
        for size in ("LMF8UU", "LMF30UU", "LMF80UU"):
            with self.subTest(size=size):
                r = self.create("samick-lmf-flange", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        r = self.create("samick-lmf-flange", "LMF8UU")
        self.assertEqual(r.path.name, "Подшипник линейный фланцевый SAMICK LMF - LMF8UU.m3d")
        self.assertEqual(r.title, "Подшипник линейный фланцевый SAMICK LMF - LMF8UU")
        self.check_saved(r)

    def test_sf_shafts(self):
        for size, length in (("SF8", 500), ("SF25", 1000), ("SF80", 3000)):
            with self.subTest(size=size, length=length):
                r = self.create("samick-sf-shaft", size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        r = self.create("samick-sf-shaft", "SF8", 500)
        self.assertEqual(r.path.name, "Вал линейный SAMICK SF - SF8 x 500.m3d")
        self.assertEqual(r.title, "Вал линейный цилиндрический SAMICK SF - SF8 x 500")
        self.check_saved(r)


if __name__ == "__main__":
    unittest.main()
