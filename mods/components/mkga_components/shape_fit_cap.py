"""Колпачок с одним глухим цанговым гнездом."""
import math

from .shape_fit_common import (body_outline, build_port, cylinder, draw_ring, port_check,
                               profile_volume, revolve, ring, ring_volume)
from .shapes import Shape, ShapeError, _need, _positive

KEYS = ("t", "D", "ins", "L")


def check(dims, length):
    _need(dims, KEYS, "колпачок")
    _positive(dims, KEYS)
    if dims["t"] >= dims["D"]:
        raise ShapeError("Диаметр трубки должен быть меньше диаметра корпуса")
    if dims["ins"] >= dims["L"]:
        raise ShapeError("Глубина глухого гнезда должна быть меньше длины колпачка")
    port_check(dims, dims["ins"], dims["L"], "колпачок")


def body(dims, g):
    return cylinder(-dims["L"], -g.hr, g.r, c1=g.c)


def volume(dims, length):
    g = ring(dims["D"], dims["t"])
    return profile_volume(body(dims, g)) + ring_volume(g) - math.pi * g.a**2 * dims["ins"]


def build(part, dims, length):
    g = ring(dims["D"], dims["t"])
    revolve(part, body(dims, g), "OY")
    build_port(part, g, "OY", 0.0, 1.0, dims["ins"])


def draw(dims, length=None):
    from .drawing import HIDDEN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, diameter, depth, total = (dims[key] for key in KEYS)
    g = ring(diameter, t)
    gap = max(total, diameter) * 0.12
    size = gap * 0.3
    prims = _poly(body_outline(g, -total, -g.hr, False, True))
    draw_ring(prims, g, 0.0, 1.0)
    prims.extend([Line(-g.a, 0, -g.a, -depth, HIDDEN), Line(g.a, 0, g.a, -depth, HIDDEN),
                  Line(-g.a, -depth, g.a, -depth, HIDDEN)])
    _center_v(prims, 0, gap, -total-gap)
    dim_v(prims, -total, 0, -g.r, -g.r-gap, f"L {num(total)}", size)
    dim_v(prims, -depth, 0, g.r, g.r+gap, f"ins {num(depth)}", size)
    dim_h(prims, -g.r, g.r, -total, -total-gap, f"D {num(diameter)}", size)
    dim_h(prims, -g.a, g.a, 0, gap, f"t {num(t)}", size)
    return _finish(prims, [(-g.r-3*gap, -total-3*gap, g.r+3*gap, 3*gap)],
                   (("Вид спереди", "слева"),))


SHAPES = {"fit_cap": Shape("fit_cap", "Колпачок цанговый", KEYS, False, "", check, volume, build)}
DRAWERS = {"fit_cap": draw}
LEGENDS = {"fit_cap": [("t", "наружный диаметр трубки", "t"), ("D", "диаметр корпуса", "D"),
                       ("ins", "глубина гнезда", "ins"), ("L", "общая длина", "L")]}
