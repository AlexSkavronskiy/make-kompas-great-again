"""Внутренние уголки Р.С.И. по геометрии STEP 2033 и 325.1200A.01."""
import math

from .shapes import Shape, ShapeError, _need, _positive

SLOT_KEYS = ("L", "H", "B", "b", "tx", "tz", "fx", "fz", "step", "cx", "cz", "px", "pz", "d")
FLAT_KEYS = ("L", "b", "t", "p", "pitch", "d", "boss", "height", "c", "relief", "inset")


def slot_outline(d):
    return [(0, 0), (d["L"], 0), (d["L"], d["tz"]), (d["tx"], d["tz"]),
            (d["tx"], d["H"]), (0, d["H"])]


def slot_check(d, length):
    _need(d, SLOT_KEYS, "ступенчатый уголок")
    _positive(d, SLOT_KEYS)
    if not d["d"] < d["b"] < d["B"] or max(d["cx"], d["cz"]) > (d["B"] - d["b"]) / 2:
        raise ShapeError("Фаски и отверстия должны помещаться в направляющей")
    if not d["cx"] < d["fx"] < d["tx"] or not d["cz"] < d["fz"] < d["tz"] < d["step"] < d["H"]:
        raise ShapeError("Уступы и фаски должны помещаться в сечении полок")
    r = d["d"] / 2
    if not d["tx"] + r < d["px"] < d["L"] - r or not d["tz"] + r < d["pz"] < d["H"] - r:
        raise ShapeError("Отверстие выходит за свободную часть полки")


def slot_volume(d, length):
    core = d["b"] * (d["tx"] * d["H"] + d["tz"] * (d["L"] - d["tx"]))
    side_span = d["B"] - d["b"]
    horizontal = (side_span * d["fz"] - d["cz"]**2) * d["L"]
    vertical = (side_span * d["fx"] - d["cx"]**2) * (d["H"] - d["step"])
    bores = math.pi * (d["d"] / 2)**2 * (d["tx"] + d["tz"])
    return core + horizontal + vertical - bores


def slot_build(part, d, length):
    with part.sketch("XOZ") as core:
        core.polyline([(x, -z) for x, z in slot_outline(d)])
    part.extrude(core, d["b"], direction="middle")
    with part.sketch("XOZ") as shoulder:
        shoulder.rect(0, -d["H"], d["fx"], d["H"] - d["step"])
    part.extrude(shoulder, d["B"], direction="middle")

    b, c = d["B"] / 2, d["cx"]
    with part.sketch("XOY") as trims:
        for side in (-1, 1):
            trims.polyline([(-1, side * (b-c-1)), (c+1, side * (b+1)), (-1, side * (b+1))])
    part.cut_extrude(trims, direction="both")

    c, f = d["cz"], d["fz"]
    with part.sketch("YOZ") as sole:
        profile = [(0, -b+c), (c, -b), (f, -b), (f, b), (c, b), (0, b-c)]
        sole.polyline([(-z, -y) for z, y in profile])
    part.extrude(sole, d["L"], direction="reverse")
    for plane, position in (("XOY", d["px"]), ("YOZ", -d["pz"])):
        with part.sketch(plane) as hole:
            hole.circle(position, 0, d["d"] / 2)
        part.cut_extrude(hole, direction="both")


def slot_draw(d, length=None):
    from .drawing import Circle, HIDDEN, Line, _finish, _poly, _rect, dim_h, dim_v, num
    L, H, B = (d[k] for k in ("L", "H", "B"))
    gap = max(L, H) / 8
    offset = L + 2 * gap
    prims = _poly(slot_outline(d))
    prims += [Line(d["tx"], d["fz"], L, d["fz"], HIDDEN),
              Line(d["fx"], d["step"], d["fx"], H, HIDDEN)]
    prims += _rect(offset, 0, offset+B, H)
    for x in ((B-d["b"])/2, (B+d["b"])/2):
        prims.append(Line(offset+x, d["fz"], offset+x, H))
    prims += [Line(offset, d["step"], offset+B, d["step"], HIDDEN),
              Circle(offset+B/2, d["pz"], d["d"]/2)]
    dim_h(prims, 0, L, 0, -gap, f"L {num(L)}", gap/3)
    dim_v(prims, 0, H, 0, -gap, f"H {num(H)}", gap/3)
    dim_v(prims, 0, d["step"], offset+B, offset+B+gap, f"Z {num(d['step'])}", gap/3)
    return _finish(prims, [(-2*gap,-2*gap,offset+B+3*gap,H+gap)])


