"""ЖИВАЯ проверка чтения выделения (A27, M03): `mkga.core.selection` на новой скрытой детали и сборке.

    MKGA_LIVE_KOMPAS=1 python -m unittest tests.test_live_selection -v

Объекты выделяются программно (`ISelectionManager.Select`), документы закрываются без сохранения.
"""

from __future__ import annotations

import math
import os
import shutil
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"


@unittest.skipUnless(LIVE, "нужен запущенный КОМПАС (MKGA_LIVE_KOMPAS=1)")
class LiveSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mkga.core.kompas import connect
        cls.k = connect()

    def setUp(self):
        self.count = self.k.app7.Documents.Count

    def tearDown(self):
        self.assertEqual(self.k.app7.Documents.Count, self.count)

    def plate(self, part):
        with part.sketch("XOY") as sk:
            sk.rect(-20, -15, 40, 30)
        part.extrude(sk, 10)
        with part.sketch("XOY") as sk:
            sk.circle(8, 5, 3)
        part.cut_extrude(sk, direction="both")

    def select(self, doc, objs):
        from mkga.core import com_iface
        manager = com_iface.get(doc, "IKompasDocument3D", "SelectionManager")
        manager.UnselectAll()
        self.assertTrue(manager.Select(list(objs) if len(objs) > 1 else objs[0]))

    def test_hole_and_top_face_of_a_part(self):
        from mkga.core import selection
        from mkga.core.model3d import Part
        with Part.new(self.k) as part:
            self.plate(part)
            hole = part.cylinder_faces(3.0)[0]
            planar = [f for f in part.faces() if f.IsPlanar]
            self.select(part.doc, [hole, *planar])
            items = selection.read_selection(self.k, part.doc)
            self.assertEqual(len(items), 1 + len(planar))
            cyl = items[0]
            self.assertEqual(cyl["surface"], "cylinder")
            self.assertTrue(cyl["hole"])
            self.assertAlmostEqual(cyl["radius"], 3.0, places=6)
            self.assertAlmostEqual(abs(cyl["axis_dir"][2]), 1.0, places=6)
            self.assertAlmostEqual(cyl["axis_point"][0], 8.0, places=4)
            self.assertAlmostEqual(cyl["axis_point"][1], 5.0, places=4)
            tops = [i for i in items[1:] if i["normal"][2] > 0.5]
            self.assertEqual(len(tops), 1)
            self.assertAlmostEqual(tops[0]["point"][2], 10.0, places=6)
            self.assertAlmostEqual(tops[0]["area_mm2"], 1200 - math.pi * 9, places=3)
            self.assertIn("Выделено: 7 граней", selection.summary(items))

    def test_face_of_a_component_in_assembly_coordinates(self):
        from mkga.core import com_iface, selection
        from mkga.core import constants as C
        from mkga.core.model3d import Part
        from mkga.core.safe_io import BackupStore
        folder = Path(tempfile.mkdtemp(prefix="mkga-live-sel-"))
        try:
            store = BackupStore(folder / "backups", trash=lambda p: p.unlink())
            path = folder / "plate.m3d"
            with store.begin("live", "деталь") as session:
                with Part.new(self.k) as part:
                    self.plate(part)
                    part.save_as(session, path)
            doc = self.k.app7.Documents.Add(C.ksDocumentAssembly, False)
            try:
                top = doc.TopPart
                comp = top.Parts.AddFromFile(str(path), True, False)
                comp.Placement.SetOrigin(100.0, 50.0, 0.0)
                comp.UpdatePlacement(True)
                faces = com_iface.get(comp, "IFeature7", "ModelObjects", C.o3d_face)
                hole = next(f for f in faces if f.IsCylinder)
                self.select(doc, [hole])
                items = selection.read_selection(self.k, doc)
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["component"]["file"].lower(), str(path).lower())
                self.assertAlmostEqual(items[0]["axis_point"][0], 108.0, places=4)
                self.assertAlmostEqual(items[0]["axis_point"][1], 55.0, places=4)

                edges = com_iface.get(comp, "IFeature7", "ModelObjects", C.o3d_edge)
                edge = next(e for e in edges if e.IsCircle)
                plane = comp.DefaultObject(C.o3d_planeXOY)
                self.select(doc, [edge, plane])
                rim, support = selection.read_selection(self.k, doc)
                self.assertEqual(rim["curve"], "circle")
                self.assertAlmostEqual(rim["radius"], 3.0, places=6)
                self.assertAlmostEqual(rim["axis_point"][0], 108.0, places=4)
                self.assertAlmostEqual(rim["axis_point"][1], 55.0, places=4)
                self.assertAlmostEqual(abs(rim["axis_dir"][2]), 1.0, places=6)
                self.assertEqual(support["kind"], "plane")
                self.assertEqual(support["point"], (100.0, 50.0, 0.0))
                self.assertEqual(support["normal"], (0.0, 0.0, 1.0))
            finally:
                doc.Close(0)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
