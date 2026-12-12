"""ЖИВАЯ проверка постановки детали в отверстие открытой сборки (M03 шаг 1, `mkga.core.fasten`).

    MKGA_LIVE_KOMPAS=1 python -m unittest tests.test_live_fasten -v

Строит во временной папке плиту 40x30x10 с двумя отверстиями и «винт» по правилу форм каталога (ось OY, верх в XOZ,
головка R5 высотой 6, стержень R3 длиной 20), новую скрытую сборку; плита закреплена, винты ставятся сверху и снизу
плиты. Положение проверяется чтением обратно до и после перестроения. Сборка закрывается без сохранения.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"


@unittest.skipUnless(LIVE, "нужен запущенный КОМПАС (MKGA_LIVE_KOMPAS=1)")
class LiveFastenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mkga.core.kompas import connect
        from mkga.core.model3d import Part
        from mkga.core.safe_io import BackupStore
        cls.k = connect()
        cls.folder = Path(tempfile.mkdtemp(prefix="mkga-live-fasten-"))
        store = BackupStore(cls.folder / "backups", trash=lambda p: p.unlink())
        cls.plate_path, cls.screw_path = cls.folder / "plate.m3d", cls.folder / "screw.m3d"
        with store.begin("live", "детали") as session:
            with Part.new(cls.k) as part:
                with part.sketch("XOY") as sk:
                    sk.rect(-20, -15, 40, 30)
                part.extrude(sk, 10)
                with part.sketch("XOY") as sk:
                    sk.circle(8, 5, 3.3)
                    sk.circle(-8, -5, 3.3)
                part.cut_extrude(sk, direction="both")
                part.save_as(session, cls.plate_path)
            with Part.new(cls.k) as part:
                with part.sketch("XOY") as sk:
                    sk.polyline([(0, 0), (5, 0), (5, -6), (3, -6), (3, -26), (0, -26)])
                part.revolve(sk, axis="OY")
                part.save_as(session, cls.screw_path)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder, ignore_errors=True)

    def test_screws_from_above_and_below_stay_after_rebuild(self):
        from mkga.core import com_iface, fasten, selection
        from mkga.core import constants as C
        from mkga.core.assembly import _axes, _origin, _rebuild
        count = self.k.app7.Documents.Count
        doc = self.k.app7.Documents.Add(C.ksDocumentAssembly, False)
        try:
            top = doc.TopPart
            plate = top.Parts.AddFromFile(str(self.plate_path), True, False)
            plate.Placement.SetOrigin(100.0, 50.0, 0.0)
            plate.UpdatePlacement(True)
            plate.Fixed = True
            faces = list(com_iface.get(plate, "IFeature7", "ModelObjects", C.o3d_face))
            info = [(f, selection.describe(f, top)) for f in faces]
            holes = [(f, d) for f, d in info if d.get("surface") == "cylinder"]
            self.assertEqual(len(holes), 2)
            hole_a = next(f for f, d in holes if abs(d["axis_point"][0] - 108.0) < 1e-4)
            hole_b = next(f for f, d in holes if abs(d["axis_point"][0] - 92.0) < 1e-4)
            topf = next(f for f, d in info if d.get("surface") == "plane" and d["normal"][2] > 0.5)
            bottom = next(f for f, d in info if d.get("surface") == "plane" and d["normal"][2] < -0.5)

            a = fasten.place_in_hole(self.k, doc, self.screw_path, hole_a, topf, 6.0)
            b = fasten.place_in_hole(self.k, doc, self.screw_path, hole_b, bottom, 6.0)
            for raw, want_o, want_y in ((a, (108.0, 55.0, 16.0), (0.0, 0.0, 1.0)),
                                        (b, (92.0, 45.0, -6.0), (0.0, 0.0, -1.0))):
                _rebuild(top)
                with self.subTest(origin=want_o):
                    got = _origin(raw)
                    for g, w in zip(got, want_o):
                        self.assertAlmostEqual(g, w, places=4)
                    for g, w in zip(_axes(raw)[1], want_y):
                        self.assertAlmostEqual(g, w, places=6)
            self.assertEqual(int(top.Parts.Count), 3)
            self.assertGreaterEqual(int(top.MateConstraints.Count), 4)
        finally:
            doc.Close(0)
        self.assertEqual(self.k.app7.Documents.Count, count)

    def test_screw_at_circular_edge_and_offset_plane(self):
        from mkga.core import com_iface, fasten, selection
        from mkga.core import constants as C
        from mkga.core.assembly import _axes, _origin, _rebuild

        doc = self.k.app7.Documents.Add(C.ksDocumentAssembly, False)
        try:
            top = doc.TopPart
            plate = top.Parts.AddFromFile(str(self.plate_path), True, False)
            plate.Fixed = True
            edges = com_iface.get(plate, "IFeature7", "ModelObjects", C.o3d_edge)
            circles = [e for e in edges if e.IsCircle]
            edge = next(e for e in circles if selection.describe(e, top)["axis_point"] == (8.0, 5.0, 10.0))
            planes = com_iface.get(top, "IAuxiliaryGeomContainer", "Planes3D")
            plane = planes.Add(C.o3d_planeOffset)
            plane.BasePlane = top.DefaultObject(C.o3d_planeXOY)
            plane.Offset = 10.0
            self.assertTrue(plane.Update())
            screw = fasten.place_in_hole(self.k, doc, self.screw_path, edge, plane, 6.0)
            self.assertEqual(int(top.MateConstraints.Count), 2)
            _rebuild(top)
            for measured, expected in zip(_origin(screw), (8.0, 5.0, 16.0)):
                self.assertAlmostEqual(measured, expected, places=4)
            self.assertEqual(_axes(screw)[1], (0.0, 0.0, 1.0))
        finally:
            doc.Close(0)


if __name__ == "__main__":
    unittest.main()
