"""Форма (C04): шайба стопорная с лапкой (DIN 93). Контракт: mkga_components/shape_contract.md.

Плоская пластина толщиной s: кольцо диаметром d2, к которому примыкает прямоугольная лапка шириной b и длиной l от
центра, с отверстием d1. Отогнутая часть лапки не моделируется, радиус перехода r тоже (углы лапки острые).
"""

from __future__ import annotations

import math

from .shapes import Shape, ShapeError, _need, _positive


def _tab_geometry(dims):
    """Радиус кольца, полудлина лапки, координата и угол точки стыка лапки с кольцом."""
    r = dims["d2"] / 2.0
    y = dims["b"] / 2.0
    x = math.sqrt(r * r - y * y)
    return r, y, x, math.degrees(math.atan2(y, x))


def _tab_area(dims) -> float:
    """Площадь контура: круг d2 плюс прямоугольник b x l минус их общая часть (по теореме Грина)."""
    r, y, x, _angle = _tab_geometry(dims)
    overlap = y * x + r * r * math.asin(y / r)
    return math.pi * r * r + dims["b"] * dims["l"] - overlap


def _tab_check(dims, length):
    _need(dims, ("d1", "d2", "b", "l", "s"), "шайба с лапкой")
    _positive(dims, ("d1", "d2", "b", "l", "s"))
    if dims["d1"] >= dims["d2"]:
        raise ShapeError("диаметр отверстия d1 должен быть меньше наружного диаметра d2")
    if dims["b"] >= dims["d2"]:
        raise ShapeError("ширина лапки b должна быть меньше наружного диаметра d2")
    if dims["l"] <= dims["d2"] / 2.0:
        raise ShapeError("длина лапки l должна быть больше радиуса кольца d2/2")


def _tab_volume(dims, length):
    return (_tab_area(dims) - math.pi * (dims["d1"] / 2.0) ** 2) * dims["s"]


def _tab_build(part, dims, length):
    r, y, x, angle = _tab_geometry(dims)
    with part.sketch("XOZ") as sk:
        sk.arc(0.0, 0.0, r, angle, 360.0 - angle)          # против часовой вокруг кольца, мимо лапки
        sk.line(x, -y, dims["l"], -y)
        sk.line(dims["l"], -y, dims["l"], y)
        sk.line(dims["l"], y, x, y)
        sk.circle(0.0, 0.0, dims["d1"] / 2.0)
    part.extrude(sk, dims["s"], direction="reverse")        # тело ниже плоскости XOZ


def draw_tab_washer(dims, length=None) -> Drawing:
    """Шайба с лапкой: разрез кольца слева и вид сверху с прямоугольной лапкой справа."""
    d1, d2, b, l, s = (dims[k] for k in ("d1", "d2", "b", "l", "s"))
    r, y, x, angle = _tab_geometry(dims)
    gap = 0.18 * d2
    text = 0.03 * d2 + 0.3
    prims: list = []
    # разрез кольца по оси
    for sign in (-1, 1):
        x_in, x_out = sign * d1 / 2.0, sign * d2 / 2.0
        prims += _poly([(x_in, 0.0), (x_out, 0.0), (x_out, -s), (x_in, -s)])
    prims += [Line(-d1 / 2.0, 0.0, d1 / 2.0, 0.0, THIN), Line(-d1 / 2.0, -s, d1 / 2.0, -s, THIN)]
    _center_v(prims, 0.0, gap * 0.5, -s - gap * 0.5)
    dim_h(prims, -d2 / 2.0, d2 / 2.0, 0.0, gap, f"d2 {num(d2)}", text)
    dim_h(prims, -d1 / 2.0, d1 / 2.0, -s, -s - gap, f"d1 {num(d1)}", text)
    dim_v(prims, -s, 0.0, d2 / 2.0, d2 / 2.0 + gap, f"s {num(s)}", text)
    side = (-d2 / 2.0 - gap * 0.6, -s - gap * 1.8, d2 / 2.0 + gap * 2.8, gap * 1.8)
    # вид сверху: дуга кольца и прямоугольная лапка
    cx = side[2] + gap + r
    cy = -s / 2.0
    steps = 48
    arc = [(cx + r * math.cos(math.radians(angle + (360.0 - 2.0 * angle) * i / steps)),
            cy + r * math.sin(math.radians(angle + (360.0 - 2.0 * angle) * i / steps))) for i in range(steps + 1)]
    prims += _poly(arc, close=False)
    prims += _poly([(cx + x, cy - y), (cx + l, cy - y), (cx + l, cy + y), (cx + x, cy + y)], close=False)
    prims.append(Circle(cx, cy, d1 / 2.0))
    _center_h(prims, cx - r - gap * 0.5, cx + l + gap * 0.5, cy)
    _center_v(prims, cx, cy - r - gap * 0.5, cy + r + gap * 0.5)
    dim_h(prims, cx - r, cx + r, cy - y, cy - y - gap, f"d2 {num(d2)}", text)
    dim_h(prims, cx, cx + l, cy + y, cy + y + gap, f"l {num(l)}", text)
    dim_v(prims, cy - y, cy + y, cx + l, cx + l + gap, f"b {num(b)}", text)
    top = (cx - r - gap * 0.6, cy - r - gap * 1.8, cx + l + gap * 2.8, cy + r + gap * 1.8)
    return _finish(prims, [side, top], (("Разрез по оси", "слева"), ("Вид сверху (лапка условно плоская)", "справа")))


SHAPES: dict = {
    "washer_tab": Shape("washer_tab", "Шайба стопорная с лапкой", ("d1", "d2", "b", "l", "s"), False, "",
                        _tab_check, _tab_volume, _tab_build),
}

DRAWERS: dict = {"washer_tab": draw_tab_washer}

LEGENDS: dict = {
    "washer_tab": [("d1", "диаметр отверстия", "d1"), ("d2", "наружный диаметр кольца", "d2"),
                   ("b", "ширина лапки", "b"), ("l", "длина лапки от центра", "l"), ("s", "толщина", "s")],
}

# drawing импортируется после словарей: shapes и drawing подгружают модули форм друг из друга, и такой порядок
# не оставляет этот модуль без DRAWERS/LEGENDS в момент, когда drawing обходит EXTRA_MODULES.
from .drawing import (Drawing, Circle, Line, THIN, dim_h, dim_v, num, _poly, _center_h, _center_v, _finish)  # noqa: E402