def flat_outline(d):
    L, b, c = (d[k] for k in ("L", "b", "c"))
    return [(c, 0), (L-c, 0), (L, c), (L, b-c), (L-c, b), (b, b), (b, L-c),
            (b-c, L), (c, L), (0, L-c), (0, c)]


def flat_centers(d):
    for x in (d["p"], d["p"] + d["pitch"]):
        yield x, d["b"] / 2
        yield d["b"] / 2, x


def flat_check(d, length):
    _need(d, FLAT_KEYS, "уголок с отбортовками")
    _positive(d, FLAT_KEYS)
    if not d["d"] < d["boss"] < min(d["b"], d["pitch"]) or not d["t"] < d["height"]:
        raise ShapeError("Отбортовки должны помещаться на полке и не пересекаться")
    if not d["b"] < d["p"] or d["p"] + d["pitch"] + d["boss"]/2 + d["c"] >= d["L"]:
        raise ShapeError("Отбортовка выходит за свободную часть полки")
    if 2*d["c"] >= d["b"] or not d["inset"] < d["relief"]/math.sqrt(2) or d["relief"] >= d["b"]/2:
        raise ShapeError("Фаски и разгрузочная выемка выходят за пределы уголка")
    center = d["b"] - d["inset"]
    if math.hypot(d["p"]-center, d["b"]/2-center) <= d["boss"]/2 + d["relief"]:
        raise ShapeError("Разгрузочная выемка пересекает отбортовку")


def flat_volume(d, length):
    L, b, t = (d[k] for k in ("L", "b", "t"))
    r, a = d["relief"], d["inset"]
    # Часть круга, уже лежащая в свободном внутреннем углу x,z ≥ b.
    q = math.sqrt(r*r-a*a)
    outside = r*r * (math.pi/4 - math.asin(a/r)) - a * (q-a)
    area = b*(2*L-b) - 5*d["c"]**2/2 - (math.pi*r*r-outside)
    bosses = math.pi*d["boss"]**2 * (d["height"]-t)
    holes = math.pi*d["d"]**2 * d["height"]
    return area*t + bosses - holes


def flat_build(part, d, length):
    with part.sketch("XOZ") as plate:
        plate.polyline([(x, -z) for x, z in flat_outline(d)])
    part.extrude(plate, d["t"])
    with part.sketch("XOZ") as collars:
        for x, z in flat_centers(d):
            collars.circle(x, -z, d["boss"]/2)
    part.extrude(collars, d["height"])
    with part.sketch("XOZ") as cut:
        for x, z in flat_centers(d):
            cut.circle(x, -z, d["d"]/2)
        position = d["b"] - d["inset"]
        cut.circle(position, -position, d["relief"])
    part.cut_extrude(cut, direction="both")


def flat_draw(d, length=None):
    from .drawing import Circle, _finish, _poly, dim_h, dim_v, num
    L, b, gap = d["L"], d["b"], d["L"]/8
    prims = _poly(flat_outline(d))
    for x, z in flat_centers(d):
        prims.extend((Circle(x,z,d["boss"]/2), Circle(x,z,d["d"]/2)))
    position = b-d["inset"]
    prims.append(Circle(position,position,d["relief"]))
    dim_h(prims, 0, L, 0, -gap, f"L {num(L)}", gap/3)
    dim_v(prims, 0, b, L, L+gap, f"b {num(b)}", gap/3)
    return _finish(prims, [(-gap,-2*gap,L+3*gap,L+gap)])


SHAPES = {
    "angle_rsi_slot": Shape("angle_rsi_slot", "Уголок пазовый с уступом", SLOT_KEYS, False, "",
                            slot_check, slot_volume, slot_build),
    "angle_rsi_flat": Shape("angle_rsi_flat", "Уголок плоский с отбортовками", FLAT_KEYS, False, "",
                            flat_check, flat_volume, flat_build),
}
DRAWERS = {"angle_rsi_slot": slot_draw, "angle_rsi_flat": flat_draw}
LEGENDS = {
    "angle_rsi_slot": list(zip(SLOT_KEYS, ("нижняя полка", "высота", "ширина по буртикам",
        "ширина направляющей", "толщина вертикальной полки", "толщина нижней полки",
        "боковой буртик", "нижний буртик", "высота уступа", "фаска на пятке", "фаска снизу",
        "ось отверстия X", "ось отверстия Z", "диаметр под резьбу"), SLOT_KEYS)),
    "angle_rsi_flat": list(zip(FLAT_KEYS, ("длина полки", "ширина", "толщина полосы",
        "ближняя ось от угла", "шаг отверстий", "диаметр под резьбу", "диаметр отбортовки",
        "толщина с отбортовкой", "фаска углов", "радиус выемки", "смещение центра выемки"), FLAT_KEYS)),
}
