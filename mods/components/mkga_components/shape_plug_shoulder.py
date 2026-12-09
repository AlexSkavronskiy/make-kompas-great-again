"""Штекер SMC с цилиндрическим стержнем и утолщённой головкой."""
from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile, revolved_volume

KEYS = ("d", "D", "L", "A")


def check(dims, length):
    _need(dims, KEYS, "штекер SMC")
    _positive(dims, KEYS)
    if dims["d"] >= dims["D"]:
        raise ShapeError("Головка должна быть шире посадочного стержня")
    if not dims["D"] / 2 < dims["A"] < dims["L"]:
        raise ShapeError("Головка должна помещаться между торцом штекера и плоскостью фитинга")


def profile(dims):
    stem, head, total, _ = (dims[key] for key in KEYS)
    shoulder = -head / 2
    taper_end = shoulder - (head - stem) / 2
    return [(0, 0), (head / 2, 0), (head / 2, shoulder), (stem / 2, taper_end),
            (stem / 2, -total), (0, -total)]


def volume(dims, length):
    return revolved_volume(profile(dims))


def build(part, dims, length):
    _revolve_profile(part, profile(dims))


def draw(dims, length=None):
    """Продольный вид с плоскостью установленного фитинга."""
    from .drawing import HIDDEN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    stem, head, total, exposed = (dims[key] for key in KEYS)
    edge = profile(dims)[1:-1]
    prims = _poly(edge + [(-x, y) for x, y in reversed(edge)])
    gap = total / 8
    size = gap / 3
    _center_v(prims, 0, gap, -total - gap)
    prims.append(Line(-head / 2, -exposed, head / 2, -exposed, HIDDEN))
    dim_h(prims, -head / 2, head / 2, 0, gap, f"D {num(head)}", size)
    dim_h(prims, -stem / 2, stem / 2, -total, -total - gap, f"d {num(stem)}", size)
    dim_v(prims, -total, 0, -head / 2, -head / 2 - gap, f"L {num(total)}", size)
    dim_v(prims, -exposed, 0, head / 2, head / 2 + gap, f"A {num(exposed)}", size)
    return _finish(prims, [(-head / 2 - 3 * gap, -total - 2 * gap, head / 2 + 3 * gap, 2 * gap)])


SHAPES = {"plug_shoulder": Shape("plug_shoulder", "Штекер с утолщённой головкой", KEYS, False, "", check, volume, build)}
DRAWERS = {"plug_shoulder": draw}
LEGENDS = {"plug_shoulder": list(zip(KEYS, ("диаметр стержня", "диаметр головки", "полная длина",
                                          "длина вне фитинга"), KEYS))}
