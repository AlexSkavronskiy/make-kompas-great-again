"""ЖИВАЯ проверка наборов крепежа (M03, шаги 2-5): набор «шайба DIN 125 + гровер DIN 127 + винт DIN 912» M6 ставится
в 2 отверстия плиты в новой скрытой сборке, затем M8 через смену диаметра (на другой плите не ставится: только
проверка имён), отмена последней расстановки удаляет компоненты (`IPart7.Delete`).

    MKGA_LIVE_KOMPAS=1 python -m unittest tests.test_live_fastener_sets -v

Пишет только во временную папку; сборка закрывается без сохранения.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"


@unittest.skipUnless(LIVE, "нужен запущенный КОМПАС (MKGA_LIVE_KOMPAS=1)")
class LiveFastenerSetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
        from mkga.core.kompas import connect
        from mkga.core.model3d import Part
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga_components.catalog import load_catalog
        cls.k = connect()
        cls.tmp = Path(tempfile.mkdtemp(prefix="mkga-live-sets-"))
        cls.parts = cls.tmp / "parts"
        cls.parts.mkdir()
        store = BackupStore(cls.tmp / "store", trash=lambda p: p.unlink())
        cls.ctx = ModContext(mod_dir=MOD_DIR, data_dir=cls.tmp / "data", connect=lambda: cls.k,
                             mod_id="components", backups=store)
        cls.catalog = load_catalog(MOD_DIR / "data")
        cls.plate_path = cls.tmp / "plate.m3d"
        with store.begin("live", "плита") as session:
            with Part.new(cls.k) as part:
                with part.sketch("XOY") as sk:
                    sk.rect(-20, -15, 40, 30)
                part.extrude(sk, 10)
                with part.sketch("XOY") as sk:
                    sk.circle(8, 5, 3.3)
                    sk.circle(-8, -5, 3.3)
                part.cut_extrude(sk, direction="both")
                part.save_as(session, cls.plate_path)

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(str(MOD_DIR))
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_set_into_two_holes_then_undo(self):
        from mkga.core import com_iface, selection
        from mkga.core import constants as C
        from mkga.core.assembly import _axes, _origin, _rebuild
        from mkga_components import place, sets
        count = self.k.app7.Documents.Count
        std_set = sets.default_sets()[1]        # шайба DIN 125 + гровер DIN 127 + винт DIN 912, M6x20
        resolved = sets.resolve(self.catalog.standards, std_set)
        seats = sets.seats([(s, d, l) for s, _z, d, l in resolved])
        doc = self.k.app7.Documents.Add(C.ksDocumentAssembly, False)
        try:
            top = doc.TopPart
            plate = top.Parts.AddFromFile(str(self.plate_path), True, False)
            plate.Fixed = True
            faces = list(com_iface.get(plate, "IFeature7", "ModelObjects", C.o3d_face))
            info = [(f, selection.describe(f, top)) for f in faces]
            holes = [f for f, d in info if d.get("surface") == "cylinder"]
            topf = next(f for f, d in info if d.get("surface") == "plane" and d["normal"][2] > 0.5)
            self.assertEqual(len(holes), 2)
            comps = place.place_many(self.k, self.ctx.session, self.catalog.standards, doc, self.parts, std_set,
                                     holes, topf)
            self.assertEqual(len(comps), 6)
            self.assertEqual(int(top.Parts.Count), 7)
            self.assertEqual(len(list(self.parts.glob("*.m3d"))), 3)      # детали созданы один раз
            _rebuild(top)
            axes = [selection.describe(h, top)["axis_point"] for h in holes]
            for n, raw in enumerate(comps):
                hole_xy, seat = axes[n // 3], seats[n % 3]
                with self.subTest(component=n):
                    o = _origin(raw)
                    self.assertAlmostEqual(o[0], hole_xy[0], places=4)
                    self.assertAlmostEqual(o[1], hole_xy[1], places=4)
                    self.assertAlmostEqual(o[2], 10.0 + seat, places=4)
                    self.assertAlmostEqual(_axes(raw)[1][2], 1.0, places=6)
            place.undo_last(doc, comps[3:])
            _rebuild(top)
            self.assertEqual(int(top.Parts.Count), 4)
            for raw in comps[:3]:
                self.assertAlmostEqual(_origin(raw)[0], axes[0][0], places=4)
            m8 = sets.with_diameter(self.catalog.standards, std_set, "M8")
            self.assertEqual([i.size for i in m8.items], ["M8", "M8", "M8"])
        finally:
            doc.Close(0)
        self.assertEqual(self.k.app7.Documents.Count, count)

    def test_t_nut_under_the_wall_and_washer_on_the_plane(self):
        """Шайба на выбранной плоскости, винт на ней, т-гайка под плитой 10 мм (зазор 10): отрицательное расстояние
        в сопряжении «на расстоянии» (11.12.2026, впервые)."""
        from mkga.core import com_iface, selection
        from mkga.core import constants as C
        from mkga.core.assembly import _axes, _origin, _rebuild
        from mkga_components import place, sets
        std_set = sets.FastenerSet("т-гайка", (sets.FastenerItem("t-nut-profile", "M6 паз 8", None, 10.0),
                                               sets.FastenerItem("din-125-a", "M6"),
                                               sets.FastenerItem("din-912", "M6", 25.0)), seat=1)
        offsets = sets.offsets(self.catalog.standards, std_set)
        self.assertLess(offsets[0], 0)
        doc = self.k.app7.Documents.Add(C.ksDocumentAssembly, False)
        try:
            top = doc.TopPart
            plate = top.Parts.AddFromFile(str(self.plate_path), True, False)
            plate.Fixed = True
            faces = list(com_iface.get(plate, "IFeature7", "ModelObjects", C.o3d_face))
            info = [(f, selection.describe(f, top)) for f in faces]
            hole = next(f for f, d in info if d.get("surface") == "cylinder")
            topf = next(f for f, d in info if d.get("surface") == "plane" and d["normal"][2] > 0.5)
            comps = place.place_set(self.k, self.ctx.session, self.catalog.standards, doc, self.parts, std_set,
                                    hole, topf)
            _rebuild(top)
            for raw, off in zip(comps, offsets):
                with self.subTest(offset=off):
                    self.assertAlmostEqual(_origin(raw)[2], 10.0 + off, places=4)
                    self.assertAlmostEqual(_axes(raw)[1][2], 1.0, places=6)
        finally:
            doc.Close(0)


if __name__ == "__main__":
    unittest.main()
