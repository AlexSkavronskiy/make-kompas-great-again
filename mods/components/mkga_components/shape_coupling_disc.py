"""Дисковая муфта с двумя посадками и внутренней проточкой между ступицами."""
import math

from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile

KEYS = ("D", "L", "d1", "d2", "d3", "hub")


def check(dims, length):
    """Проверить стенки ступиц и проточки и расстояние между посадками."""
    _need(dims, KEYS, "дисковая муфта")
    _positive(dims, KEYS)
    if not dims["d1"] <= dims["d2"] < dims["d3"] < dims["D"]:
        raise ShapeError("Диаметры должны удовлетворять условию d1 ≤ d2 < d3 < D")
    if 2 * dims["hub"] >= dims["L"]:
        raise ShapeError("Между ступицами должно оставаться место для дисков")


def profile(dims):
    """Замкнутое осевое сечение стенки от верхней посадки до нижней."""
    D, L, d1, d2, d3, hub = (dims[k] for k in KEYS)
    return [(D/2, 0), (D/2, -L), (d2/2, -L), (d2/2, hub-L),
            (d3/2, hub-L), (d3/2, -hub), (d1/2, -hub), (d1/2, 0)]


def volume(dims, length):
    """Сложить объёмы двух ступиц и среднего кольцевого участка."""
    D, L, d1, d2, d3, hub = (dims[k] for k in KEYS)
    return math.pi/4 * ((2*D**2-d1**2-d2**2)*hub + (D**2-d3**2)*(L-2*hub))


def build(part, dims, length):
    """Построить стенку и обе посадки одним вращением."""
    _revolve_profile(part, profile(dims))


def draw(dims, length=None):
    """Осевой разрез с видимой проточкой и размерами посадок."""
    from .drawing import _poly, _center_v, _finish, dim_h, dim_v, num
    D, L, d1, d2, d3, hub = (dims[k] for k in KEYS)
    gap = max(D, L)*0.12
    size = gap/3
    prims = []
    for sign in (-1, 1):
        prims += _poly([(sign*x, y) for x, y in profile(dims)])
    _center_v(prims, 0, gap, -L-gap)
    dim_h(prims, -D/2, D/2, 0, gap*2, f"D {num(D)}", size)
    dim_h(prims, -d1/2, d1/2, 0, gap, f"d1 {num(d1)}", size)
    dim_h(prims, -d2/2, d2/2, -L, -L-gap, f"d2 {num(d2)}", size)
    dim_h(prims, -d3/2, d3/2, -hub, -L/2, f"d3 {num(d3)}", size)
    dim_v(prims, -L, 0, -D/2, -D/2-gap, f"L {num(L)}", size)
    dim_v(prims, -hub, 0, D/2, D/2+gap, f"ℓ {num(hub)}", size)
    return _finish(prims, [(-D/2-3*gap, -L-2*gap, D/2+3*gap, 3*gap)])


SHAPES = {"coupling_disc": Shape("coupling_disc", "Муфта дисковая", KEYS, False, "", check, volume, build)}
DRAWERS = {"coupling_disc": draw}
LEGENDS = {"coupling_disc": [("D", "диаметр корпуса", "D"), ("L", "общая длина", "L"),
                            ("d1", "первая посадка", "d1"), ("d2", "вторая посадка", "d2"),
                            ("d3", "диаметр проточки", "d3"), ("ℓ", "длина ступицы", "hub")]}
