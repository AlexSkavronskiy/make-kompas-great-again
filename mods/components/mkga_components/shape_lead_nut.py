"""Форма C04: гайка ходовая фланцевая (латунная), Tr8x8(P2).

Тело вращения вокруг OY: фланец Dfl толщиной Tfl лежит ниже плоскости XOZ (y от −Tfl до 0), ступица Dhub
поднимается над фланцем от y = 0 до Hhub. Сквозное отверстие d (резьба не моделируется, только условное
изображение), n крепёжных отверстий dh на окружности Dbc прорезаны через фланец. Фаски, скругления и витки
трапецеидальной резьбы не строятся, поэтому объём считается ровно по этой упрощённой геометрии.
"""

from __future__ import annotations

import math

from .shapes import Point, Shape, ShapeError, _need, _positive, _revolve_profile, revolved_volume

ID = "lead_nut_flange"


def _lead_nut_profile(dims) -> list[Point]:
    """Профиль вращения: кольцо фланца и кольцо ступицы с общим сквозным отверстием d."""
    r_bore = dims["d"] / 2.0
    r_flange = dims["Dfl"] / 2.0
    r_hub = dims["Dhub"] / 2.0
    return [(r_bore, -dims["Tfl"]), (r_flange, -dims["Tfl"]), (r_flange, 0.0),
            (r_hub, 0.0), (r_hub, dims["Hhub"]), (r_bore, dims["Hhub"])]


def _lead_nut_check(dims, length):
    _need(dims, ("Dfl", "Tfl", "Dhub", "Hhub", "d", "Dbc", "dh", "n"), "гайка ходовая фланцевая")
    _positive(dims, ("Dfl", "Tfl", "Dhub", "Hhub", "d", "Dbc", "dh", "n"))
    n = dims["n"]
    if abs(n - round(n)) > 1e-9:
        raise ShapeError("число отверстий n должно быть целым")
    if n < 1:
        raise ShapeError("число отверстий n должно быть не меньше одного")
    if dims["Dfl"] <= dims["Dhub"]:
        raise ShapeError("диаметр фланца Dfl должен быть больше диаметра ступицы Dhub")
    if dims["Dhub"] <= dims["d"]:
        raise ShapeError("диаметр ступицы Dhub должен быть больше диаметра отверстия d")
    if dims["Dbc"] / 2.0 + dims["dh"] / 2.0 >= dims["Dfl"] / 2.0:
        raise ShapeError("крепёжные отверстия не помещаются на фланце Dfl")
    if dims["Dbc"] / 2.0 - dims["dh"] / 2.0 <= dims["d"] / 2.0:
        raise ShapeError("крепёжные отверстия пересекают центральное отверстие d")


def _lead_nut_volume(dims, length):
    holes = int(round(dims["n"])) * math.pi * (dims["dh"] / 2.0) ** 2 * dims["Tfl"]
    return revolved_volume(_lead_nut_profile(dims)) - holes


def _lead_nut_build(part, dims, length):
    _revolve_profile(part, _lead_nut_profile(dims))
    r_bc = dims["Dbc"] / 2.0
    n = int(round(dims["n"]))
    for i in range(n):
        angle = 2.0 * math.pi * i / n
        with part.sketch("XOZ") as hole:          # на XOZ x это +X, y это −Z
            hole.circle(r_bc * math.cos(angle), r_bc * math.sin(angle), dims["dh"] / 2.0)
        part.cut_extrude(hole, dims["Tfl"], direction="reverse")   # вниз на толщину фланца, ступица не задета
    part.thread(dims["d"] / 2.0)                  # резьба только условным изображением


