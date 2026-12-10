"""Литой прямоугольный соединитель с двумя боковыми рёбрами."""
import math

from .shapes import Shape, ShapeError, _need, _positive

KEYS = ("L", "B", "t", "rib", "d", "p", "travel")
LOCATOR_KEYS = ("locator_height", "locator_width", "locator_travel", "locator_near", "locator_far")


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


def rib_edge(dims):
    """Внешняя кромка ребра от свободного торца нижней полки до верхней."""
    leg, wall = dims["L"], dims["t"]
    land = dims.get("rib_land", 0)
    if not land:
        return [(leg, wall), (wall, leg)]
    end = dims["rib_end"]
    return [(leg, end), (leg - land, end), (end, leg - land), (end, leg)]


def rib_section(dims):
    leg, wall = dims["L"], dims["t"]
    return [(wall, wall), (leg, wall), *rib_edge(dims), (wall, leg)] if dims.get("rib_land") else [
        (wall, wall), (leg, wall), (wall, leg)]


def relief_zones(dims):
    """Прямоугольные границы литьевых выемок на наружной стороне полки."""
    near, far = dims["relief_near"], dims["relief_far"]
    center = dims["relief_mid_width"] / 2
    side, outer = dims["relief_side_inner"], dims["relief_side_outer"]
    mount = dims["relief_mount_width"] / 2
    yield near, far, -center, center
    yield near, far, side, outer
    yield near, far, -outer, -side
    for y in columns(dims):
        yield dims["relief_mount_near"], dims["relief_mount_far"], y - mount, y + mount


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
    if "rib_land" in dims or "rib_end" in dims:
        _need(dims, ("rib_land", "rib_end"), "торцы боковых рёбер")
        if not 0 < dims["rib_land"] < dims["L"] - dims["rib_end"] or not dims["t"] < dims["rib_end"]:
            raise ShapeError("Уступы рёбер должны помещаться между полками")
    if any(key in dims for key in LOCATOR_KEYS):
        _need(dims, LOCATOR_KEYS, "установочные выступы")
        _positive(dims, LOCATOR_KEYS)
        r = dims["locator_width"] / 2
        x1, x2 = dims["locator_near"], dims["locator_far"]
        end = abs(columns(dims)[0]) + dims["locator_travel"] / 2 + r
        if not r < x1 < x2 < dims["L"] - r or end >= dims["B"] / 2:
            raise ShapeError("Установочные выступы должны помещаться на полке")
        for start, finish in openings(dims):
            if any(start - radius - r <= x <= finish + radius + r for x in (x1, x2)):
                raise ShapeError("Установочный выступ пересекает крепёжное отверстие")
    if "relief_depth" in dims:
        _need(dims, ("relief_near", "relief_far", "relief_mid_width", "relief_side_inner", "relief_side_outer",
                     "relief_mount_near", "relief_mount_far", "relief_mount_width"), "выемки полок")
        depth = dims["relief_depth"]
        if not 0 < depth < dims["t"]:
            raise ShapeError("Выемка должна оставлять стенку полки")
        for start, end, left, right in relief_zones(dims):
            if not depth < start < end <= dims["L"] or not -dims["B"]/2 <= left < right <= dims["B"]/2:
                raise ShapeError("Выемка выходит за пределы полки")
        for x in columns(dims):
            if not (dims["relief_mid_width"] / 2 <= abs(x) - dims["relief_mount_width"] / 2
                    and abs(x) + dims["relief_mount_width"] / 2 <= dims["relief_side_inner"]):
                raise ShapeError("Выемки полки не должны пересекаться")
        if (dims["relief_mount_width"] < dims["d"]
                or any(start-radius < dims["relief_mount_near"] or end+radius > dims["relief_mount_far"]
                       for start, end in openings(dims))):
            raise ShapeError("Крепёжные отверстия должны помещаться в выемке целиком")
    if not 0 <= dims.get("heel_bevel", 0) <= dims["t"]:
        raise ShapeError("Фаска пятки должна помещаться между полками")


def volume(dims, length):
    """Объём двух полок и двух рёбер за вычетом сквозных отверстий."""
    leg, width, wall, rib, hole = (dims[key] for key in KEYS[:5])
    area = sum(math.pi * (hole / 2)**2 + (end - start) * hole for start, end in openings(dims))
    section = rib_section(dims)
    twice_area = sum(x1 * z2 - x2 * z1 for (x1, z1), (x2, z2) in zip(section, section[1:] + section[:1]))
    locators = 0
    if "locator_height" in dims:
        diameter = dims["locator_width"]
        footprint = math.pi * (diameter / 2)**2 + dims["locator_travel"] * diameter
        locators = 4 * len(columns(dims)) * footprint * dims["locator_height"]
    removed = 2 * len(columns(dims)) * area * wall
    if "relief_depth" in dims:
        pocket_area = sum((end-start) * (right-left) for start, end, left, right in relief_zones(dims))
        removed += 2 * (pocket_area - len(columns(dims)) * area) * dims["relief_depth"]
    removed += width * dims.get("heel_bevel", 0)**2 / 2
    return width * wall * (2 * leg - wall) + rib * twice_area - removed + locators


