"""ЖИВАЯ проверка форм муфт «coupling_rigid», «coupling_oldham», «coupling_jaw», «coupling_jaw_seats».

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_coupling -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС; файлы пишутся только во временную папку. Объём
построенной детали сверяется с расчётом формы (у жёстких и кулачковых допуск 2e-3 формы: КОМПАС неточно считает массу
выреза винта поперёк цилиндра; у Олдхэма 1e-6, шипы в зазорах вырезаются выдавливанием на XOY и YOZ).
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveCouplingTests(unittest.TestCase):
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
        return create_part(self.ctx, Request(self.catalog.standards[std_id], size, None,
                                             Path(tempfile.mkdtemp(dir=self.folder)), open_after=False))

    def check_saved(self, result):
        from mkga.core import com_iface
        import pythoncom
        from win32com.client import VARIANT
        self.assertTrue(result.path.is_file())
        doc = self.k.app7.Documents.Open(str(result.path), False, False)
        try:
            props = {int(p.Id): p for p in com_iface.get(self.k.app7, "IPropertyMng", "GetProperties", doc)}
            value = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
            from_source = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
            com_iface.call(doc, "IPropertyKeeper", "GetPropertyValue", props[5], value, True, from_source)
            self.assertEqual(value.value, result.title)               # Наименование
            self.assertEqual(doc.TopPart.Threads.Count, 0)
        finally:
            doc.Close(0)

    def test_gn2264_rigid_couplings_build_with_the_exact_volume(self):
        std = self.catalog.standards["elesa-gn2264-coupling-rigid"]
        results = []
        for size in ("18 x 6", "42 x 20", "85 x 50"):
            with self.subTest(size=size):
                r = self.create("elesa-gn2264-coupling-rigid", size)
                results.append(r)
                names = std.names(size, None)
                self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                self.assertEqual(r.title, names.title)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 2e-3)
        self.check_saved(results[0])

    def test_jaw_couplings_build_with_the_exact_volume(self):
        for standard, size in (("ktr-rotex-gs-jaw", "24 (28-28)"), ("misumi-cpjc-jaw", "30 x 10-11")):
            with self.subTest(standard=standard, size=size):
                result = self.create(standard, size)
                names = self.catalog.standards[standard].names(size, None)
                self.assertEqual(result.path.name, names.file_stem + ".m3d")
                self.assertEqual(result.title, names.title)
                self.assertAlmostEqual(result.volume_mm3, result.expected_mm3, delta=result.expected_mm3 * 2e-3)
                self.assertTrue(result.path.is_file())

    def test_gn2243_oldham_couplings_build_with_the_exact_volume(self):
        std = self.catalog.standards["elesa-gn2243-coupling-jaw"]
        results = []
        for size in ("8 x 2-2", "20 x 6-8", "38 x 20-20"):
            with self.subTest(size=size):
                r = self.create("elesa-gn2243-coupling-jaw", size)
                results.append(r)
                names = std.names(size, None)
                self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                self.assertEqual(r.title, names.title)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.check_saved(results[1])


if __name__ == "__main__":
    unittest.main()
