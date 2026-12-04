"""Форма C04: пружинный штифт DIN 1481 / ISO 8752 (трубка с продольной прорезью).

Контракт: mkga_components/shape_contract.md. Ось детали OY, верх в плоскости XOZ (y = 0), тело ниже.
Сечение на XOZ это кольцо с прорезью: наружный радиус d1/2, внутренний d1/2 - s, прорезь шириной gap
(условно gap = s, в стандарте её ширина не задана). Фаски на торцах не строятся. Объём точно равен
площади этого C-сечения на длину.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Shape, ShapeError, _need, _positive, _strip_area


def _section(dims: Mapping[str, float]) -> tuple[float, float, float]:
    """Радиусы наружный и внутренний, ширина прорези (по умолчанию равна толщине стенки)."""
    r_out = dims["d1"] / 2.0
    r_in = r_out - dims["s"]
    return r_out, r_in, dims.get("gap", dims["s"])


def _check(dims, length):
    _need(dims, ("d1", "s"), "пружинный штифт")
    _positive(dims, ("d1", "s"))
    gap = dims.get("gap", dims["s"])
    if not gap > 0:
        raise ShapeError("ширина прорези должна быть больше нуля")
    if gap >= dims["d1"] - 2.0 * dims["s"]:
        raise ShapeError("прорезь шире отверстия пружинного штифта")
    if length is None or length <= 0:
        raise ShapeError("длина пружинного штифта должна быть больше нуля")


def _volume(dims, length):
    r_out, r_in, gap = _section(dims)
    area = math.pi * (r_out * r_out - r_in * r_in) - _strip_area(r_in, r_out, gap)
    return area * length


def _build(part, dims, length):
    r_out, r_in, gap = _section(dims)
    half = gap / 2.0
    x_out = math.sqrt(r_out * r_out - half * half)
    x_in = math.sqrt(r_in * r_in - half * half)
    a_out = math.degrees(math.asin(half / r_out))
    a_in = math.degrees(math.asin(half / r_in))
    with part.sketch("XOZ") as sk:
        sk.arc(0.0, 0.0, r_out, a_out, 360.0 - a_out)      # наружная дуга в обход прорези
        sk.line(x_out, half, x_in, half)                    # стенка прорези сверху
        sk.arc(0.0, 0.0, r_in, a_in, 360.0 - a_in)          # внутренняя дуга в обход прорези
        sk.line(x_in, -half, x_out, -half)                  # стенка прорези снизу
    part.extrude(sk, length, direction="reverse")           # тело вниз от плоскости XOZ


def _arc_points(cx: float, cy: float, r: float, a0: float, a1: float, steps: int = 64):
    return [(cx + r * math.cos(a0 + (a1 - a0) * i / steps), cy + r * math.sin(a0 + (a1 - a0) * i / steps))
            for i in range(steps + 1)]


def draw_spring_pin(dims: Mapping[str, float], length: float | None = None):
    """Пружинный штифт: вид сбоку (без фасок) и вид с торца с C-сечением и прорезью."""
    from .drawing import (HIDDEN, OUTLINE, Line, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num)

    d1, s = dims["d1"], dims["s"]
    length = float(length)
    r_out, r_in, gap = _section(dims)
    half = gap / 2.0
    big = max(d1, length)
    step = 0.14 * big
    text = 0.025 * big + 0.3

    prims: list = []
    # вид сбоку: труба с продольной прорезью (прорезь показана только на виде с торца)
    prims += _poly([(-r_out, 0.0), (r_out, 0.0), (r_out, -length), (-r_out, -length)])
    prims += [Line(-r_in, 0.0, -r_in, -length, HIDDEN), Line(r_in, 0.0, r_in, -length, HIDDEN)]
    _center_v(prims, 0.0, step * 0.6, -length - step * 0.6)
    dim_h(prims, -r_out, r_out, 0.0, step, f"d1 {num(d1)}", text)
    dim_v(prims, -length, 0.0, r_out, r_out + step, f"l {num(length)}", text)
    side = (-r_out - step * 2.6, -length - step * 1.8, r_out + step * 3.4, step * 1.8)

    # вид с торца: C-сечение
    cx = side[2] + step * 1.5 + r_out
    cy = -d1 / 2.0
    x_out = math.sqrt(r_out * r_out - half * half)
    x_in = math.sqrt(r_in * r_in - half * half)
    a_out = math.asin(half / r_out)
    a_in = math.asin(half / r_in)
    prims += _poly(_arc_points(cx, cy, r_out, a_out, 2.0 * math.pi - a_out), close=False)
    prims += _poly(_arc_points(cx, cy, r_in, 2.0 * math.pi - a_in, a_in), close=False)
    prims += [Line(cx + x_out, cy + half, cx + x_in, cy + half, OUTLINE),
              Line(cx + x_in, cy - half, cx + x_out, cy - half, OUTLINE)]
    _center_h(prims, cx - r_out - step * 0.6, cx + r_out + step * 0.6, cy)
    _center_v(prims, cx, cy - r_out - step * 0.6, cy + r_out + step * 0.6)
    dim_h(prims, cx - r_out, cx - r_in, cy, cy + r_out + step, f"s {num(s)}", text)
    dim_v(prims, cy - half, cy + half, cx + x_out, cx + r_out + step, f"прорезь {num(gap)}", text)
    end = (cx - r_out - step * 0.6, cy - r_out - step * 0.6, cx + r_out + step * 2.4, cy + r_out + step * 1.8)
    return _finish(prims, [side, end], (("Вид сбоку", "слева"), ("Вид с торца (прорезь)", "справа")))


SHAPES: dict[str, Shape] = {
    "pin_spring": Shape("pin_spring", "Пружинный штифт (трубка с продольной прорезью)", ("d1", "s"), True, "",
                        _check, _volume, _build),
}

DRAWERS: dict = {"pin_spring": draw_spring_pin}

LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "pin_spring": [("d1", "наружный диаметр (макс.)", "d1"),
                   ("s", "толщина стенки и прорезь", "s"),
                   ("l", "длина", "")],
}