def cutout(sketch, center, start, end, radius):
    """Круг или продольный паз с полукруглыми концами."""
    if start == end:
        sketch.circle(start, center, radius)
        return
    sketch.arc(start, center, radius, 90, 270)
    sketch.line(start, center - radius, end, center - radius)
    sketch.arc(end, center, radius, 270, 90)
    sketch.line(end, center + radius, start, center + radius)


def locator(sketch, axis, center, radius, travel):
    """Контур продолговатого выступа поперёк полки."""
    lo, hi = center - travel / 2, center + travel / 2
    sketch.arc(axis, lo, radius, 180, 360)
    sketch.line(axis + radius, lo, axis + radius, hi)
    sketch.arc(axis, hi, radius, 0, 180)
    sketch.line(axis - radius, hi, axis - radius, lo)


def build(part, dims, length):
    """Построить заготовку, выбрать полость между рёбрами и прорезать полки."""
    leg, width, wall, rib, hole = (dims[key] for key in KEYS[:5])
    with part.sketch("XOZ") as blank:
        outline = [(0, 0), (leg, 0), *rib_edge(dims), (0, leg)]
        blank.polyline([(x, -z) for x, z in outline])
    part.extrude(blank, width, direction="middle")
    with part.sketch("XOZ") as pocket:
        pocket.polyline([(x, -z) for x, z in rib_section(dims)])
    part.cut_extrude(pocket, width - 2 * rib, direction="middle")
    bevel_size = dims.get("heel_bevel", 0)
    if bevel_size:
        with part.sketch("XOZ") as bevel:
            bevel.polyline([(0, 0), (bevel_size, 0), (0, -bevel_size)])
        part.cut_extrude(bevel, direction="both")
    for plane, sign in (("XOY", 1), ("YOZ", -1)):
        with part.sketch(plane) as holes:
            for center in columns(dims):
                for start, end in openings(dims):
                    left, right = sorted((sign * start, sign * end))
                    cutout(holes, center, left, right, hole / 2)
        part.cut_extrude(holes, direction="both")
        if "relief_depth" in dims:
            with part.sketch(plane) as relief:
                for start, end, left, right in relief_zones(dims):
                    relief.rect(min(sign*start, sign*end), left, end-start, right-left)
            part.cut_extrude(relief, dims["relief_depth"], direction="normal" if sign > 0 else "reverse")
        if "locator_height" in dims:
            with part.sketch(plane) as lugs:
                for center in columns(dims):
                    for x in (dims["locator_near"], dims["locator_far"]):
                        locator(lugs, sign * x, center, dims["locator_width"] / 2, dims["locator_travel"])
            part.extrude(lugs, dims["locator_height"], direction="reverse" if sign > 0 else "normal")


def draw(dims, length=None):
    """Боковой вид рёбер и вид монтажной полки."""
    from .drawing import Circle, HIDDEN, Line, _arc_points, _finish, _poly, _rect, dim_h, dim_v, num
    leg, width, wall, rib, hole = (dims[key] for key in KEYS[:5])
    gap = max(leg, width) / 8
    offset = leg + 2 * gap
    prims = _poly([(0, 0), (leg, 0), *rib_edge(dims), (0, leg)])
    prims += [Line(wall, wall, wall, leg, HIDDEN), Line(wall, wall, leg, wall, HIDDEN)]
    prims += _rect(offset, 0, offset + width, leg)
    prims += [Line(offset + x, wall, offset + x, leg) for x in (rib, width - rib)]
    radius = hole / 2
    for center in columns(dims):
        x = offset + width / 2 + center
        if "locator_height" in dims:
            r = dims["locator_width"] / 2
            half = dims["locator_travel"] / 2 + r
            for loc in (dims["locator_near"], dims["locator_far"]):
                prims += [Line(x-half, loc-r, x+half, loc-r, HIDDEN),
                          Line(x-half, loc+r, x+half, loc+r, HIDDEN)]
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
    if "locator_height" in dims:
        dim_h(prims, -dims["locator_height"], leg, 0, -2*gap,
              f"L₁ {num(leg + dims['locator_height'])}", gap / 3)
    return _finish(prims, [(-2 * gap, -2 * gap, offset + width + gap, leg + 2 * gap)])


SHAPES = {"angle_cast": Shape("angle_cast", "Уголок литой с рёбрами", KEYS, False, "", check, volume, build,
                              volume_tol=0.002)}
DRAWERS = {"angle_cast": draw}
LEGENDS = {"angle_cast": list(zip(KEYS, ("длина полки", "ширина уголка", "толщина полки", "толщина ребра",
                                       "ширина отверстия", "центр первой дуги", "шаг дуг первого паза"), KEYS))}
