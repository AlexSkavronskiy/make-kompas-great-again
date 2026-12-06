"""ЖИВАЯ проверка форм пневмофитингов C07 0.16.0: прямой и угловой с внутренней резьбой (PISCO PCF, PLF, Festo QSF)
и гребёнка (PISCO PKG). Каждая форма строится в КОМПАС из настоящих таблиц, объём сверяется с расчётом, файл
сохраняется.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_fit_female -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС. Файлы пишутся только во временную папку.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_shape_fit_female import make_catalog

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"

LIVE_CASES = (
    ("pisco-pcf-female", "4 M5"),          # гнездо заходит в шестигранник
    ("pisco-pcf-female", "12 Rc1/2"),
    ("festo-qsf-female", "6 G1/4"),
    ("pisco-plf-female-elbow", "4 M5"),
    ("pisco-plf-female-elbow", "10 Rc1/4"),
    ("pisco-pkg-manifold", "6-4"),         # отводы касаются друг друга (p = D2)
    ("pisco-pkg-manifold", "10-6"),
)


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveFitFemaleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext

        cls.k = connect()
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(cls._tmp.name)
        cls.catalog = make_catalog(root)
        cls.folder = root / "parts"
        cls.folder.mkdir()
        cls.ctx = ModContext(mod_dir=MOD_DIR, data_dir=root / "data", connect=lambda: cls.k, mod_id="components",
                             backups=BackupStore(root / "store"))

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
        std = self.catalog.standards[std_id]
        return create_part(self.ctx, Request(std, size, None, self.folder, open_after=False))

    def test_every_shape_builds_with_exact_volume_and_saves_the_part(self):
        for std_id, size in LIVE_CASES:
            std = self.catalog.standards[std_id]
            with self.subTest(standard=std_id, size=size):
                r = self.create(std_id, size)
                self.assertTrue(r.path.is_file())
                # без выбранного варианта builder берёт первый цвет таблицы, и он входит в имя (как у каталога)
                names = std.names(size, variant=std.variant_names[0] if std.variants else None)
                self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                self.assertEqual(r.title, names.title)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * std.shape_obj.volume_tol)


if __name__ == "__main__":
    unittest.main()
