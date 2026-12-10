"""Угловой дроссель с боковой цангой и вертикальным винтом."""
import math

from .shape_fit_common import (body_outline, build_port, cylinder, draw_ring, paint, port_check,
                               profile_volume, revolve, ring, ring_volume)
from .shapes import Shape, ShapeError, _need, _positive, hexagon_area

KEYS = ("t", "D", "reach", "height", "tl", "th", "s")


def layout(dims):
    """Положение упрощённых деталей относительно оси боковой цанги."""
    body_half = dims["D"] / 2
    body_width = max(dims["D"], 2 * dims["s"] / math.sqrt(3))
    top = dims["height"] - dims["tl"] - body_half
    available = top - body_half
    hex_height = min(dims["s"] / 4, available / 3)
    arm_start = body_width / 2
    return body_half, body_width, top, hex_height, arm_start


def check(dims, length):
    """Проверить стенки гнезда и место для винта и резьбы."""
    _need(dims, KEYS, "угловой дроссель")
    _positive(dims, KEYS)
    if dims["t"] >= dims["D"] or dims["th"] > max(dims["s"], dims["D"]):
        raise ShapeError("Трубка и резьба должны помещаться в корпусе")
    half, _, top, _, arm_start = layout(dims)
    if top <= half:
        raise ShapeError("Над корпусом должно оставаться место для регулятора")
    room = dims["reach"] - arm_start
    g = port_check(dims, room * 0.8, room, "угловой дроссель")
    if room <= g.hr + g.c + 0.3:
        raise ShapeError("Под кольцом недостаточно места для корпуса отвода")


def adjuster(dims):
    """Профиль условных контргайки, штока и головки винта над шестигранником."""
    half, _, top, hex_height, _ = layout(dims)
    start = half + hex_height
    rise = top - start
    size = dims["s"]
    return [(0, start), (size * 0.40, start), (size * 0.40, start + rise * 0.25),
            (size * 0.18, start + rise * 0.25), (size * 0.18, top - rise * 0.35),
            (size * 0.34, top - rise * 0.35), (size * 0.34, top), (0, top)]


def arm_profile(dims, g, start):
    """Боковой корпус от плоской грани до основания кольца."""
    return cylinder(start, dims["reach"] - g.hr, g.r, c1=g.c)


def volume(dims, length):
    """Объём непересекающихся участков за вычетом глухого гнезда."""
    half, width, _, hex_height, start = layout(dims)
    reach, diameter = dims["reach"], dims["D"]
    g = ring(diameter, dims["t"])
    thread = math.pi * (dims["th"] / 2)**2 * dims["tl"]
    socket = math.pi * g.a**2 * (reach - start) * 0.8
    return (width**2 * diameter + thread + hexagon_area(dims["s"]) * hex_height
            + profile_volume(adjuster(dims)) + profile_volume(arm_profile(dims, g, start))
            + ring_volume(g) - socket)


def build(part, dims, length):
    """Построить корпус, цангу, резьбовой хвостовик и регулятор."""
    half, width, _, hex_height, start = layout(dims)
    diameter, reach = dims["D"], dims["reach"]
    with part.sketch("XOZ") as body:
        body.rect(-width / 2, -width / 2, width, width)
    part.extrude(body, diameter, direction="middle")

    g = ring(diameter, dims["t"])
    revolve(part, arm_profile(dims, g, start), "OX")
    build_port(part, g, "OX", reach, 1, (reach - start) * 0.8)

    paint(part, "brass")
    tip = -half - dims["tl"]
    revolve(part, cylinder(tip, -half, dims["th"] / 2), "OY")

    # Кольцевая призма шестигранника начинается от верхней грани корпуса.
    with part.sketch("XOZ") as hexagon:
        hexagon.regular_polygon(6, across_flats=dims["s"])
    part.extrude(hexagon, half + hex_height, direction="normal")
    paint(part, "body")
    revolve(part, adjuster(dims), "OY")
    part.thread(dims["th"] / 2, dims["tl"], start_near=(dims["th"] / 2, tip, 0))


def draw(dims, length=None):
    """Вид вдоль Z с высотой, вылетом и размерами резьбы."""
    from .drawing import HIDDEN, Line, _finish, _poly, _rect, dim_h, dim_v, num
    half, width, top, hex_height, start = layout(dims)
    g = ring(dims["D"], dims["t"])
    reach, tip = dims["reach"], -half - dims["tl"]
    gap = dims["height"] / 10
    size = gap / 3
    prims = _rect(-width/2, -half, width/2, half)
    prims += _rect(-dims["s"]/2, half, dims["s"]/2, half+hex_height)
    prims += _rect(-dims["th"]/2, tip, dims["th"]/2, -half)
    edge = adjuster(dims)[1:-1]
    prims += _poly(edge + [(-x, y) for x, y in reversed(edge)])
    prims += _poly(body_outline(g, start, reach-g.hr, False, True, horizontal=True))
    draw_ring(prims, g, reach, 1, horizontal=True)
    for y in (-g.a, g.a):
        prims.append(Line(reach-(reach-start)*0.8, y, reach, y, HIDDEN))
    dim_v(prims, tip, top, -width/2, -width/2-gap, f"L′ {num(dims['height'])}", size)
    dim_v(prims, tip, -half, dims["th"]/2, reach+gap, f"L1 {num(dims['tl'])}", size)
    dim_h(prims, 0, reach, half, top+gap, f"L {num(reach)}", size)
    dim_v(prims, -g.r, g.r, reach, reach+2*gap, f"D1 {num(dims['D'])}", size)
    return _finish(prims, [(-width/2-3*gap, tip-gap, reach+4*gap, top+2*gap)])


SHAPES = {"fit_speed_elbow": Shape("fit_speed_elbow", "Дроссель угловой цанговый", KEYS, False, "external",
                                   check, volume, build)}
DRAWERS = {"fit_speed_elbow": draw}
LEGENDS = {"fit_speed_elbow": [("t", "диаметр трубки", "t"), ("D", "диаметр корпуса отвода", "D"),
                              ("reach", "вылет отвода L", "reach"), ("height", "общая высота L′", "height"),
                              ("tl", "длина резьбы L1", "tl"), ("th", "диаметр резьбы", "th"),
                              ("s", "размер под ключ S", "s")]}