def draw_lead_nut(dims, length=None):
    """Вид сбоку (фланец внизу, ступица сверху) и вид сверху с крепёжными отверстиями."""
    from .drawing import (CENTER, HIDDEN, THIN, Circle, Line, Text, _center_h, _center_v, _finish, _poly,
                          dim_h, dim_v, num)
    d, Dfl, Tfl, Dhub, Hhub, Dbc, dh = (float(dims[x]) for x in ("d", "Dfl", "Tfl", "Dhub", "Hhub", "Dbc", "dh"))
    n = int(round(dims["n"]))
    total = Tfl + Hhub
    gap = 0.22 * Dfl
    text = 0.035 * Dfl + 0.3
    prims: list = []

    # вид сбоку: фланец ниже y = 0, ступица выше; отверстие скрытыми линиями
    prims += _poly([(-Dfl / 2.0, 0.0), (Dfl / 2.0, 0.0), (Dfl / 2.0, Tfl), (Dhub / 2.0, Tfl),
                    (Dhub / 2.0, total), (-Dhub / 2.0, total), (-Dhub / 2.0, Tfl), (-Dfl / 2.0, Tfl)])
    prims += [Line(-d / 2.0, 0.0, -d / 2.0, total, HIDDEN), Line(d / 2.0, 0.0, d / 2.0, total, HIDDEN)]
    _center_v(prims, 0.0, total + gap * 0.5, -gap * 0.5)
    dim_h(prims, -Dfl / 2.0, Dfl / 2.0, 0.0, -gap, f"Dfl {num(Dfl)}", text)
    dim_h(prims, -d / 2.0, d / 2.0, 0.0, -gap * 1.9, f"d {num(d)}", text)
    dim_v(prims, 0.0, Tfl, Dfl / 2.0, Dfl / 2.0 + gap, f"Tfl {num(Tfl)}", text)
    dim_v(prims, Tfl, total, Dhub / 2.0, Dfl / 2.0 + gap, f"Hhub {num(Hhub)}", text)
    dim_h(prims, -Dhub / 2.0, Dhub / 2.0, total, total + gap, f"Dhub {num(Dhub)}", text)
    side = (-Dfl / 2.0 - gap * 0.8, -gap * 1.9 - text * 1.2,
            Dfl / 2.0 + gap + text * 6.0, total + gap + text * 1.6)

    # вид сверху: фланец, ступица, отверстие, окружность центров и n отверстий
    cx = side[2] + gap * 1.5 + Dfl / 2.0
    cy = total / 2.0
    prims += [Circle(cx, cy, Dfl / 2.0), Circle(cx, cy, Dhub / 2.0, THIN), Circle(cx, cy, d / 2.0),
              Circle(cx, cy, Dbc / 2.0, CENTER)]
    for i in range(n):
        angle = 2.0 * math.pi * i / n
        prims.append(Circle(cx + Dbc / 2.0 * math.cos(angle), cy + Dbc / 2.0 * math.sin(angle), dh / 2.0))
    _center_h(prims, cx - Dfl / 2.0 - gap * 0.6, cx + Dfl / 2.0 + gap * 0.6, cy)
    _center_v(prims, cx, cy - Dfl / 2.0 - gap * 0.6, cy + Dfl / 2.0 + gap * 0.6)
    dim_h(prims, cx - Dbc / 2.0, cx + Dbc / 2.0, cy, cy - Dfl / 2.0 - gap * 0.8, f"Dbc {num(Dbc)}", text)
    dim_h(prims, cx + Dbc / 2.0 - dh / 2.0, cx + Dbc / 2.0 + dh / 2.0, cy, cy + gap * 1.2,
          f"dh {num(dh)}", text)
    prims.append(Text(cx - Dfl / 2.0, cy + Dfl / 2.0 + gap * 0.4, f"n {n}", "w"))
    top = (cx - Dfl / 2.0 - gap * 1.2, cy - Dfl / 2.0 - gap * 2.8,
           cx + Dfl / 2.0 + gap, cy + Dfl / 2.0 + gap * 0.4 + text * 1.6)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


SHAPES: dict = {
    ID: Shape(ID, "Гайка ходовая фланцевая", ("Dfl", "Tfl", "Dhub", "Hhub", "d", "Dbc", "dh", "n"),
              False, "internal", _lead_nut_check, _lead_nut_volume, _lead_nut_build),
}
DRAWERS: dict = {ID: draw_lead_nut}
LEGENDS: dict = {
    ID: [("Dfl", "диаметр фланца", "Dfl"), ("Tfl", "толщина фланца", "Tfl"),
         ("Dhub", "диаметр ступицы", "Dhub"), ("Hhub", "высота ступицы", "Hhub"),
         ("d", "диаметр резьбы", "d"), ("Dbc", "окружность центров отверстий", "Dbc"),
         ("dh", "диаметр крепёжных отверстий", "dh"), ("n", "число отверстий", "n")],
}
