"""Форма C04: подшипник шариковый радиальный однорядный (ISO 15).

Упрощение: сплошное кольцо (тело вращения прямоугольника) без шариков, сепаратора, защитных шайб и фасок
(см. notes в таблице). Ось детали OY, верх в плоскости XOZ (y = 0), тело ниже. Объём pi/4·(D² − d²)·B.
"""

from __future__ import annotations

from typing import Mapping

from .shapes import Point, Shape, ShapeError, _need, _positive, _revolve_profile, revolved_volume


def _bearing_profile(dims: Mapping[str, float]) -> list[Point]:
    r_in, r_out, width = dims["d"] / 2.0, dims["D"] / 2.0, dims["B"]
    return [(r_in, 0.0), (r_out, 0.0), (r_out, -width), (r_in, -width)]


def _bearing_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d", "D", "B"), "подшипник")
    _positive(dims, ("d", "D", "B"))
    if dims["D"] <= dims["d"]:
        raise ShapeError("наружный диаметр D должен быть больше диаметра отверстия d")


def _bearing_volume(dims: Mapping[str, float], length: float | None) -> float:
    return revolved_volume(_bearing_profile(dims))


def _bearing_build(part, dims: Mapping[str, float], length: float | None) -> None:
    _revolve_profile(part, _bearing_profile(dims))


def draw_bearing_ball(dims: Mapping[str, float], length: float | None = None):
    """Подшипник: разрез по оси (кольцо) и вид с торца."""
    from .drawing import Circle, Line, THIN, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num

    d, big_d, width = dims["d"], dims["D"], dims["B"]
    gap = 0.18 * big_d
    text = 0.03 * big_d + 0.3
    prims: list = []
    for sign in (-1, 1):
        prims += _poly([(sign * d / 2, 0), (sign * big_d / 2, 0), (sign * big_d / 2, -width), (sign * d / 2, -width)])
    prims += [Line(-d / 2, 0, d / 2, 0, THIN), Line(-d / 2, -width, d / 2, -width, THIN)]
    _center_v(prims, 0, gap * 0.5, -width - gap * 0.5)
    dim_h(prims, -big_d / 2, big_d / 2, 0, gap, f"D {num(big_d)}", text)
    dim_h(prims, -d / 2, d / 2, -width, -width - gap, f"d {num(d)}", text)
    dim_v(prims, -width, 0, big_d / 2, big_d / 2 + gap, f"B {num(width)}", text)
    side = (-big_d / 2 - gap * 0.6, -width - gap * 1.8, big_d / 2 + gap * 2.8, gap * 1.8)
    cx = side[2] + gap + big_d / 2
    cy = -width / 2
    prims += [Circle(cx, cy, big_d / 2), Circle(cx, cy, d / 2)]
    _center_h(prims, cx - big_d / 2 - gap * 0.5, cx + big_d / 2 + gap * 0.5, cy)
    _center_v(prims, cx, cy - big_d / 2 - gap * 0.5, cy + big_d / 2 + gap * 0.5)
    end = (cx - big_d / 2 - gap * 0.6, cy - big_d / 2 - gap * 0.6,
           cx + big_d / 2 + gap * 0.6, cy + big_d / 2 + gap * 0.6)
    return _finish(prims, [side, end], (("Разрез по оси", "слева"), ("Вид с торца", "справа")))


SHAPES: dict[str, Shape] = {
    "bearing_ball": Shape("bearing_ball", "Подшипник шариковый радиальный однорядный (упрощённо, кольцо)",
                          ("d", "D", "B"), False, "", _bearing_check, _bearing_volume, _bearing_build),
}

DRAWERS: dict = {"bearing_ball": draw_bearing_ball}

LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "bearing_ball": [("d", "диаметр отверстия", "d"), ("D", "наружный диаметр", "D"), ("B", "ширина", "B")],
}
