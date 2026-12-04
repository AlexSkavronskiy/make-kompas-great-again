"""ЖИВАЯ проверка формы «lead_nut_flange» (гайка ходовая фланцевая Tr8x8(P2)).

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_lead_nut -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС. Файлы пишутся только во временную папку.
В источнике только один типоразмер, поэтому проверяется он (в двух исполнениях варианта «латунь»).
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"
STANDARD_ID = "lead-nut-t8-flange"
SIZE = "Tr8x8(P2)"


def _register_extra():
    """Подключить форму, пока модуля нет в shapes.EXTRA_MODULES (после добавления ничего не меняет)."""
    import importlib
    from mkga_components import drawing, shapes
    module = importlib.import_module("mkga_components.shape_lead_nut")
    for shape_id, shape in module.SHAPES.items():
        if shape_id not in shapes.SHAPES:
            shapes.SHAPES[shape_id] = shape
    drawing.DRAWERS.update(module.DRAWERS)
    drawing.LEGENDS.update(module.LEGENDS)


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveLeadNutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga_components.catalog import load_catalog

        cls.k = connect()
        _register_extra()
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

    def create(self, variant=None, folder=None):
        from mkga_components.builder import Request, create_part
        return create_part(self.ctx, Request(self.catalog.standards[STANDARD_ID], SIZE, None, folder or self.folder,
                                             variant=variant, open_after=False))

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

    def test_part_builds_and_volume_matches(self):
        r = self.create()
        self.assertTrue(r.path.is_file())
        self.assertEqual(r.path.name, "Гайка Tr8x8 (P2).m3d")
        self.assertEqual(r.title, "Гайка ходовая фланцевая латунная Tr8x8 (P2)")
        self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)

    def test_explicit_brass_variant_builds_the_same_part(self):
        folder = Path(tempfile.mkdtemp(dir=self.__class__.folder))
        r = self.create(variant="латунь", folder=folder)
        self.assertTrue(r.path.is_file())
        self.assertEqual(r.path.name, "Гайка Tr8x8 (P2).m3d")
        self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)

    def test_saved_part_has_title_thread_density_colour_and_other_section(self):
        from mkga.core import com_iface
        r = self.create()
        doc, props = self.reopen(r.path)
        try:
            self.assertEqual(self.read_property(doc, props, 5), r.title)          # Наименование
            self.assertEqual(doc.TopPart.Threads.Count, 1)                        # условная резьба
            self.assertAlmostEqual(float(doc.TopPart.Density), 8.5, places=6)     # латунь
            expected_bgr = 0xB0 | (0x8D << 8) | (0x57 << 16)
            self.assertEqual(int(com_iface.get(doc.TopPart, "IColorParam7", "Color")), expected_bgr)
            self.assertIn('id="SPCSection" value="30"', com_iface.get(doc, "IPropertyKeeper", "Properties"))
        finally:
            doc.Close(0)


if __name__ == "__main__":
    unittest.main()
