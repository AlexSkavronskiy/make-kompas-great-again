"""A27 (пп. 1-2): чтение выделения на фейковом КОМПАСе и инструмент `kompas_selection`.

Проверяется без КОМПАСа: фейковые выделяемые грани и рёбра, менеджер выделения документа, ядро
`mkga.core.selection` на фейке и MCP-инструмент `kompas_selection` (реестр, сообщения об ошибках).
Живая проверка ядра на v25 — `tests/test_live_selection.py`.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from mkga.core import constants as C
from mkga.core import selection
from mkga.core.fake import (FakeDocument, FakeSelectedEdge, FakeSelectedFace,
                            make_fake_kompas)
from mkga.core.kompas import KompasNotAvailable
from mkga.mcp import read_tools
from mkga.mcp.tools import DATA_MARKER, ToolEnv, all_tools, call_tool


def no_kompas():
    raise KompasNotAvailable("КОМПАС не запущен. Откройте КОМПАС-3D и повторите.")


class SelectionToolTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name)
        self.work = self.folder / "work"

    def make_env(self, kompas=no_kompas) -> ToolEnv:
        return ToolEnv(kompas=kompas, work_dir=self.work, output_dir=self.folder / "out",
                       log=lambda _text: None)

    def call(self, name, arguments, env=None):
        return call_tool(env or self.make_env(), all_tools(), name, arguments)


class FakeSelectionTests(unittest.TestCase):
    """Ядро `mkga.core.selection` на фейковом КОМПАСе."""

    def make_kompas(self):
        doc = FakeDocument("Деталь.m3d")
        doc.DocumentType = C.ksDocumentPart
        return make_fake_kompas(documents=[doc]), doc

    def test_reads_planar_and_cylinder_and_edge(self):
        kompas, doc = self.make_kompas()
        planar = FakeSelectedFace("plane", point=(0, 0, 10), normal=(0, 0, 1), area=100)
        hole = FakeSelectedFace("cylinder", point=(8, 5, 0), radius=3, hole=True)
        edge = FakeSelectedEdge("circle", start=(8, 5, 0), end=(8, 5, 0),
                                length=2 * 3.141592653589793 * 3, radius=3)
        doc.select_objects(planar, hole, edge)

        items = selection.read_selection(kompas, doc)

        self.assertEqual([item["kind"] for item in items], ["face", "face", "edge"])
        face_planar, face_hole, edge_item = items
        self.assertEqual(face_planar["surface"], "plane")
        self.assertEqual(face_planar["point"], (0.0, 0.0, 10.0))
        self.assertEqual(face_planar["normal"], (0.0, 0.0, 1.0))
        self.assertEqual(face_planar["area_mm2"], 100.0)
        self.assertEqual(face_hole["surface"], "cylinder")
        self.assertTrue(face_hole["hole"])
        self.assertAlmostEqual(face_hole["radius"], 3.0, places=9)
        self.assertEqual(face_hole["axis_point"], (8.0, 5.0, 0.0))
        self.assertAlmostEqual(abs(face_hole["axis_dir"][2]), 1.0, places=9)
        self.assertEqual(edge_item["curve"], "circle")
        self.assertAlmostEqual(edge_item["radius"], 3.0, places=9)

    def test_summary_plural_forms(self):
        kompas, doc = self.make_kompas()
        doc.select_objects(FakeSelectedFace("plane"), FakeSelectedFace("plane"))
        self.assertEqual(selection.summary(selection.read_selection(kompas, doc)),
                         "Выделено: 2 грани")

        doc.select_objects(FakeSelectedFace("plane"), FakeSelectedFace("plane"),
                           FakeSelectedFace("plane"), FakeSelectedFace("plane"), FakeSelectedFace("plane"))
        self.assertEqual(selection.summary(selection.read_selection(kompas, doc)),
                         "Выделено: 5 граней")

        doc.select_objects(FakeSelectedEdge("line"))
        self.assertEqual(selection.summary(selection.read_selection(kompas, doc)),
                         "Выделено: 1 ребро")

    def test_empty_selection(self):
        kompas, doc = self.make_kompas()
        self.assertEqual(selection.read_selection(kompas, doc), [])
        self.assertEqual(selection.summary([]), "Ничего не выделено")


class KompasSelectionToolTests(SelectionToolTestCase):
    def test_registered_as_read_only(self):
        tool = next(tool for tool in all_tools() if tool.name == "kompas_selection")
        self.assertFalse(tool.writes)
        self.assertEqual(tool.input_schema, {"type": "object", "properties": {},
                                             "additionalProperties": False})
        self.assertGreater(len(tool.description), 80)

    def test_returns_items_and_summary(self):
        doc = FakeDocument("Деталь.m3d")
        doc.DocumentType = C.ksDocumentPart
        planar = FakeSelectedFace("plane", point=(0, 0, 10), normal=(0, 0, 1), area=100)
        hole = FakeSelectedFace("cylinder", point=(8, 5, 0), radius=3, hole=True)
        doc.select_objects(planar, hole)
        kompas = make_fake_kompas(documents=[doc])

        result = self.call("kompas_selection", {}, env=self.make_env(lambda: kompas))

        self.assertFalse(result.is_error)
        text = result.text()
        self.assertIn("Выделено: 2 грани", text)
        self.assertIn("отверстие Ø6", text)
        self.assertIn("площадь 100 мм²", text)
        # данные после DATA_MARKER
        self.assertIn(DATA_MARKER, text)
        import json
        payload = json.loads(text.split(DATA_MARKER, 1)[1])
        self.assertEqual(payload["summary"], "Выделено: 2 грани")
        self.assertEqual([item["kind"] for item in payload["items"]], ["face", "face"])

    def test_no_kompas_is_an_error(self):
        result = self.call("kompas_selection", {})
        self.assertTrue(result.is_error)
        self.assertIn("КОМПАС не запущен", result.text())

    def test_no_active_document_is_an_error(self):
        kompas = make_fake_kompas(documents=[])
        result = self.call("kompas_selection", {}, env=self.make_env(lambda: kompas))
        self.assertTrue(result.is_error)
        self.assertIn("Нет активного документа", result.text())

    def test_non_3d_document_is_an_error(self):
        doc = FakeDocument("Чертеж.cdw")
        doc.DocumentType = C.ksDocumentDrawing
        kompas = make_fake_kompas(documents=[doc])
        result = self.call("kompas_selection", {}, env=self.make_env(lambda: kompas))
        self.assertTrue(result.is_error)
        self.assertIn("чертёж", result.text())
        self.assertIn("3D", result.text())

    def test_nothing_selected(self):
        doc = FakeDocument("Деталь.m3d")
        doc.DocumentType = C.ksDocumentPart
        kompas = make_fake_kompas(documents=[doc])
        result = self.call("kompas_selection", {}, env=self.make_env(lambda: kompas))
        self.assertFalse(result.is_error)
        self.assertIn("Ничего не выделено", result.text())


class DescribeSelectionTests(unittest.TestCase):
    def test_surface_normal_is_reversed_for_a_face_with_opposite_orientation(self):
        face = FakeSelectedFace("plane", normal=(0.0, 0.0, 1.0))
        face.NormalOrientation = False
        self.assertEqual(selection.describe(face, face_get_normal=False)["normal"], (0.0, 0.0, -1.0))

    def test_seat_from_circle_and_construction_plane(self):
        from mkga.core import fasten, selection
        from mkga.core.fake import FakeSelectedPlane

        rim = FakeSelectedEdge("circle", radius=3.3, center=(8.0, 5.0, 0.0))
        plane = FakeSelectedPlane(point=(0.0, 0.0, 10.0))
        items = [selection.describe(plane), selection.describe(rim)]
        self.assertEqual(items[1]["axis_dir"], (0.0, 0.0, 1.0))
        self.assertEqual(fasten.seat_from_selection(items), fasten.Seat((8.0, 5.0, 10.0), (0.0, 0.0, 1.0), 3.3))

    def test_planar_cylinder_edge_and_component(self):
        items = [
            {"kind": "face", "surface": "plane", "point": (1.0, 2.0, 3.0), "normal": (0.0, 0.0, 1.0),
             "area_mm2": 25.0},
            {"kind": "face", "surface": "cylinder", "radius": 3.0, "hole": True,
             "axis_point": (8.0, 5.0, 0.0), "axis_dir": (0.0, 0.0, 1.0)},
            {"kind": "edge", "curve": "line", "length_mm": 10.0},
            {"kind": "face", "surface": "plane", "point": (0, 0, 0), "normal": (0, 0, 1),
             "area_mm2": 1.0, "component": {"name": "plate", "file": "plate.m3d"}},
        ]
        text = read_tools.describe_selection(items)
        self.assertIn("Выделено в КОМПАС:", text)
        self.assertIn("грань плоская", text)
        self.assertIn("точка (1, 2, 3)", text)
        self.assertIn("отверстие Ø6", text)
        self.assertIn("ребро line", text)
        self.assertIn("компонент plate.m3d", text)

    def test_empty(self):
        self.assertEqual(read_tools.describe_selection([]), "")


if __name__ == "__main__":
    unittest.main()
