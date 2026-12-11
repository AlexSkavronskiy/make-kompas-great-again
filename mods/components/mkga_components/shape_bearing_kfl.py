"""Фланцевый корпусной подшипник KFL, ось вала OY."""
import math

from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile

KEYS = ("d", "a", "b", "e", "g", "l", "s", "Lk", "nk")


def check(d, length):
    _need(d, KEYS, "фланцевый подшипник")
    _positive(d, KEYS)
    if not d["d"] < d["b"] < d["e"]-d["s"] or d["s"] >= d["a"]-d["e"]:
        raise ShapeError("Крепёжные отверстия должны помещаться в ушах за пределами корпуса")
    if not d["nk"] < d["g"] < d["l"] < d["Lk"]-d["nk"]+d["g"]:
        raise ShapeError("Кольцо должно выступать перед корпусом, а корпус перед фланцем")
    if d["a"]-d["e"] > d["b"]:
        raise ShapeError("Ширина ушей превышает диаметр корпуса")


def outline(d):
    """Дуги корпуса и круглых ушей. Прямые между ними проведены по касательным."""
    body = d["b"] / 2
    center = d["e"] / 2
    ear = (d["a"] - d["e"]) / 2
    angle = math.acos((body - ear) / center)
    if ear == body:
        # При равных радиусах между ушами остаются две прямые.
        return ((center, ear, -angle, angle), (-center, ear, math.pi - angle, math.pi + angle))
    return (
        (center, ear, -angle, angle),
        (0, body, angle, math.pi - angle),
        (-center, ear, math.pi - angle, math.pi + angle),
        (0, body, math.pi + angle, math.tau - angle),
    )


def point(center, radius, angle):
    return center + radius * math.cos(angle), radius * math.sin(angle)


def collar_radius(d):
    return (d["d"] + d["b"])/4


def volume(d, length):
    b, g, l, s = (d[k] for k in ("b", "g", "l", "s"))
    arcs = outline(d)
    double_area = 0.0
    for (center, radius, start, end), (next_center, next_radius, next_start, _) in zip(arcs, arcs[1:] + arcs[:1]):
        x, y = point(center, radius, end)
        next_x, next_y = point(next_center, next_radius, next_start)
        double_area += radius**2 * (end - start) + center * radius * (math.sin(end) - math.sin(start))
        double_area += x * next_y - y * next_x
    area = double_area / 2
    back = d["Lk"]-d["nk"]+g
    return ((area-2*math.pi*(s/2)**2)*g + math.pi*(b/2)**2*(l-g)
            + math.pi*collar_radius(d)**2*(back-l) - math.pi*(d["d"]/2)**2*back)


def build(part, d, length):
    """Построить фланец, выступ корпуса и внутреннее кольцо по осевым размерам."""
    back = d["Lk"]-d["nk"]+d["g"]
    with part.sketch("XOZ") as flange:
        arcs = outline(d)
        for (center, radius, start, end), (next_center, next_radius, next_start, _) in zip(arcs, arcs[1:] + arcs[:1]):
            flange.arc(center, 0, radius, math.degrees(start) % 360, math.degrees(end) % 360)
            flange.line(*point(center, radius, end), *point(next_center, next_radius, next_start))
    part.extrude(flange, back, direction="reverse")
    with part.sketch("XOY") as trim:
        trim.rect(-d["a"], d["g"]-back, 2*d["a"], back+1)
    part.cut_extrude(trim, direction="both")
    radius = d["b"]/2
    _revolve_profile(part, [(0,-back),(radius,-back),(radius,d["l"]-back),(0,d["l"]-back)])
    with part.sketch("XOZ") as ring:
        ring.circle(0,0,collar_radius(d))
    part.extrude(ring,d["Lk"],direction="reverse")
    with part.sketch("XOZ") as holes:
        holes.circle(0,0,d["d"]/2)
        for x in (-d["e"]/2,d["e"]/2):
            holes.circle(x,0,d["s"]/2)
    part.cut_extrude(holes,direction="both")


def draw(d, length=None):
    """Вид вдоль оси вала с отверстиями фланца и внутренним кольцом."""
    from .drawing import Circle, _arc_points, _poly, _finish, dim_h, dim_v, num
    a,b,e = (d[k]/2 for k in ("a","b","e"))
    gap = a*0.15
    prims = _poly([p for center, radius, start, end in outline(d)
                   for p in _arc_points(center, 0, radius, start, end, steps=24)])
    prims.extend(Circle(0,0,r) for r in (b,collar_radius(d),d["d"]/2))
    prims.extend(Circle(x,0,d["s"]/2) for x in (-e,e))
    dim_h(prims,-a,a,0,-b-2*gap,f"a {num(2*a)}",gap/3)
    dim_h(prims,-e,e,0,-b-gap,f"e {num(2*e)}",gap/3)
    dim_v(prims,-b,b,0,a+gap,f"b {num(2*b)}",gap/3)
    return _finish(prims,[(-a-gap,-b-3*gap,a+3*gap,b+gap)])


SHAPES = {"bearing_kfl": Shape("bearing_kfl","Подшипник фланцевый KFL",KEYS,False,"",check,volume,build)}
DRAWERS = {"bearing_kfl": draw}
LEGENDS = {"bearing_kfl": list(zip(KEYS, ("диаметр вала","длина фланца","диаметр корпуса","шаг отверстий",
    "толщина фланца","толщина корпуса","крепёжное отверстие","ширина кольца","до заднего торца кольца"), KEYS))}
