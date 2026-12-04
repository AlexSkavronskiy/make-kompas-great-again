"""Формы C04: рельс и каретка линейной направляющей HIWIN (HG и MG).

Упрощения (подробно в notes таблиц):
- рельс это прямоугольное сечение WR × HR (дорожки качения, фаски и крепёжный винт не моделируются), отверстия d
  сквозные с зенковкой D глубиной h сверху, шаг P, первое на E от торца;
- каретка это коробка W × (H − H1) × L с прямоугольным пазом под рельс WR × (HR − H1) снизу по всей длине;
  крепёжные отверстия гладкие (резьба условным изображением не показывается), их диаметр равен внутреннему диаметру
  резьбы M по крупному шагу ISO 261 (условно: в черновике только обозначение Mxl).

Ось детали: рельс вдоль OZ, каретка вдоль OZ, верх в плоскости XOZ (y = 0), тело ниже (y < 0). Отверстия
направлены вдоль OY, поэтому их эскизы лежат на XOZ (x эскиза это +X, y эскиза это −Z, см. docs/MODEL3D.md).
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Shape, ShapeError, _need, _positive, internal_minor_diameter

# Крупный шаг метрической резьбы по ISO 261: нужен только для внутреннего диаметра гладких отверстий под резьбу M.
# В черновиках крепежа задано лишь обозначение Mxl, поэтому шаг принят условно.
_COARSE_PITCH = ((2.0, 0.4), (2.5, 0.45), (3.0, 0.5), (3.5, 0.6), (4.0, 0.7), (5.0, 0.8), (6.0, 1.0),
                 (8.0, 1.25), (10.0, 1.5), (12.0, 1.75))


def _rail_holes(dims: Mapping[str, float], length: float) -> list[float]:
    """Координаты отверстий вдоль рельса: n = floor((l − 2·E)/P) + 1, первое на E от торца."""
    e, pitch = float(dims["E"]), float(dims["P"])
    n = int(math.floor((float(length) - 2.0 * e) / pitch + 1e-9)) + 1
    return [e + k * pitch for k in range(max(n, 0))]


def _rail_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("WR", "HR", "D", "h", "d", "P", "E"), "рельс")
    _positive(dims, ("WR", "HR", "D", "h", "d", "P", "E"))
    if dims["d"] >= dims["D"]:
        raise ShapeError("диаметр зенковки D должен быть больше диаметра отверстия d")
    if dims["D"] > dims["WR"]:
        raise ShapeError("зенковка шире рельса WR")
    if dims["h"] >= dims["HR"]:
        raise ShapeError("глубина зенковки h должна быть меньше высоты рельса HR")
    if dims["P"] <= dims["D"]:
        raise ShapeError("шаг отверстий P должен быть больше диаметра зенковки D")
    if dims["E"] <= dims["D"] / 2.0:
        raise ShapeError("отступ E должен быть больше радиуса зенковки")
    if length is None or length <= 0:
        raise ShapeError("длина рельса должна быть больше нуля")
    if length < 2.0 * dims["E"]:
        raise ShapeError("длина рельса должна быть не меньше 2·E (два отступа до первых отверстий)")


def _rail_volume(dims: Mapping[str, float], length: float | None) -> float:
    holes = _rail_holes(dims, float(length))
    through = math.pi * (dims["d"] / 2.0) ** 2 * dims["HR"]
    counterbore = math.pi * ((dims["D"] / 2.0) ** 2 - (dims["d"] / 2.0) ** 2) * dims["h"]
    return dims["WR"] * dims["HR"] * float(length) - len(holes) * (through + counterbore)


def _rail_build(part, dims: Mapping[str, float], length: float | None) -> None:
    wr, hr, d, big_d, h = dims["WR"], dims["HR"], dims["d"], dims["D"], dims["h"]
    length = float(length)
    with part.sketch("XOY") as section:
        section.rect(-wr / 2.0, -hr, wr, hr)
    part.extrude(section, length)
    for z in _rail_holes(dims, length):
        with part.sketch("XOZ") as hole:                    # y эскиза на XOZ это −Z
            hole.circle(0.0, -z, d / 2.0)
        part.cut_extrude(hole, direction="both")
        with part.sketch("XOZ") as counterbore:
            counterbore.circle(0.0, -z, big_d / 2.0)
        part.cut_extrude(counterbore, h, direction="both")  # вверх воздух, вниз в тело на h


def _thread_pitch(diameter: float) -> float:
    pitch = _COARSE_PITCH[0][1]
    for dia, p in _COARSE_PITCH:
        if dia <= diameter + 1e-9:
            pitch = p
    return pitch


def _thread_minor(dims: Mapping[str, float]) -> float:
    """Внутренний диаметр резьбы M (гладкое отверстие): по крупному шагу ISO 261, если шаг не задан."""
    return internal_minor_diameter(dims["M"], dims.get("P") or _thread_pitch(dims["M"]))


def _block_hole_depth(dims: Mapping[str, float]) -> float:
    """Глубина крепёжных отверстий от верха: Md, а без Md или при Md больше высоты коробки — насквозь."""
    box_height = dims["H"] - dims["H1"]
    depth = dims.get("Md")
    return box_height if depth is None or depth >= box_height else float(depth)


def _block_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("W", "H", "H1", "L", "B", "C", "WR", "HR", "M"), "каретка")
    _positive(dims, ("W", "H", "H1", "L", "B", "C", "WR", "HR", "M"))
    if dims["H"] <= dims["HR"]:
        raise ShapeError("высота сборки H должна быть больше высоты рельса HR")
    box_height, channel = dims["H"] - dims["H1"], dims["HR"] - dims["H1"]
    if box_height <= 0 or channel <= 0:
        raise ShapeError("зазор H1 должен быть меньше высоты сборки H и высоты рельса HR")
    if dims["WR"] >= dims["W"]:
        raise ShapeError("паз рельса WR должен быть уже каретки W")
    minor = _thread_minor(dims)
    if dims["B"] + minor > dims["W"]:
        raise ShapeError("крепёжные отверстия выходят за ширину каретки W")
    if dims["C"] + minor > dims["L"]:
        raise ShapeError("крепёжные отверстия выходят за длину каретки L")
    if dims["B"] - minor < dims["WR"]:
        raise ShapeError("крепёжные отверстия попадают в паз рельса")
    if not _block_hole_depth(dims) > 0:
        raise ShapeError("глубина крепёжных отверстий должна быть больше нуля")


def _block_volume(dims: Mapping[str, float], length: float | None) -> float:
    box_height, channel = dims["H"] - dims["H1"], dims["HR"] - dims["H1"]
    holes = 4.0 * math.pi * (_thread_minor(dims) / 2.0) ** 2 * _block_hole_depth(dims)
    return (dims["W"] * box_height - dims["WR"] * channel) * dims["L"] - holes


def _block_build(part, dims: Mapping[str, float], length: float | None) -> None:
    w, box_height = dims["W"], dims["H"] - dims["H1"]
    wr, channel, big_l = dims["WR"], dims["HR"] - dims["H1"], dims["L"]
    with part.sketch("XOY") as section:
        section.rect(-w / 2.0, -box_height, w, box_height)
    part.extrude(section, big_l)
    with part.sketch("XOY") as groove:                       # паз под рельс снизу по всей длине (низ на 1 мм ниже тела)
        groove.rect(-wr / 2.0, -box_height - 1.0, wr, channel + 1.0)
    part.cut_extrude(groove, direction="both")
    depth = _block_hole_depth(dims)
    through = depth >= box_height - 1e-9
    minor = _thread_minor(dims)
    for x in (-dims["B"] / 2.0, dims["B"] / 2.0):
        for z in (big_l / 2.0 - dims["C"] / 2.0, big_l / 2.0 + dims["C"] / 2.0):
            with part.sketch("XOZ") as hole:                 # y эскиза на XOZ это −Z
                hole.circle(x, -z, minor / 2.0)
            part.cut_extrude(hole, None if through else depth, direction="both")


def draw_linear_rail(dims: Mapping[str, float], length: float | None = None):
    """Рельс: вид сбоку с отверстиями и вид сверху с зенковкой (длинный рельс рисуется укороченным)."""
    from .drawing import (Circle, HIDDEN, Line, THIN, _center_h, _finish, _rect, dim_h, dim_v, num)

    wr, hr, big_d, h, d, pitch, e = (dims[x] for x in ("WR", "HR", "D", "h", "d", "P", "E"))
    real_l = float(length or 1000.0)
    shown = min(real_l, max(4.0 * hr, 2.0 * e + pitch))
    gap = 0.12 * max(shown, hr, wr)
    text = 0.025 * max(shown, hr, wr) + 0.3
    holes = _rail_holes(dims, real_l)
    prims: list = []
    # вид сбоку: прямоугольник HR × shown, отверстия невидимыми линиями
    prims += _rect(0.0, 0.0, shown, -hr)
    for z in holes:
        if z + big_d / 2.0 > shown:
            continue
        prims += [Line(z - d / 2.0, 0.0, z - d / 2.0, -hr, HIDDEN), Line(z + d / 2.0, 0.0, z + d / 2.0, -hr, HIDDEN),
                  Line(z - big_d / 2.0, -h, z + big_d / 2.0, -h, HIDDEN)]
    if shown < real_l:
        x = shown * 0.55
        prims += [Line(x - 0.3 * hr, 0.0, x, -0.2 * hr, THIN), Line(x, -0.2 * hr, x + 0.3 * hr, -hr, THIN)]
    _center_h(prims, -gap * 0.4, shown + gap * 0.4, -hr / 2.0)
    dim_h(prims, 0.0, shown, -hr, -hr - gap, f"l {num(real_l)}", text)
    dim_v(prims, -hr, 0.0, shown, shown + gap, f"HR {num(hr)}", text)
    if holes:
        first = holes[0]
        dim_h(prims, 0.0, first, 0.0, gap, f"E {num(e)}", text)
        dim_v(prims, -h, 0.0, -big_d / 2.0, -big_d / 2.0 - gap, f"h {num(h)}", text)
        if len(holes) > 1 and holes[1] <= shown:
            dim_h(prims, first, holes[1], -hr, -hr - gap * 2.0, f"P {num(pitch)}", text)
    side = (-gap * 2.4, -hr - gap * 3.2, shown + gap * 1.2, gap * 1.8)
    # вид сверху: полоса WR и окружности D/d
    top0 = side[1] - gap * 1.0 - wr
    prims += _rect(0.0, top0, shown, top0 + wr)
    for z in holes:
        if z + big_d / 2.0 > shown:
            continue
        prims += [Circle(z, top0 + wr / 2.0, big_d / 2.0), Circle(z, top0 + wr / 2.0, d / 2.0, THIN)]
    _center_h(prims, -gap * 0.4, shown + gap * 0.4, top0 + wr / 2.0)
    dim_v(prims, top0, top0 + wr, shown, shown + gap, f"WR {num(wr)}", text)
    if holes:
        z = holes[0]
        dim_h(prims, z - big_d / 2.0, z + big_d / 2.0, top0 + wr, top0 + wr + gap, f"D {num(big_d)}", text)
        dim_h(prims, z - d / 2.0, z + d / 2.0, top0, top0 - gap, f"d {num(d)}", text)
    top = (-gap * 2.4, top0 - gap * 1.8, shown + gap * 1.2, top0 + wr + gap * 1.8)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


def draw_linear_block(dims: Mapping[str, float], length: float | None = None):
    """Каретка: вид с торца (коробка с пазом и рельс условно) и вид сверху с крепёжными отверстиями."""
    from .drawing import (Circle, HIDDEN, Line, THIN, Text, _center_h, _center_v, _finish, _poly, _rect, dim_h, dim_v, num)

    w, big_h, h1, big_l = dims["W"], dims["H"], dims["H1"], dims["L"]
    b, c, wr, hr, thread = (dims[x] for x in ("B", "C", "WR", "HR", "M"))
    box_height, channel = big_h - h1, hr - h1
    gap = 0.12 * max(w, big_h, big_l)
    text = 0.025 * max(w, big_h, big_l) + 0.3
    prims: list = []
    # вид с торца: коробка с пазом снизу, рельс показан тонкой линией (условно)
    outline = [(-w / 2.0, 0.0), (w / 2.0, 0.0), (w / 2.0, -box_height), (wr / 2.0, -box_height),
               (wr / 2.0, -box_height + channel), (-wr / 2.0, -box_height + channel), (-wr / 2.0, -box_height),
               (-w / 2.0, -box_height)]
    prims += _poly(outline)
    prims += _rect(-wr / 2.0, -big_h, wr / 2.0, -big_h + hr, THIN)
    depth = _block_hole_depth(dims)
    for x in (-b / 2.0, b / 2.0):
        prims.append(Line(x, 0.0, x, -min(depth, box_height), HIDDEN))
    _center_v(prims, 0.0, gap * 0.4, -big_h - gap * 0.4)
    dim_h(prims, -w / 2.0, w / 2.0, 0.0, gap, f"W {num(w)}", text)
    dim_v(prims, -big_h, 0.0, -w / 2.0, -w / 2.0 - gap, f"H {num(big_h)}", text)
    dim_v(prims, -big_h, -box_height, w / 2.0, w / 2.0 + gap, f"H1 {num(h1)}", text)
    dim_v(prims, -big_h, -big_h + hr, -wr / 2.0, -wr / 2.0 - gap, f"HR {num(hr)}", text)
    dim_h(prims, -wr / 2.0, wr / 2.0, -big_h, -big_h - gap, f"WR {num(wr)}", text)
    end = (-w / 2.0 - gap * 3.0, -big_h - gap * 2.6, w / 2.0 + gap * 3.2, gap * 1.6)
    # вид сверху: W × L и четыре отверстия B × C
    ox = end[2] + gap * 2.0 + w / 2.0
    prims += _rect(ox - w / 2.0, -big_l / 2.0, ox + w / 2.0, big_l / 2.0)
    for x in (-b / 2.0, b / 2.0):
        for y in (-c / 2.0, c / 2.0):
            prims.append(Circle(ox + x, y, thread / 2.0))
    _center_h(prims, ox - w / 2.0 - gap * 0.4, ox + w / 2.0 + gap * 0.4, 0.0)
    _center_v(prims, ox, -big_l / 2.0 - gap * 0.4, big_l / 2.0 + gap * 0.4)
    dim_h(prims, ox - w / 2.0, ox + w / 2.0, big_l / 2.0, big_l / 2.0 + gap, f"W {num(w)}", text)
    dim_v(prims, -big_l / 2.0, big_l / 2.0, ox + w / 2.0, ox + w / 2.0 + gap, f"L {num(big_l)}", text)
    dim_h(prims, ox - b / 2.0, ox + b / 2.0, -c / 2.0, -big_l / 2.0 - gap, f"B {num(b)}", text)
    dim_v(prims, -c / 2.0, c / 2.0, ox - b / 2.0, ox - b / 2.0 - gap, f"C {num(c)}", text)
    prims.append(Text(ox + b / 2.0 + gap * 0.3, c / 2.0 + gap * 0.3, f"M{num(thread)}", "w"))
    top = (ox - w / 2.0 - gap * 1.8, -big_l / 2.0 - gap * 1.8,
           ox + w / 2.0 + gap * 2.6, big_l / 2.0 + gap * 1.6)
    return _finish(prims, [end, top], (("Вид с торца", "слева"), ("Вид сверху", "справа")))


SHAPES: dict[str, Shape] = {
    "linear_rail": Shape("linear_rail", "Рельс профильной линейной направляющей (упрощённо)",
                         ("WR", "HR", "D", "h", "d", "P", "E"), True, "",
                         _rail_check, _rail_volume, _rail_build),
    "linear_block": Shape("linear_block", "Каретка линейной направляющей (упрощённо)",
                          ("W", "H", "H1", "L", "B", "C", "WR", "HR", "M"), False, "",
                          _block_check, _block_volume, _block_build),
}

DRAWERS: dict = {"linear_rail": draw_linear_rail, "linear_block": draw_linear_block}

LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "linear_rail": [
        ("WR", "ширина рельса", "WR"),
        ("HR", "высота рельса", "HR"),
        ("D", "диаметр зенковки", "D"),
        ("h", "глубина зенковки", "h"),
        ("d", "диаметр отверстия", "d"),
        ("P", "шаг отверстий", "P"),
        ("E", "отступ до 1-го отверстия", "E"),
        ("l", "длина рельса", ""),
    ],
    "linear_block": [
        ("W", "ширина каретки", "W"),
        ("H", "высота сборки", "H"),
        ("H1", "зазор до низа рельса", "H1"),
        ("L", "длина каретки", "L"),
        ("B", "шаг отверстий по ширине", "B"),
        ("C", "шаг отверстий вдоль", "C"),
        ("WR", "ширина рельса", "WR"),
        ("HR", "высота рельса", "HR"),
        ("M", "резьба крепления", "M"),
        ("Md", "глубина отверстия", "Md"),
    ],
}
