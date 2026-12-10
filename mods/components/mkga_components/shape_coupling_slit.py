"""Длинная зажимная муфта с условными поперечными прорезями."""
import math

from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile

KEYS = ("D", "L", "d1", "d2", "hub")


def center_bore(d):
    """Диаметр канала между посадками по примечанию *1 на чертеже MISUMI."""
    return d["d1"] + 0.5 if d["d1"] == d["d2"] else d["d2"]


def check(d, length):
    _need(d, KEYS, "щелевая муфта")
    _positive(d, KEYS)
    if not d["d1"] <= d["d2"] < d["D"]:
        raise ShapeError("Посадочные диаметры должны удовлетворять d1 ≤ d2 < D")
    if center_bore(d) >= d["D"]:
        raise ShapeError("Средний канал должен помещаться внутри корпуса")
    if 2*d["hub"] >= d["L"]:
        raise ShapeError("Между ступицами требуется место для прорезей")


def slots(d):
    """Три чередующиеся полупрорези на свободной длине между посадками."""
    step = (d["L"]-2*d["hub"])/7
    for i, sign in ((1,1),(3,-1),(5,1)):
        yield -d["hub"]-(i+1)*step, step, sign


def volume(d, length):
    D,L,a,b,h = (d[k] for k in KEYS)
    middle = math.pi * (D**2 - center_bore(d)**2) / 4
    hubs = math.pi * (2 * D**2 - a**2 - b**2) / 4 * h
    removed = sum(width * middle / 2 for _, width, _ in slots(d))
    return hubs + middle * (L - 2 * h) - removed


def build(part, d, length):
    D,L,a,b,h = (d[k] for k in KEYS)
    c = center_bore(d)
    points = [(a/2,0),(D/2,0),(D/2,-L),(b/2,-L)]
    if b != c:
        points.extend([(b/2,h-L),(c/2,h-L)])
    points.extend([(c/2,-h),(a/2,-h)])
    _revolve_profile(part, points)
    with part.sketch("XOY") as cuts:
        for y,width,sign in slots(d):
            cuts.rect(0 if sign>0 else -D,y,D,width)
    part.cut_extrude(cuts,direction="both")


def draw(d, length=None):
    """Осевой разрез со ступенчатой посадкой и тремя прорезями."""
    from .drawing import _poly, _finish, _center_v, dim_h, dim_v, num
    D,L,a,b,h = (d[k] for k in KEYS)
    c = center_bore(d)
    gap = max(D,L)*0.12
    prims = []
    for side in (-1,1):
        outer, start, end, middle = (side * diameter / 2 for diameter in (D, a, b, c))
        outline = [(start, 0), (outer, 0)]
        inner_step = [(middle, -h), (start, -h)]
        for y,width,sign in slots(d):
            if side == sign:
                prims += _poly(outline + [(outer, y+width), (middle, y+width)] + inner_step)
                inner_step = []
                outline = [(middle, y), (outer, y)]
        outline.extend([(outer, -L), (end, -L)])
        if end != middle:
            outline.extend([(end, h-L), (middle, h-L)])
        prims += _poly(outline)
    _center_v(prims,0,gap,-L-gap)
    dim_h(prims,-D/2,D/2,0,gap,f"D {num(D)}",gap/3)
    dim_v(prims,-L,0,-D/2,-D/2-gap,f"L {num(L)}",gap/3)
    dim_v(prims,-L,h-L,D/2,D/2+gap,f"ℓ {num(h)}",gap/3)
    return _finish(prims,[(-D/2-3*gap,-L-gap,D/2+3*gap,2*gap)])


SHAPES = {"coupling_slit": Shape("coupling_slit","Муфта щелевая",KEYS,False,"",check,volume,build)}
DRAWERS = {"coupling_slit": draw}
LEGENDS = {"coupling_slit": list(zip(("D","L","d1","d2","ℓ"),("диаметр корпуса","длина","первая посадка",
    "вторая посадка","длина посадки"),KEYS))}
