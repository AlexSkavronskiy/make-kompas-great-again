"""Гайка барашковая DIN 315 (C04): ступица и два крыла со скруглёнными вершинами, точный объём.

Ступица — цилиндр d2 высотой m у основания (ось OY, низ детали y = -h, верх крыльев y = 0). Два крыла — одна
тонкая пластина толщиной g = g1 в плоскости XOY (плоскость, содержащая ось OY). Контур крыльев на виде спереди:
прямые боковые грани до скругления, четверть окружности радиуса cr на вершине каждого крыла (cr условный, из
табличных размеров) и скос, сходящий к ступице (крыло сужается к ступице). Ступица накрывает середину пластины,
поэтому пересечение пластины со ступицей (площадь сегмента цилиндра) вычитается из объёма. Отверстие
D1 = d - 1,0825*P сквозное в ступице, резьба — условным изображением.

Объём считается точно: ступица + контур крыльев (шнуровка на тех же точках, что идут в КОМПАС) − пересечение
пластины со ступицей − отверстие. Разные толщины крыла g1/g2 и верхний диаметр ступицы d3 не моделируются.
"""

from __future__ import annotations

import math

from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile, internal_minor_diameter

# Число отрезков, которыми четверть-окружность вершины крыла заменяется в ломаной (условно, для гладкости).
_CORNER_STEPS = 16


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


def _corner_radius(dims) -> float:
    """Радиус скругления вершины крыла (условно): половина меньшего из вылета и подъёма крыла."""
    d2, e, h, m = (dims[k] for k in ("d2", "e", "h", "m"))
    w = (e - d2) / 2.0      # вылет крыла за ступицу
    v = h - m               # подъём крыла над ступицей
    return 0.5 * min(w, v)


def _wing_points(dims) -> list[tuple[float, float]]:
    """Контур двух крыльев на плоскости XOY (вид спереди): замкнутая ломаная, без повторения первой точки."""
    d2, e, h, m = (dims[k] for k in ("d2", "e", "h", "m"))
    r = d2 / 2.0
    v = h - m
    cr = _corner_radius(dims)
    pts = [(-e / 2.0, -h), (e / 2.0, -h), (e / 2.0, -cr)]
    for i in range(1, _CORNER_STEPS):                       # правая вершина: от (e/2, -cr) к (e/2-cr, 0)
        a = math.radians(90.0 * i / _CORNER_STEPS)
        pts.append((e / 2.0 - cr + cr * math.cos(a), -cr + cr * math.sin(a)))
    pts += [(e / 2.0 - cr, 0.0), (r, -v), (-r, -v), (-e / 2.0 + cr, 0.0)]
    for i in range(1, _CORNER_STEPS):                       # левая вершина: от (-e/2+cr, 0) к (-e/2, -cr)
        a = math.radians(90.0 + 90.0 * i / _CORNER_STEPS)
        pts.append((-e / 2.0 + cr + cr * math.cos(a), -cr + cr * math.sin(a)))
    pts.append((-e / 2.0, -cr))
    return pts


def _polygon_area(points) -> float:
    """Площадь замкнутой ломаной по формуле шнуровки (на тех же точках, что идут в эскиз)."""
    n = len(points)
    acc = 0.0
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        acc += x1 * y2 - x2 * y1
    return abs(acc) / 2.0


def _wing_check(dims, length):
    _need(dims, ("d", "P", "d2", "e", "h", "g", "m"), "гайка барашковая")
    _positive(dims, ("d", "P", "d2", "e", "h", "g", "m"))
    if dims["e"] <= dims["d2"]:
        raise ShapeError("размах крыльев e должен быть больше диаметра ступицы d2")
    if dims["g"] >= dims["d2"]:
        raise ShapeError("толщина крыла g должна быть меньше диаметра ступицы d2")
    if dims["m"] >= dims["h"]:
        raise ShapeError("высота ступицы m должна быть меньше общей высоты h")
    bore = internal_minor_diameter(dims["d"], dims["P"])
    if bore <= 0:
        raise ShapeError("шаг резьбы слишком велик для диаметра d")
    if bore >= dims["d2"]:
        raise ShapeError("отверстие под резьбу не помещается в ступицу d2")


