"""Штекер PISCO PP с посадочным стержнем, шейкой и головкой."""
from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile, revolved_volume

KEYS = ("D", "B", "E", "P1", "P2")


def profile(d):
    """Меридиональное сечение. Посадочный стержень заканчивается на расстоянии E от носика."""
    tube, total, stem, head, neck = (d[k] for k in KEYS)
    thickness = head/3
    return [(0,0), (head/2,0), (head/2,-thickness), (neck/2,-thickness),
            (neck/2,stem-total+(tube-neck)/2), (tube/2,stem-total),
            (tube/2,-total), (0,-total)]


def check(d, length):
    _need(d, KEYS, "штекер")
    _positive(d, KEYS)
    if not d["P2"] < d["D"] < d["P1"]:
        raise ShapeError("Шейка должна быть тоньше стержня, головка шире стержня")
    if d["B"]-d["E"] <= d["P1"]/3 + (d["D"]-d["P2"])/2:
        raise ShapeError("Между стержнем и головкой должно оставаться место для шейки")


def volume(d, length):
    return revolved_volume(profile(d))


def build(part, d, length):
    _revolve_profile(part, profile(d))


def draw(d, length=None):
    """Продольный вид со всеми пятью размерами таблицы производителя."""
    from .drawing import _poly, _center_v, _finish, dim_v, dim_h, num
    tube,total,stem,head,neck = (d[k] for k in KEYS)
    edge = profile(d)[1:-1]
    prims = _poly(edge + [(-x,y) for x,y in reversed(edge)])
    gap = total*0.1
    text = gap/3
    _center_v(prims,0,gap,-total-gap)
    dim_v(prims,-total,0,-head/2,-head/2-gap,f"B {num(total)}",text)
    dim_v(prims,-total,stem-total,tube/2,head/2+gap,f"E {num(stem)}",text)
    dim_h(prims,-tube/2,tube/2,-total,-total-gap,f"D {num(tube)}",text)
    dim_h(prims,-head/2,head/2,0,gap,f"P1 {num(head)}",text)
    y = (edge[2][1]+edge[3][1])/2
    dim_h(prims,-neck/2,neck/2,y,y,f"P2 {num(neck)}",text)
    return _finish(prims,[(-head/2-3*gap,-total-2*gap,head/2+3*gap,2*gap)])


SHAPES = {"pneumatic_plug": Shape("pneumatic_plug","Заглушка-штекер",KEYS,False,"",check,volume,build)}
DRAWERS = {"pneumatic_plug": draw}
LEGENDS = {"pneumatic_plug": list(zip(KEYS,("диаметр стержня","полная длина","длина стержня",
    "диаметр головки","диаметр шейки"),KEYS))}
