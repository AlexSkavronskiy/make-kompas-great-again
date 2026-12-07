"""ЖИВАЯ проверка мода «Ведомость и раскрой». НЕ ВЫПОЛНЯЛАСЬ: нет КОМПАС на машине разработки.

    MKGA_LIVE_KOMPAS=1 python -m unittest tests.test_live_bom -v

Нужен запущенный КОМПАС. Создаются только временные детали и сборки: каталожный профиль двух длин,
профиль без свойства длины, крепёж, подсборка. Проверяются количества, пометка «проверьте» и структура
CSV/XLSX. Открытие файлов в настоящем Excel этим тестом не проверяется.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
ROOT = Path(__file__).resolve().parent.parent
BOM_DIR = ROOT / "mods" / "bom"
COMPONENTS_DIR = ROOT / "mods" / "components"


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveBomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga_components.catalog import load_catalog

        cls.k = connect()
        cls._tmp = tempfile.TemporaryDirectory(prefix="mkga-live-bom-", ignore_cleanup_errors=True)
        cls.root = Path(cls._tmp.name)
        cls.store = BackupStore(cls.root / "backups", trash=lambda path: path.unlink())
        cls.ctx = ModContext(mod_dir=COMPONENTS_DIR, data_dir=cls.root / "data", connect=lambda: cls.k,
                             mod_id="bom", backups=cls.store)
        cls.catalog = load_catalog(COMPONENTS_DIR / "data")
        for folder in (BOM_DIR, COMPONENTS_DIR):
            sys.path.insert(0, str(folder))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        for folder in (BOM_DIR, COMPONENTS_DIR):
            if str(folder) in sys.path:
                sys.path.remove(str(folder))

    def setUp(self):
        from mkga_bom.collect import ProfileMarks

        self.count = self.k.app7.Documents.Count
        self.work = Path(tempfile.mkdtemp(dir=self.root))
        self.marks = ProfileMarks(self.work / "data")
        self.profile_1000 = self.create("profile-20", "20х20", 1000)
        self.profile_500 = self.create("profile-20", "20х20", 500, variant="чёрный")
        self.profile_bbox = self.create("profile-30", "30х30", 700)
        self.fastener = self.create("din-912", "M8", 25)
        self.marks.set(self.profile_bbox, True)
        self.subassembly = self.make_assembly("Узел.a3d", "Узел",
                                              [(self.profile_1000, 2), (self.fastener, 2)])
        self.assembly = self.make_assembly(
            "Изделие.a3d", "Изделие",
            [(self.subassembly, 2), (self.profile_1000, 1), (self.profile_500, 3),
             (self.profile_bbox, 1), (self.fastener, 4)])

    def tearDown(self):
        self.assertEqual(self.k.app7.Documents.Count, self.count)

    def create(self, std_id: str, size: str, length: float, variant: str | None = None) -> Path:
        from mkga_components.builder import Request, create_part
        req = Request(self.catalog.standards[std_id], size, length, self.work,
                      variant=variant, open_after=False)
        return create_part(self.ctx, req).path

    def make_assembly(self, filename: str, title: str, components) -> Path:
        from mkga.core import constants as C
        doc = self.k.new_document(C.ksDocumentAssembly, False)
        target = self.work / filename
        try:
            doc.TopPart.Name = title
            for path, count in components:
                for _ in range(count):
                    self.assertTrue(doc.TopPart.Parts.AddFromFile(str(path), True, False))
            with self.store.begin("bom-live", f"Сборка {title}") as session:
                self.k.save_as(session, doc, target)
        finally:
            self.k.close_document(doc)
        return target

    def test_quantities_profiles_and_exports(self):
        from mkga_bom import export
        from mkga_bom.collect import collect_assembly

        bom = collect_assembly(self.k, self.assembly, data_dir=self.work / "data")
        self.assertEqual(bom.errors, [])

        def row(filename):
            return next(item for item in bom.rows if Path(item.file).name == filename)

        self.assertEqual(row("Узел.a3d").quantity, 2)
        self.assertEqual(row(self.profile_1000.name).quantity, 5)
        self.assertEqual(row(self.fastener.name).quantity, 8)
        self.assertEqual(row(self.fastener.name).kind, "standard")
        self.assertEqual(row(self.fastener.name).section, "Стандартные изделия")

        profiles = {Path(item.file).name: item for item in bom.profiles}
        p1000 = profiles[self.profile_1000.name]
        p500 = profiles[self.profile_500.name]
        self.assertEqual((p1000.quantity, p500.quantity), (5, 3))
        self.assertEqual(p1000.section_key, "Профиль 20х20")
        # Каталог 0.16 не пишет длину в свойство: сейчас это честный fallback на габарит.
        self.assertEqual(p1000.length_source, "bbox")
        self.assertTrue(p1000.needs_check)
        self.assertAlmostEqual(p1000.length_mm, 1000.0, delta=0.01)
        self.assertAlmostEqual(p500.length_mm, 500.0, delta=0.01)
        self.assertTrue(profiles[self.profile_bbox.name].needs_check)

        csv_data = export.to_csv(bom.rows)
        self.assertTrue(csv_data.startswith(b"\xef\xbb\xbf"))
        self.assertIn("Наименование", csv_data.decode("utf-8-sig"))
        xlsx = export.to_xlsx(export.make_sheets(bom))
        with zipfile.ZipFile(io.BytesIO(xlsx)) as archive:
            for name in archive.namelist():
                if name.endswith(".xml") or name.endswith(".rels"):
                    ET.fromstring(archive.read(name))
            self.assertIn("Покупные и стандартные",
                          archive.read("xl/workbook.xml").decode("utf-8"))
        target = self.work / "Ведомость.xlsx"
        with self.store.begin("bom-live", "Экспорт") as session:
            export.save(session, target, xlsx)
        self.assertTrue(target.is_file())


if __name__ == "__main__":
    unittest.main()