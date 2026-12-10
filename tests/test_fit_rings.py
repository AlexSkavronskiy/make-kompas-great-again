"""Кольца цанги у пневмофитингов C07 (решение владельца 06.12.2026: «хотя бы нажимное кольцо»).

Для каждого типоразмера каждой таблицы фитингов форма строится на записи (tests/csg_eval.py) и проверяется у каждого
торца под трубку: торец кольца стоит ровно там, где по каталогу торец фитинга (габарит сохранён), у самого торца
есть буртик кольца радиусом rl, снаружи буртика пусто, по оси открыто гнездо. Так ловится и гнездо «не на том
торце» (было у угольника трубка-трубка до 06.12.2026: гнездо уходило в угол, нижний торец оставался глухим).
"""

import json
import sys
import unittest
from pathlib import Path

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"
DATA = MOD_DIR / "data" / "standards"


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))


def tearDownModule():
    sys.path.remove(str(MOD_DIR))


def ports(shape_id: str, d: dict) -> list[tuple[tuple[float, float, float], tuple[float, float, float], float, float]]:
    """Торцы под трубку: (центр торца, направление наружу, t трубки, D корпуса у кольца)."""
    t, t2 = d["t"], d.get("t2", d["t"])
    if shape_id == "fit_speed_elbow":
        return [((d["reach"], 0, 0), (1, 0, 0), t, d["D"])]
    if shape_id == "fit_cap":
        return [((0, 0, 0), (0, 1, 0), t, d["D"])]
    if shape_id == "fit_male_straight":
        return [((0, d["L"] - d["tl"] - d["hk"] / 2, 0), (0, 1, 0), t, d["D"])]
    if shape_id in ("fit_union_straight", "fit_bulkhead"):
        bottom = t2 if shape_id == "fit_union_straight" else t
        return [((0, 0, 0), (0, 1, 0), t, d["D"]), ((0, -d["L"], 0), (0, -1, 0), bottom, d["D"])]
    if shape_id == "fit_y_union":
        return [((-d["p"] / 2, 0, 0), (0, 1, 0), t2, d["D"]), ((d["p"] / 2, 0, 0), (0, 1, 0), t2, d["D"]),
                ((0, -d["L"], 0), (0, -1, 0), t, d["D"])]
    if shape_id == "fit_elbow_union":
        return [((0, -d["L"], 0), (0, -1, 0), t, d["D"]), ((d["L"], 0, 0), (1, 0, 0), t, d["D"])]
    if shape_id == "fit_tee_union":
        l2 = d.get("L2", d["L"])
        return [((-d["L"], 0, 0), (-1, 0, 0), t, d["D"]), ((d["L"], 0, 0), (1, 0, 0), t, d["D"]),
                ((0, -l2, 0), (0, -1, 0), t2, d["D"])]
    if shape_id == "fit_cross":
        big_l = d["L"]
        return [((big_l, 0, 0), (1, 0, 0), t, d["D"]), ((-big_l, 0, 0), (-1, 0, 0), t, d["D"]),
                ((0, big_l, 0), (0, 1, 0), t, d["D"]), ((0, -big_l, 0), (0, -1, 0), t, d["D"])]
    if shape_id in ("fit_elbow_male", "fit_tee_male"):
        y_arm = d["L2"] - d["tl"] - d["hk"] / 2
        out = [((d["L1"], y_arm, 0), (1, 0, 0), t, d["D"])]
        if shape_id == "fit_tee_male":
            out.append(((-d["L1"], y_arm, 0), (-1, 0, 0), t, d["D"]))
        return out
    if shape_id == "fit_y_male":
        top = d["L"] - d["tl"] - d["hk"]
        return [((-d["p"] / 2, top, 0), (0, 1, 0), t, d["D"]), ((d["p"] / 2, top, 0), (0, 1, 0), t, d["D"])]
    if shape_id == "fit_bulkhead_female":
        return [((0, d["L"] - d["hb"], 0), (0, 1, 0), t, d["T"])]
    if shape_id == "fit_female_straight":
        return [((0, d["L"], 0), (0, 1, 0), t, d["D"])]
    if shape_id == "fit_elbow_female":
        return [((d["L1"], d["L2"], 0), (1, 0, 0), t, d["D"])]
    if shape_id == "fit_manifold_union":
        h, big_l = d["h"], d["L"]
        return ([((big_l, -h, 0), (1, 0, 0), t, d["D"]), ((-big_l, -h, 0), (-1, 0, 0), t, d["D"])]
                + [((cx, 0, 0), (0, 1, 0), d["t2"], d["D2"]) for cx in (-d["p"], 0, d["p"])])
    raise KeyError(shape_id)


class FitRingTests(unittest.TestCase):
    def test_every_size_has_a_collet_ring_at_every_tube_end(self):
        from mkga_components.shape_fit_common import ring
        from mkga_components.shapes import SHAPES
        from tests.csg_eval import record
        checked = 0
        for path in sorted(DATA.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            shape_id = data.get("shape", "")
            if not shape_id.startswith("fit_"):
                continue
            for size, dims in data["sizes"].items():
                body = record(SHAPES[shape_id], dims)
                for (cx, cy, cz), (dx, dy, dz), t, big_d in ports(shape_id, dims):
                    g = ring(big_d, t)

                    def at(axial: float, radial: float) -> bool:
                        # радиальное направление по Z: перпендикулярно всем осям торцов (X и Y)
                        return body.inside(cx + dx * axial, cy + dy * axial, cz + radial)

                    where = f"{path.name} {size} торец {(cx, cy, cz)}"
                    with self.subTest(where=where):
                        lip = -g.hl / 2
                        self.assertTrue(at(lip, (g.a + g.rl) / 2), f"{where}: нет буртика кольца у торца")
                        self.assertFalse(at(lip, g.rl + 0.05), f"{where}: снаружи буртика не пусто")
                        self.assertFalse(at(-0.3, 0.0), f"{where}: гнездо у торца закрыто")
                        self.assertFalse(at(0.05, (g.a + g.rl) / 2), f"{where}: за торцом каталога есть материал")
                        self.assertTrue(at(-g.hr - 0.3, g.rl),
                                        f"{where}: под кольцом нет корпуса")
                    checked += 1
        self.assertGreater(checked, 1000)


if __name__ == "__main__":
    unittest.main()
