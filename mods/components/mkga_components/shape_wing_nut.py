"""Гайка барашковая DIN 315 (C04): упрощённая модель, точный объём.

Ступица это цилиндр d2 высотой m. Крылья заменены одной общей прямоугольной пластиной e x h толщиной g
(g = g1, толщина крыла у края): скругления контура крыла и разная толщина у ступицы (g2) не моделируются.
Отверстие D1 = d - 1,0825*P сквозное, резьба только условным изображением. Ось детали OY, верх в плоскости XOZ.
"""

from __future__ import annotations

import math

from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile, internal_minor_diameter


def _slab_circle_area(width: float, thickness: float, radius: float) -> float:
    """Площадь пересечения прямоугольника width x thickness с кругом радиуса radius.

    Прямоугольник пересекает круг по всей ширине (width >= 2*radius), поэтому площадь это интеграл длины хорды
    по толщине: thickness*sqrt(r^2-a^2) + 2*r^2*asin(a/r), a = thickness/2. Если пластина толще круга,
    круг целиком лежит внутри неё.
    """
    a = thickness / 2.0
    if a >= radius:
        return math.pi * radius * radius
    if width < 2.0 * radius:                 # для модели не требуется: e > d2 > D1
        raise ShapeError("пластина крыла должна быть шире ступицы")
    return thickness * math.sqrt(max(0.0, radius * radius - a * a)) + 2.0 * radius * radius * math.asin(a / radius)


def _wing_check(dims, length):
    _need(dims, ("d", "P", "d2", "e", "h", "g", "m"), "гайка барашковая")
    _positive(dims, ("d", "P", "d2", "e", "h", "g", "m"))
    if dims["e"] <= dims["d2"]:
        raise ShapeError("размах крыльев e должен быть больше диаметра ступицы d2")
    if dims["g"] >= dims["d2"]:
        raise ShapeError("толщина крыла g должна быть меньше диаметра ступицы d2")
    if dims["m"] > dims["h"]:
        raise ShapeError("высота ступицы m не может быть больше общей высоты h")
    bore = internal_minor_diameter(dims["d"], dims["P"])
    if bore <= 0:
        raise ShapeError("шаг резьбы слишком велик для диаметра d")
    if bore >= dims["d2"]:
        raise ShapeError("отверстие под резьбу не помещается в ступицу d2")


def _wing_volume(dims, length):
    d, p, d2, e, h, g, m = (dims[x] for x in ("d", "P", "d2", "e", "h", "g", "m"))
    r, rb = d2 / 2.0, internal_minor_diameter(d, p) / 2.0
    hub = math.pi * r * r * m
    slab = e * h * g
    overlap = _slab_circle_area(e, g, r) * min(m, h)
    # Отверстие: полный круг в ступице плюс часть пластины выше ступицы (там материала только на толщину g).
    hole = math.pi * rb * rb * m + _slab_circle_area(e, g, rb) * max(0.0, h - m)
    return hub + slab - overlap - hole


def _wing_build(part, dims, length):
    d, p, d2, e, h, g, m = (dims[x] for x in ("d", "P", "d2", "e", "h", "g", "m"))
    r = d2 / 2.0
    _revolve_profile(part, [(0.0, 0.0), (r, 0.0), (r, -m), (0.0, -m)])       # ступица
    with part.sketch("XOY") as sk:
        sk.rect(-e / 2.0, -h, e, h)
    part.extrude(sk, g, direction="middle")                                   # крылья: пластина e x h толщиной g
    bore = internal_minor_diameter(d, p)
    with part.sketch("XOZ") as hole:
        hole.circle(0.0, 0.0, bore / 2.0)
    part.cut_extrude(hole, direction="both")                                  # сквозное отверстие
    part.thread(bore / 2.0)


