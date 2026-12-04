"""Формы C04: муфты Elesa-Ganter GN 2264 (жёсткая разрезная) и GN 2243 (кулачково-дисковая).

Ось детали OY, верх в плоскости XOZ (y = 0), тело ниже. Обе модели упрощены (см. notes в таблицах):
у жёсткой муфты не моделируются прорезь под зажим, винты и шпоночный паз; у кулачково-дисковой — кулачки,
распорка (spider) и отверстие d5, а деление отверстий пополам по длине принято условно.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Point, Shape, ShapeError, _need, _positive, _revolve_profile


def _rigid_profile(dims: Mapping[str, float]) -> list[Point]:
    r_in, r_out, length = dims["d2"] / 2.0, dims["d1"] / 2.0, dims["l1"]
    return [(r_in, 0.0), (r_out, 0.0), (r_out, -length), (r_in, -length)]


def _rigid_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d1", "d2", "l1"), "жёсткая муфта")
    _positive(dims, ("d1", "d2", "l1"))
    if dims["d2"] >= dims["d1"]:
        raise ShapeError("отверстие d2 должно быть меньше наружного диаметра d1")


def _rigid_volume(dims: Mapping[str, float], length: float | None) -> float:
    return math.pi / 4.0 * (dims["d1"] ** 2 - dims["d2"] ** 2) * dims["l1"]


def _rigid_build(part, dims: Mapping[str, float], length: float | None) -> None:
    _revolve_profile(part, _rigid_profile(dims))


def _jaw_profile(dims: Mapping[str, float]) -> list[Point]:
    """Стенка профиля: отверстие d2 сверху и d3 снизу сходятся в середине длины (условное деление)."""
    r1, r2, r3, length = dims["d1"] / 2.0, dims["d2"] / 2.0, dims["d3"] / 2.0, dims["l1"]
    half = length / 2.0
    points: list[Point] = [(r2, 0.0), (r1, 0.0), (r1, -length), (r3, -length), (r3, -half), (r2, -half)]
    out: list[Point] = []                     # при d2 = d3 середина даёт повтор точки: убираем нулевой отрезок
    for point in points:
        if not out or abs(out[-1][0] - point[0]) > 1e-9 or abs(out[-1][1] - point[1]) > 1e-9:
            out.append(point)
    return out


def _jaw_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d1", "d2", "d3", "l1"), "кулачково-дисковая муфта")
    _positive(dims, ("d1", "d2", "d3", "l1"))
    if dims["d2"] >= dims["d1"] or dims["d3"] >= dims["d1"]:
        raise ShapeError("отверстия d2 и d3 должны быть меньше наружного диаметра d1")


def _jaw_volume(dims: Mapping[str, float], length: float | None) -> float:
    half = dims["l1"] / 2.0
    return (math.pi / 4.0 * (dims["d1"] ** 2 - dims["d2"] ** 2) * half
            + math.pi / 4.0 * (dims["d1"] ** 2 - dims["d3"] ** 2) * half)


def _jaw_build(part, dims: Mapping[str, float], length: float | None) -> None:
    _revolve_profile(part, _jaw_profile(dims))


def draw_coupling_rigid(dims: Mapping[str, float], length: float | None = None):
    """Жёсткая муфта: разрез по оси (цилиндр с отверстием) и вид с торца."""
    from .drawing import Circle, Line, THIN, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num

    d1, d2, big_l = dims["d1"], dims["d2"], dims["l1"]
    gap = 0.18 * d1
    text = 0.03 * d1 + 0.3
    prims: list = []
    for sign in (-1, 1):
        prims += _poly([(sign * d2 / 2, 0), (sign * d1 / 2, 0), (sign * d1 / 2, -big_l), (sign * d2 / 2, -big_l)])
    prims += [Line(-d2 / 2, 0, d2 / 2, 0, THIN), Line(-d2 / 2, -big_l, d2 / 2, -big_l, THIN)]
    _center_v(prims, 0, gap * 0.5, -big_l - gap * 0.5)
    dim_h(prims, -d1 / 2, d1 / 2, 0, gap, f"d1 {num(d1)}", text)
    dim_h(prims, -d2 / 2, d2 / 2, -big_l, -big_l - gap, f"d2 {num(d2)}", text)
    dim_v(prims, -big_l, 0, d1 / 2, d1 / 2 + gap, f"l1 {num(big_l)}", text)
    side = (-d1 / 2 - gap * 0.6, -big_l - gap * 1.8, d1 / 2 + gap * 2.8, gap * 1.8)
    cx = side[2] + gap + d1 / 2
    cy = -big_l / 2
    prims += [Circle(cx, cy, d1 / 2), Circle(cx, cy, d2 / 2)]
    _center_h(prims, cx - d1 / 2 - gap * 0.5, cx + d1 / 2 + gap * 0.5, cy)
    _center_v(prims, cx, cy - d1 / 2 - gap * 0.5, cy + d1 / 2 + gap * 0.5)
    end = (cx - d1 / 2 - gap * 0.6, cy - d1 / 2 - gap * 0.6, cx + d1 / 2 + gap * 0.6, cy + d1 / 2 + gap * 0.6)
    return _finish(prims, [side, end], (("Разрез по оси", "слева"), ("Вид с торца", "справа")))


def draw_coupling_jaw(dims: Mapping[str, float], length: float | None = None):
    """Кулачково-дисковая муфта: разрез по оси со ступенчатым отверстием и вид с торца."""
    from .drawing import Circle, Line, THIN, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num

    d1, d2, d3, big_l = dims["d1"], dims["d2"], dims["d3"], dims["l1"]
    half = big_l / 2.0
    gap = 0.18 * d1
    text = 0.03 * d1 + 0.3
    prims: list = []
    for sign in (-1, 1):
        prims += _poly([(sign * d1 / 2, 0), (sign * d2 / 2, 0), (sign * d2 / 2, -half),
                        (sign * d3 / 2, -half), (sign * d3 / 2, -big_l), (sign * d1 / 2, -big_l)])
    prims += [Line(-d2 / 2, 0, d2 / 2, 0, THIN), Line(-d3 / 2, -big_l, d3 / 2, -big_l, THIN)]
    _center_v(prims, 0, gap * 0.5, -big_l - gap * 0.5)
    dim_h(prims, -d1 / 2, d1 / 2, 0, 2 * gap, f"d1 {num(d1)}", text)
    dim_h(prims, -d2 / 2, d2 / 2, 0, gap, f"d2 {num(d2)}", text)
    dim_h(prims, -d3 / 2, d3 / 2, -big_l, -big_l - gap, f"d3 {num(d3)}", text)
    dim_v(prims, -big_l, 0, d1 / 2, d1 / 2 + gap, f"l1 {num(big_l)}", text)
    dim_v(prims, -half, 0, -d1 / 2, -d1 / 2 - gap, f"l1/2 {num(half)}", text)
    side = (-d1 / 2 - gap * 1.8, -big_l - gap * 1.8, d1 / 2 + gap * 2.8, 2 * gap * 1.8)
    cx = side[2] + gap + d1 / 2
    cy = -big_l / 2
    prims += [Circle(cx, cy, d1 / 2), Circle(cx, cy, d2 / 2), Circle(cx, cy, d3 / 2, THIN)]
    _center_h(prims, cx - d1 / 2 - gap * 0.5, cx + d1 / 2 + gap * 0.5, cy)
    _center_v(prims, cx, cy - d1 / 2 - gap * 0.5, cy + d1 / 2 + gap * 0.5)
    end = (cx - d1 / 2 - gap * 0.6, cy - d1 / 2 - gap * 0.6, cx + d1 / 2 + gap * 0.6, cy + d1 / 2 + gap * 0.6)
    return _finish(prims, [side, end], (("Разрез по оси", "слева"), ("Вид с торца", "справа")))


SHAPES: dict[str, Shape] = {
    "coupling_rigid": Shape("coupling_rigid", "Муфта жёсткая разрезная (упрощённо)",
                            ("d1", "d2", "l1"), False, "", _rigid_check, _rigid_volume, _rigid_build),
    "coupling_jaw": Shape("coupling_jaw", "Муфта кулачково-дисковая (упрощённо)",
                          ("d1", "d2", "d3", "l1"), False, "", _jaw_check, _jaw_volume, _jaw_build),
}

DRAWERS: dict = {"coupling_rigid": draw_coupling_rigid, "coupling_jaw": draw_coupling_jaw}

LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "coupling_rigid": [("d1", "наружный диаметр", "d1"), ("d2", "диаметр отверстия", "d2"), ("l1", "длина", "l1")],
    "coupling_jaw": [("d1", "наружный диаметр", "d1"), ("d2", "отверстие сверху", "d2"),
                     ("d3", "отверстие снизу", "d3"), ("l1", "длина", "l1")],
}