def _wing_volume(dims, length):
    d, p, d2, e, h, g, m = (dims[x] for x in ("d", "P", "d2", "e", "h", "g", "m"))
    r, rb = d2 / 2.0, internal_minor_diameter(d, p) / 2.0
    boss = math.pi * r * r * m
    slab = _polygon_area(_wing_points(dims)) * g
    overlap = _slab_circle_area(e, g, r) * m        # пересечение пластины со ступицей (сегмент цилиндра)
    hole = math.pi * rb * rb * m
    return boss + slab - overlap - hole


def _wing_build(part, dims, length):
    d, p, d2, e, h, g, m = (dims[x] for x in ("d", "P", "d2", "e", "h", "g", "m"))
    r = d2 / 2.0
    v = h - m
    _revolve_profile(part, [(0.0, -v), (r, -v), (r, -h), (0.0, -h)])      # ступица: цилиндр d2 x m у основания
    with part.sketch("XOY") as sk:
        sk.polyline(_wing_points(dims))
    part.extrude(sk, g, direction="middle")                                # два крыла толщиной g
    bore = internal_minor_diameter(d, p)
    with part.sketch("XOZ") as hole:
        hole.circle(0.0, 0.0, bore / 2.0)
    part.cut_extrude(hole, direction="both")                               # сквозное отверстие в ступице
    part.thread(bore / 2.0)


def draw_wing_nut(dims, length=None):
    """Упрощённый чертёж: вид сбоку (контур крыльев, ступица и отверстие скрытыми) и вид сверху."""
    # Импорт внутри функции: drawing при загрузке сам обходит EXTRA_MODULES и не должен видеть этот модуль недогруженным.
    from .drawing import (HIDDEN, THIN, Circle, Line, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num)
    d, p, d2, e, h, g, m = (dims[x] for x in ("d", "P", "d2", "e", "h", "g", "m"))
    bore = internal_minor_diameter(d, p)
    r = d2 / 2.0
    v = h - m
    big = max(e, h)
    gap = 0.08 * big
    text = 0.02 * big + 0.4
    prims: list = []

    # вид сбоку (вдоль Z): контур крыльев; ступица и отверстие за ним
    prims += _poly(_wing_points(dims))
    prims += _poly([(-r, -v), (r, -v), (r, -h), (-r, -h)], HIDDEN)
    prims += [Line(-bore / 2, -v, -bore / 2, -h, HIDDEN), Line(bore / 2, -v, bore / 2, -h, HIDDEN)]
    prims += [Line(-d / 2, -v, -d / 2, -h, THIN), Line(d / 2, -v, d / 2, -h, THIN)]
    _center_v(prims, 0.0, gap * 0.8, -h - gap * 0.8)
    dim_h(prims, -e / 2, e / 2, 0.0, gap, f"e {num(e)}", text)
    dim_v(prims, -h, 0.0, -e / 2, -e / 2 - gap, f"h {num(h)}", text)
    dim_v(prims, -h, -v, e / 2, e / 2 + gap, f"m {num(m)}", text)
    dim_h(prims, -r, r, -h, -h - gap, f"d2 {num(d2)}", text)
    dim_h(prims, -d / 2, d / 2, -h, -h - gap * 2.2, f"d {num(d)}", text)
    side = (-e / 2 - gap * 1.8, -h - gap * 3.2, e / 2 + gap * 2.0, gap * 1.8)

    # вид сверху (вдоль оси OY): пластина крыльев e x g, ступица и отверстие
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
    "wing_nut": Shape("wing_nut", "Гайка барашковая (DIN 315)",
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