def draw_wing_nut(dims, length=None):
    """Упрощённый чертёж: вид сбоку (прямоугольник крыльев, ступица и отверстие скрытыми) и вид сверху."""
    # Импорт внутри функции: drawing при загрузке сам обходит EXTRA_MODULES и не должен видеть этот модуль недогруженным.
    from .drawing import (HIDDEN, THIN, Circle, Line, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num)
    d, p, d2, e, h, g, m = (dims[x] for x in ("d", "P", "d2", "e", "h", "g", "m"))
    bore = internal_minor_diameter(d, p)
    big = max(e, h)
    gap = 0.08 * big
    text = 0.02 * big + 0.4
    prims: list = []

    # вид сбоку (вдоль Z): общий прямоугольник крыльев; ступица и отверстие за ним
    prims += _poly([(-e / 2, 0.0), (e / 2, 0.0), (e / 2, -h), (-e / 2, -h)])
    prims += _poly([(-d2 / 2, 0.0), (d2 / 2, 0.0), (d2 / 2, -m), (-d2 / 2, -m)], HIDDEN)
    prims += [Line(-bore / 2, 0.0, -bore / 2, -h, HIDDEN), Line(bore / 2, 0.0, bore / 2, -h, HIDDEN)]
    prims += [Line(-d / 2, 0.0, -d / 2, -h, THIN), Line(d / 2, 0.0, d / 2, -h, THIN)]
    _center_v(prims, 0.0, gap * 0.8, -h - gap * 0.8)
    dim_h(prims, -e / 2, e / 2, 0.0, gap, f"e {num(e)}", text)
    dim_v(prims, -h, 0.0, -e / 2, -e / 2 - gap, f"h {num(h)}", text)
    dim_v(prims, -m, 0.0, e / 2, e / 2 + gap, f"m {num(m)}", text)
    dim_h(prims, -d2 / 2, d2 / 2, -h, -h - gap, f"d2 {num(d2)}", text)
    dim_h(prims, -d / 2, d / 2, -h, -h - gap * 2.2, f"d {num(d)}", text)
    side = (-e / 2 - gap * 1.8, -h - gap * 3.2, e / 2 + gap * 2.0, gap * 1.8)

    # вид сверху (вдоль оси): пластина крыльев e x g, ступица и отверстие
    cx = e / 2 + gap * 2.0 + e / 2
    cy = -h / 2
    prims += _poly([(cx - e / 2, cy - g / 2), (cx + e / 2, cy - g / 2),
                    (cx + e / 2, cy + g / 2), (cx - e / 2, cy + g / 2)])
    prims += [Circle(cx, cy, d2 / 2, HIDDEN), Circle(cx, cy, d / 2, THIN), Circle(cx, cy, bore / 2)]
    _center_h(prims, cx - e / 2 - gap * 0.6, cx + e / 2 + gap * 0.6, cy)
    _center_v(prims, cx, cy - g / 2 - gap * 0.6, cy + g / 2 + gap * 0.6)
    dim_h(prims, cx - d2 / 2, cx + d2 / 2, cy, cy + g / 2 + gap, f"d2 {num(d2)}", text)
    dim_v(prims, cy - g / 2, cy + g / 2, cx - e / 2, cx - e / 2 - gap, f"g {num(g)}", text)
    top = (cx - e / 2 - gap * 1.6, cy - g / 2 - gap * 1.4, cx + e / 2 + gap * 1.6, cy + g / 2 + gap * 2.4)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


SHAPES = {
    "wing_nut": Shape("wing_nut", "Гайка барашковая (DIN 315, упрощённая)",
                      ("d", "P", "d2", "e", "h", "g", "m"), False, "internal",
                      _wing_check, _wing_volume, _wing_build),
}

DRAWERS = {"wing_nut": draw_wing_nut}

LEGENDS = {
    "wing_nut": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"),
                 ("d2", "диаметр ступицы у основания", "d2"), ("e", "размах крыльев", "e"),
                 ("h", "общая высота", "h"), ("g", "толщина крыла (у края)", "g"),
                 ("m", "высота ступицы", "m")],
}
