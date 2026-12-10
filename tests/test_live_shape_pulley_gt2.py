"""ЖИВАЯ проверка формы «pulley_gt2» (шкив зубчатый GT2): деталь строится в КОМПАС, объём совпадает с расчётом, файл сохраняется.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_pulley_gt2 -v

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
class LivePulleyGT2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
        from tests.test_shape_pulley_gt2 import register_extra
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
        self.assertEqual(self.k.app7.Documents.Count, self.count)

    def create(self, std_id, size):
        from mkga_components.builder import Request, create_part
        std = self.catalog.standards[std_id]
        return create_part(self.ctx, Request(std, size, None, Path(tempfile.mkdtemp(dir=self.folder)), open_after=False))

    def test_pulley_sizes_build_with_the_exact_volume(self):
        std = self.catalog.standards["pulley-gt2"]
        for size in ("16T вал 5", "20T вал 8", "40T вал 8"):
            with self.subTest(size=size):
                r = self.create("pulley-gt2", size)
                names = std.names(size)
                self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                self.assertEqual(r.title, names.title)
                # КОМПАС неточен на пересечении цилиндров отверстий под винты и ступицы (~1e-3): volume_tol = 2e-3
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 2e-3)

    def test_pulley_with_hub_has_two_set_screw_threads(self):
        r = self.create("pulley-gt2", "20T вал 8")
        doc = self.k.app7.Documents.Open(str(r.path), False, False)
        try:
            self.assertEqual(doc.TopPart.Threads.Count, 2)   # два отверстия под винты M3
        finally:
            doc.Close(0)

    def test_ldo_idler_builds_with_the_exact_volume(self):
        std = self.catalog.standards["ldo-gt2-toothed-idler"]
        for size in std.size_labels:
            with self.subTest(size=size):
                r = self.create("ldo-gt2-toothed-idler", size)
                self.assertEqual(r.path.name, f"Ролик натяжной GT2 {size}.m3d")
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)


if __name__ == "__main__":
    unittest.main()
