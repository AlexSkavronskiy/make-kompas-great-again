"""Литой прямоугольный соединитель с двумя боковыми рёбрами."""
import math

from .shapes import Shape, ShapeError, _need, _positive

KEYS = ("L", "B", "t", "rib", "d", "p", "travel")


def openings(dims):
    """Центры крайних дуг отверстий на каждой полке."""
    centers = [(dims["p"], dims["p"] + dims["travel"])]
    if dims.get("second"):
        second = dims["second"]
        centers.append((second, second + dims.get("travel2", 0)))
    return centers


def columns(dims):
    pitch = dims.get("pitch", 0)
    return (-pitch / 2, pitch / 2) if pitch else (0,)


def check(dims, length):
    """Проверить поля вокруг крепёжных отверстий."""
    _need(dims, KEYS, "литой уголок")
    _positive(dims, KEYS)
    radius = dims["d"] / 2
    for start, end in openings(dims):
        if not dims["t"] + radius < start <= end < dims["L"] - radius:
            raise ShapeError("Крепёжное отверстие выходит за свободную часть полки")
    if len(openings(dims)) > 1 and openings(dims)[1][0] - openings(dims)[0][1] <= 2 * radius:
        raise ShapeError("Крепёжные отверстия на полке пересекаются")
    pitch = dims.get("pitch", 0)
    if pitch < 0 or 0 < pitch <= 2 * radius or abs(columns(dims)[0]) + radius >= dims["B"] / 2 - dims["rib"]:
        raise ShapeError("Крепёжные отверстия должны помещаться между боковыми рёбрами")


def volume(dims, length):
    """Объём двух полок и двух рёбер за вычетом сквозных отверстий."""
    leg, width, wall, rib, hole = (dims[key] for key in KEYS[:5])
    area = sum(math.pi * (hole / 2)**2 + (end - start) * hole for start, end in openings(dims))
    return width * wall * (2 * leg - wall) + rib * (leg - wall)**2 - 2 * len(columns(dims)) * area * wall


def cutout(sketch, center, start, end, radius):
    """Круг или продольный паз с полукруглыми концами."""
    if start == end:
        sketch.circle(start, center, radius)
        return
    sketch.arc(start, center, radius, 90, 270)
    sketch.line(start, center - radius, end, center - radius)
    sketch.arc(end, center, radius, 270, 90)
    sketch.line(end, center + radius, start, center + radius)


def build(part, dims, length):
    """Построить заготовку, выбрать полость между рёбрами и прорезать полки."""
    leg, width, wall, rib, hole = (dims[key] for key in KEYS[:5])
    with part.sketch("XOZ") as blank:
        blank.polyline([(0, 0), (leg, 0), (leg, -wall), (wall, -leg), (0, -leg)])
    part.extrude(blank, width, direction="middle")
    with part.sketch("XOZ") as pocket:
        pocket.polyline([(wall, -wall), (leg, -wall), (wall, -leg)])
    part.cut_extrude(pocket, width - 2 * rib, direction="middle")
    for plane, sign in (("XOY", 1), ("YOZ", -1)):
        with part.sketch(plane) as holes:
            for center in columns(dims):
                for start, end in openings(dims):
                    left, right = sorted((sign * start, sign * end))
                    cutout(holes, center, left, right, hole / 2)
        part.cut_extrude(holes, direction="both")


def draw(dims, length=None):
    """Боковой вид рёбер и вид монтажной полки."""
    from .drawing import Circle, HIDDEN, Line, _arc_points, _finish, _poly, _rect, dim_h, dim_v, num
    leg, width, wall, rib, hole = (dims[key] for key in KEYS[:5])
    gap = max(leg, width) / 8
    offset = leg + 2 * gap
    prims = _poly([(0, 0), (leg, 0), (leg, wall), (wall, leg), (0, leg)])
    prims += [Line(wall, wall, wall, leg, HIDDEN), Line(wall, wall, leg, wall, HIDDEN)]
    prims += _rect(offset, 0, offset + width, leg)
    prims += [Line(offset + x, wall, offset + x, leg) for x in (rib, width - rib)]
    radius = hole / 2
    for center in columns(dims):
        x = offset + width / 2 + center
        for start, end in openings(dims):
            if start == end:
                prims.append(Circle(x, start, radius))
            else:
                lower = _arc_points(x, start, radius, math.pi, 2 * math.pi, 20)
                upper = _arc_points(x, end, radius, 0, math.pi, 20)
                prims += _poly(lower + upper)
    dim_h(prims, 0, leg, 0, -gap, f"L {num(leg)}", gap / 3)
    dim_h(prims, offset, offset + width, leg, leg + gap, f"B {num(width)}", gap / 3)
    dim_v(prims, 0, leg, 0, -gap, f"L {num(leg)}", gap / 3)
    return _finish(prims, [(-2 * gap, -2 * gap, offset + width + gap, leg + 2 * gap)])


SHAPES = {"angle_cast": Shape("angle_cast", "Уголок литой с рёбрами", KEYS, False, "", check, volume, build,
                              volume_tol=0.002)}
DRAWERS = {"angle_cast": draw}
LEGENDS = {"angle_cast": list(zip(KEYS, ("длина полки", "ширина уголка", "толщина полки", "толщина ребра",
                                       "ширина отверстия", "центр первой дуги", "шаг дуг первого паза"), KEYS))}
