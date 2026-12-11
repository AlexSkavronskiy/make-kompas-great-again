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
    run = dims.get("flange_run", L)
    if not (run == L or 0 < run <= L - flange):
        raise ShapeError("Укороченный буртик должен заканчиваться до вертикального буртика")
    chamfer = dims.get("heel_chamfer", 0)
    if not 0 <= chamfer < flange or chamfer > (B - d) / 2:
        raise ShapeError("Фаска пятки должна помещаться в сечении буртика")
    root_radius = dims.get("root_radius", 0)
    if not 0 <= root_radius < min(px - radius - tx, pz - radius - tz):
        raise ShapeError("Внутреннее скругление не должно пересекать отверстия")


def chamfer_volume(slope, y_start, y_end, onset):
    """Объём двух симметричных срезов X и Z, с учётом их пересечения."""
    q_start = max(0, y_start - onset)
    q_end = max(0, y_end - onset)
    # При координате Y обе внешние грани срезаны на q. Убыль площади равна slope*q - q².
    return slope * (q_end**2 - q_start**2) - 2 * (q_end**3 - q_start**3) / 3


def slot_volume(dims, length):
    """Объём узкой сердцевины, широких поясков и двух отверстий."""
    L, H, B, b, tx, tz, flange, _, _, d = (dims[key] for key in SLOT_KEYS)
    full = tx * H + tz * (L - tx)
    run = dims.get("flange_run", L)
    if run == L:
        skirts = flange * (L + H - flange)
        skirt_slope = L + H
    else:
        skirts = flange * (H + run)
        skirt_slope = flange + H + run
    onset = B / 2 - dims.get("heel_chamfer", 0)
    bevels = (chamfer_volume(L + H, 0, b / 2, onset)
              + chamfer_volume(skirt_slope, b / 2, B / 2, onset))
    fillet = b * dims.get("root_radius", 0)**2 * (1 - math.pi / 4)
    return b * full + (B - b) * skirts + fillet - bevels - math.pi * (d / 2)**2 * (tx + tz)


def slot_build(part, dims, length):
    """Построить направляющие и отверстия поперёк каждой полки."""
    L, H, B, b, tx, tz, flange, px, pz, d = (dims[key] for key in SLOT_KEYS)
    root_radius = dims.get("root_radius", 0)
    if root_radius:
        # Эскиз XOZ использует -Z в качестве второй координаты.
        with part.sketch("XOZ") as body:
            body.polyline([(tx, -tz - root_radius), (tx, -H), (0, -H), (0, 0),
                           (L, 0), (L, -tz), (tx + root_radius, -tz)], closed=False)
            body.arc(tx + root_radius, -tz - root_radius, root_radius, 90, 180)
        part.extrude(body, b, direction="middle")
    else:
        extrude_corner(part, corner(L, H, tx, tz), b)
    run = dims.get("flange_run", L)
    if run == L:
        extrude_corner(part, corner(L, H, flange, flange), B)
    else:
        extrude_corner(part, [(0, 0), (flange, 0), (flange, H), (0, H)], B)
        extrude_corner(part, [(L - run, 0), (L, 0), (L, flange), (L - run, flange)], B)
    chamfer = dims.get("heel_chamfer", 0)
    if chamfer:
        # Продолжить контур за пределы тела для сквозного среза наружных рёбер.
        half = B / 2
        for plane, axis in (("XOY", 1), ("YOZ", -1)):
            for side in (-1, 1):
                with part.sketch(plane) as bevel:
                    bevel.polyline([
                        (-axis, side * (half - chamfer - 1)),
                        (axis * (chamfer + 1), side * (half + 1)),
                        (-axis, side * (half + 1)),
                    ])
                part.cut_extrude(bevel, direction="both")
    for plane, position in (("XOY", px), ("YOZ", -pz)):
        with part.sketch(plane) as hole:
            hole.circle(position, 0, d / 2)
        part.cut_extrude(hole, direction="both")


def slot_drawing(dims, length=None):
    """Боковой вид уголка и вид направляющих монтажной полки."""
    from .drawing import Circle, HIDDEN, Line, _arc_points, _finish, _poly, _rect, dim_h, dim_v, num
    L, H, B, b, tx, tz, flange, px, pz, d = (dims[key] for key in SLOT_KEYS)
    gap = max(L, H) / 8
    offset = L + 2 * gap
    root_radius = dims.get("root_radius", 0)
    profile = corner(L, H, tx, tz)
    if root_radius:
        fillet = _arc_points(tx + root_radius, tz + root_radius, root_radius, 1.5 * math.pi, math.pi)
        profile[3:4] = fillet
    prims = _poly(profile)
    run = dims.get("flange_run", L)
    bevel = dims.get("heel_chamfer", 0)
    prims += [Line(max(tx, L - run), flange, L, flange, HIDDEN), Line(flange, tz, flange, H, HIDDEN)]
    if bevel:
        prims += _poly([(offset + bevel, 0), (offset + B - bevel, 0),
                        (offset + B, bevel), (offset + B, H), (offset, H), (offset, bevel)])
    else:
        prims += _rect(offset, 0, offset + B, H)
    rib_start = max(0, bevel - (B - b) / 2)
    prims += [Line(offset + x, rib_start, offset + x, H) for x in ((B-b)/2, (B+b)/2)]
    prims.append(Circle(offset + B/2, pz, d/2))
    dim_h(prims, 0, L, 0, -gap, f"L {num(L)}", gap/3)
    dim_h(prims, offset, offset + B, H, H + gap, f"B {num(B)}", gap/3)
    dim_v(prims, 0, H, 0, -gap, f"H {num(H)}", gap/3)
    if run < L:
        # Вид сверху показывает уступ и отсчёт длины буртика от свободного торца.
        center = -2 * gap - B / 2
        half = B / 2
        narrow = b / 2
        start = L - run
        edge = [(0, half - bevel)]
        if bevel:
            edge.append((bevel, half))
        edge += [(flange, half), (flange, narrow), (start, narrow), (start, half), (L, half)]
        contour = [(x, center + y) for x, y in edge] + [(x, center - y) for x, y in reversed(edge)]
        prims += _poly(contour)
        prims.append(Circle(px, center, d / 2))
        bottom = center - half
        dim_h(prims, start, L, bottom, bottom - gap, f"L₁ {num(run)}", gap/3)
        return _finish(prims, [(-2*gap, bottom-2*gap, offset+B+gap, H+2*gap)])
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
        "ось отверстия от угла Z", "диаметр отверстия"), SLOT_KEYS)) + [
            ("L₁", "буртик от торца полки", "flange_run"),
            ("C", "фаска пятки 45°", "heel_chamfer"),
            ("R", "внутреннее скругление", "root_radius"),
        ],
    "angle_inner_flat": list(zip(FLAT_KEYS, ("длина полки", "ширина полки", "толщина полосы",
        "ближняя ось от угла", "шаг отверстий", "диаметр отверстия"), FLAT_KEYS)),
}
