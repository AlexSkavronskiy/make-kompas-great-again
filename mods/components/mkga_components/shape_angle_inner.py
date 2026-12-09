"""Два исполнения внутренних уголков для пазов профиля."""
import math

from .shapes import Shape, ShapeError, _need, _positive

SLOT_KEYS = ("L", "H", "B", "b", "tx", "tz", "flange", "px", "pz", "d")
FLAT_KEYS = ("L", "b", "t", "p", "pitch", "d")


def corner(leg, height, tx, tz):
    """Контур с полками толщиной tx вдоль X и tz вдоль Z."""
    return [(0, 0), (leg, 0), (leg, tz), (tx, tz), (tx, height), (0, height)]


def extrude_corner(part, points, width):
    """Выдавить L-образное сечение симметрично плоскости XOZ."""
    with part.sketch("XOZ") as body:
        body.polyline([(x, -z) for x, z in points])
    part.extrude(body, width, direction="middle")


def slot_check(dims, length):
    """Проверить поля отверстий и толщину направляющей."""
    _need(dims, SLOT_KEYS, "внутренний пазовый уголок")
    _positive(dims, SLOT_KEYS)
    L, H, B, b, tx, tz, flange, px, pz, d = (dims[key] for key in SLOT_KEYS)
    if not d < b < B or not flange < min(tx, tz):
        raise ShapeError("Направляющая и отверстия должны помещаться в широких полках")
    radius = d / 2
    if not tx + radius < px < L - radius or not tz + radius < pz < H - radius:
        raise ShapeError("Отверстие выходит за свободную часть полки")


def slot_volume(dims, length):
    """Объём узкой сердцевины, широких поясков и двух отверстий."""
    L, H, B, b, tx, tz, flange, _, _, d = (dims[key] for key in SLOT_KEYS)
    full = tx * H + tz * (L - tx)
    skirts = flange * (L + H - flange)
    return b * full + (B - b) * skirts - math.pi * (d / 2)**2 * (tx + tz)


def slot_build(part, dims, length):
    """Построить направляющие и отверстия поперёк каждой полки."""
    L, H, B, b, tx, tz, flange, px, pz, d = (dims[key] for key in SLOT_KEYS)
    extrude_corner(part, corner(L, H, tx, tz), b)
    extrude_corner(part, corner(L, H, flange, flange), B)
    for plane, position in (("XOY", px), ("YOZ", -pz)):
        with part.sketch(plane) as hole:
            hole.circle(position, 0, d / 2)
        part.cut_extrude(hole, direction="both")


def slot_drawing(dims, length=None):
    """Боковой вид уголка и вид направляющих монтажной полки."""
    from .drawing import Circle, HIDDEN, Line, _finish, _poly, _rect, dim_h, dim_v, num
    L, H, B, b, tx, tz, flange, px, pz, d = (dims[key] for key in SLOT_KEYS)
    gap = max(L, H) / 8
    offset = L + 2 * gap
    prims = _poly(corner(L, H, tx, tz))
    prims += [Line(tx, flange, L, flange, HIDDEN), Line(flange, tz, flange, H, HIDDEN)]
    prims += _rect(offset, 0, offset + B, H)
    prims += [Line(offset + x, 0, offset + x, H) for x in ((B-b)/2, (B+b)/2)]
    prims.append(Circle(offset + B/2, pz, d/2))
    dim_h(prims, 0, L, 0, -gap, f"L {num(L)}", gap/3)
    dim_h(prims, offset, offset + B, H, H + gap, f"B {num(B)}", gap/3)
    dim_v(prims, 0, H, 0, -gap, f"H {num(H)}", gap/3)
    return _finish(prims, [(-2*gap, -2*gap, offset+B+gap, H+2*gap)])


def flat_centers(dims):
    """Координаты четырёх отверстий плоского уголка."""
    for position in (dims["p"], dims["p"] + dims["pitch"]):
        yield position, dims["b"] / 2
        yield dims["b"] / 2, position


def flat_check(dims, length):
    """Проверить, что отверстия раздельны и не вскрывают кромки."""
    _need(dims, FLAT_KEYS, "внутренний плоский уголок")
    _positive(dims, FLAT_KEYS)
    L, b, t, p, pitch, d = (dims[key] for key in FLAT_KEYS)
    if not d < min(b, pitch) or not b + d / 2 <= p < p + pitch < L - d / 2:
        raise ShapeError("Отверстия должны помещаться на полках и не пересекаться")


def flat_volume(dims, length):
    """Площадь плоского уголка без отверстий, умноженная на толщину."""
    L, b, t, _, _, d = (dims[key] for key in FLAT_KEYS)
    return (b * (2 * L - b) - math.pi * d**2) * t


def flat_build(part, dims, length):
    """Выдавить контур уголка и прорезать отверстия под вставки."""
    L, b, t, _, _, d = (dims[key] for key in FLAT_KEYS)
    extrude_corner(part, corner(L, L, b, b), t)
    with part.sketch("XOZ") as holes:
        for x, z in flat_centers(dims):
            holes.circle(x, -z, d / 2)
    part.cut_extrude(holes, direction="both")


def flat_drawing(dims, length=None):
    """Вид плоского уголка со всеми крепёжными отверстиями."""
    from .drawing import Circle, _finish, _poly, dim_h, dim_v, num
    L, b, _, _, _, d = (dims[key] for key in FLAT_KEYS)
    gap = L / 8
    prims = _poly(corner(L, L, b, b))
    prims += [Circle(x, z, d / 2) for x, z in flat_centers(dims)]
    dim_h(prims, 0, L, 0, -gap, f"L {num(L)}", gap / 3)
    dim_v(prims, 0, b, L, L + gap, f"b {num(b)}", gap / 3)
    return _finish(prims, [(-gap, -2*gap, L+3*gap, L+gap)])


SHAPES = {
    "angle_inner_slot": Shape("angle_inner_slot", "Уголок внутренний пазовый", SLOT_KEYS, False, "",
                              slot_check, slot_volume, slot_build),
    "angle_inner_flat": Shape("angle_inner_flat", "Уголок внутренний плоский", FLAT_KEYS, False, "",
                              flat_check, flat_volume, flat_build),
}
DRAWERS = {"angle_inner_slot": slot_drawing, "angle_inner_flat": flat_drawing}
LEGENDS = {
    "angle_inner_slot": list(zip(SLOT_KEYS, ("длина нижней полки", "длина стоячей полки",
        "ширина по буртикам", "ширина направляющей", "толщина вертикальной полки",
        "толщина нижней полки", "толщина буртика", "ось отверстия от угла X",
        "ось отверстия от угла Z", "диаметр отверстия"), SLOT_KEYS)),
    "angle_inner_flat": list(zip(FLAT_KEYS, ("длина полки", "ширина полки", "толщина полосы",
        "ближняя ось от угла", "шаг отверстий", "диаметр отверстия"), FLAT_KEYS)),
}
