"""Живая проверка сборок (задача A16) на запущенном КОМПАС. НЕ ВЫПОЛНЯЛАСЬ: написана без КОМПАС 06.12.2026.

    MKGA_LIVE_KOMPAS=1 python -m unittest tests.test_live_assembly -v

Что проверяется:

- на настоящем КОМПАС без явного разрешения непроверенные операции отказывают ДО построения (правило
  docs/MODEL3D.md, раздел «Сборки»);
- с разрешением (`allow_unverified=True`, как владелец при проверке) образец «плита + 4 винта DIN 912 M6x20 +
  4 шайбы DIN 125 A M6» (docs/recipes/assemblies/plate-screws.mkga.json) строится во временной папке: 9 компонентов,
  положения прочитаны обратно, масса сборки равна сумме масс деталей, габарит равен расчёту и `expect`;
- сводка сохранённой сборки (`summarize_assembly`) читает состав, массу и габарит; документов после теста столько же;
- откат сессии убирает все файлы.

Если тест прошёл, операции вносятся в `mkga.core.assembly.VERIFIED_OPS` (с версией и датой), а результат в
docs/MODEL3D.md и docs/COMPATIBILITY.md. Перед этим полезно `python tools/probe_assembly_api.py all`.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "docs" / "recipes" / "assemblies" / "plate-screws.mkga.json"


@unittest.skipUnless(os.environ.get("MKGA_LIVE_KOMPAS") == "1", "нужен запущенный КОМПАС (MKGA_LIVE_KOMPAS=1)")
class LiveAssemblyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mkga.core.kompas import connect
        cls.k = connect()
        cls.folder = Path(tempfile.mkdtemp(prefix="mkga-live-asm-"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder, ignore_errors=True)

    def setUp(self):
        from mkga.core.safe_io import BackupStore
        self.count = self.k.app7.Documents.Count
        self.work = Path(tempfile.mkdtemp(dir=self.folder))
        self.store = BackupStore(self.work / "backups", trash=lambda p: p.unlink())

    def tearDown(self):
        self.assertEqual(self.k.app7.Documents.Count, self.count)     # тест не оставил документов

    def data(self):
        from mkga.core import assembly
        return assembly.parse(EXAMPLE.read_text(encoding="utf-8"))

    def test_unverified_is_refused_before_anything(self):
        from mkga.core import assembly
        if not assembly.unverified_ops(assembly.evaluate(self.data())):
            self.skipTest("все операции образца уже проверены")
        out = self.work / "refused"
        out.mkdir()
        old = os.environ.pop(assembly.UNVERIFIED_ENV, None)
        try:
            with self.store.begin("live", "отказ") as session:
                with self.assertRaises(assembly.AssemblyNotVerified):
                    assembly.build(self.data(), self.k, out, session, "Плита")
        finally:
            if old is not None:
                os.environ[assembly.UNVERIFIED_ENV] = old
        self.assertEqual(list(out.iterdir()), [])

    def test_plate_with_screws_and_washers(self):
        from mkga.core import assembly
        from mkga.mcp.assembly_tools import CatalogStandards
        out = self.work / "plate"
        out.mkdir()
        with self.store.begin("live", "сборка") as session:
            result = assembly.build(self.data(), self.k, out, session, "Плита", standards=CatalogStandards(),
                                    allow_unverified=True)
        self.assertEqual(result.components, 9)
        self.assertAlmostEqual(result.mass_g, result.expected_mass_g, delta=result.expected_mass_g * 1e-5)
        self.assertIsNotNone(result.bbox_mm, result.warnings)       # габарит сборки должен читаться
        for got, want in zip(result.bbox_mm, (-40, -30, -8.4, 40, 30, 17.6)):
            self.assertAlmostEqual(got, want, delta=0.01)
        summary = assembly.summarize_assembly(self.k, result.path)
        self.assertEqual(summary["component_count"], 9)
        self.assertEqual(summary["outside_folder"], [])
        self.assertAlmostEqual(summary["mass_g"], result.mass_g, delta=result.mass_g * 1e-6)
        self.assertEqual(len(self.store.sessions()), 1)
        self.assertTrue(self.store.undo(self.store.sessions()[0].id).ok)
        self.assertEqual(list(out.iterdir()), [])

    def test_mates_keep_a_correct_placement(self):
        """Сопряжения (v25, 10.12.2026): расстояние b->a, сонаправленное совпадение, соосность, параллельность, угол.

        Положения заданы так, что сопряжения уже выполняются: компоненты не должны сдвинуться и перевернуться."""
        from tests.test_assembly import small_recipe
        from mkga.core import assembly
        mates = [
            {"type": "distance", "a": ["p1", "XOY"], "b": ["b", "XOY"], "value": 10},      # штифт стоит на бруске
            {"type": "coaxial", "a": ["p1", "OZ"], "b": ["assembly", "OZ"]},
            {"type": "coincident", "a": ["p2", "XOY"], "b": ["b", "XOY"]},                # второй штифт на z = 0
            {"type": "parallel", "a": ["p2", "YOZ"], "b": ["assembly", "YOZ"]},
        ]
        data = small_recipe(mates=mates)
        data["components"][1]["position"] = [0, 0, "h"]
        data["components"][2]["position"] = [-10, 0, 0]
        data["components"][2].pop("rotate")
        out = self.work / "mates"
        out.mkdir()
        with self.store.begin("live", "сопряжения") as session:
            result = assembly.build(assembly.parse(assembly.to_text(data)), self.k, out, session, "Сопряжения")
        self.assertEqual(result.components, 3)
        for got, want in zip(result.bbox_mm, (-20, -15, 0, 20, 15, 30)):
            self.assertAlmostEqual(got, want, delta=0.01)
        self.assertTrue(self.store.undo(self.store.sessions()[-1].id).ok)


if __name__ == "__main__":
    unittest.main()
