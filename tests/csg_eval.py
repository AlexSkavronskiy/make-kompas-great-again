"""Независимая проверка форм без КОМПАС: запись операций построения и их вычисление как CSG.

`RecPart` повторяет нужную формам часть `mkga.core.model3d.Part` (эскизы на плоскостях по умолчанию, выдавливание,
вырез, вращение, условная резьба) и только записывает операции. `Body` по записи отвечает, лежит ли точка внутри
детали, и считает объём методом Монте-Карло. Так сверяется формула объёма формы с тем, что форма на самом деле
строит, без повторения формулы в тесте. Оси эскиза на плоскостях как у живого КОМПАС v25 (docs/MODEL3D.md):
XOY x→+X, y→+Y, нормаль +Z; XOZ x→+X, y→−Z, нормаль +Y; YOZ x→−Z, y→−Y, нормаль −X.

Работает на чистом Python; если установлен numpy, `Body.volume_np` и `Body.inside_np` считают быстрее (для
инструмента `tools/csg_preview.py`, тесты numpy не требуют).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

# Плоскость: (eu, ev, n) в координатах детали.
PLANES = {
    "XOY": ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    "XOZ": ((1.0, 0.0, 0.0), (0.0, 0.0, -1.0), (0.0, 1.0, 0.0)),
    "YOZ": ((0.0, 0.0, -1.0), (0.0, -1.0, 0.0), (-1.0, 0.0, 0.0)),
}
AXES = {"OX": (1.0, 0.0, 0.0), "OY": (0.0, 1.0, 0.0), "OZ": (0.0, 0.0, 1.0)}
ARC_STEPS = 256          # дуга в эскизе заменяется ломаной из стольких отрезков на полный круг


def _dot(a, b) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


class RecSketch:
    def __init__(self, plane: str):
        if plane not in PLANES:
            raise ValueError(f"плоскость {plane!r}")
        self.plane = plane
        self.circles: list[tuple[float, float, float]] = []
        self.segments: list[tuple[float, float, float, float]] = []
        self.loops: list[list[tuple[float, float]]] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.loops = _chain(self.segments)
            if not self.circles and not self.loops:
                raise ValueError("эскиз пуст")
        return False

    def circle(self, x, y, radius):
        if radius <= 0:
            raise ValueError("радиус окружности должен быть больше нуля")
        self.circles.append((float(x), float(y), float(radius)))

    def line(self, x1, y1, x2, y2, style=1):
        if (x1, y1) == (x2, y2):
            raise ValueError("отрезок нулевой длины")
        self.segments.append((float(x1), float(y1), float(x2), float(y2)))

    def arc(self, cx, cy, radius, start_deg, end_deg):
        sweep = (end_deg - start_deg) % 360.0 or 360.0          # против часовой от start к end
        steps = max(4, int(math.ceil(ARC_STEPS * sweep / 360.0)))
        pts = [(cx + radius * math.cos(math.radians(start_deg + sweep * i / steps)),
                cy + radius * math.sin(math.radians(start_deg + sweep * i / steps))) for i in range(steps + 1)]
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            self.segments.append((x1, y1, x2, y2))

    def polyline(self, points, closed=True):
        pairs = list(zip(points, points[1:])) + ([(points[-1], points[0])] if closed else [])
        for (x1, y1), (x2, y2) in pairs:
            self.line(x1, y1, x2, y2)

    def rect(self, x, y, width, height):
        self.polyline([(x, y), (x + width, y), (x + width, y + height), (x, y + height)])

    def regular_polygon(self, sides, *, cx=0.0, cy=0.0, circumradius=None, across_flats=None, rotation=0.0):
        r = circumradius if circumradius is not None else across_flats / (2 * math.cos(math.pi / sides))
        self.polyline([(cx + r * math.cos(math.radians(rotation + 360.0 * i / sides)),
                        cy + r * math.sin(math.radians(rotation + 360.0 * i / sides))) for i in range(sides)])

    # --- область эскиза (чёт-нечет по всем контурам, как у КОМПАС для вложенных контуров) -------------
    def contains(self, u: float, v: float) -> bool:
        inside = False
        for cx, cy, r in self.circles:
            if (u - cx) ** 2 + (v - cy) ** 2 <= r * r:
                inside = not inside
        for loop in self.loops:
            if _in_polygon(loop, u, v):
                inside = not inside
        return inside

    def bbox(self) -> tuple[float, float, float, float]:
        us, vs = [], []
        for cx, cy, r in self.circles:
            us += [cx - r, cx + r]
            vs += [cy - r, cy + r]
        for loop in self.loops:
            us += [p[0] for p in loop]
            vs += [p[1] for p in loop]
        return min(us), min(vs), max(us), max(vs)


def _chain(segments, tol: float = 1e-7) -> list[list[tuple[float, float]]]:
    """Собрать отрезки в замкнутые контуры (концы совпадают с точностью tol)."""
    left = list(segments)
    loops = []
    while left:
        x1, y1, x2, y2 = left.pop(0)
        loop = [(x1, y1), (x2, y2)]
        while True:
            end = loop[-1]
            if abs(end[0] - loop[0][0]) <= tol and abs(end[1] - loop[0][1]) <= tol:
                loop.pop()
                break
            for i, (a1, b1, a2, b2) in enumerate(left):
                if abs(a1 - end[0]) <= tol and abs(b1 - end[1]) <= tol:
                    loop.append((a2, b2))
                    break
                if abs(a2 - end[0]) <= tol and abs(b2 - end[1]) <= tol:
                    loop.append((a1, b1))
                    break
            else:
                raise ValueError(f"контур эскиза не замкнут у точки {end}")
            left.pop(i)
        loops.append(loop)
    return loops


def _in_polygon(loop, u: float, v: float) -> bool:
    inside = False
    n = len(loop)
    for i in range(n):
        x1, y1 = loop[i]
        x2, y2 = loop[(i + 1) % n]
        if (y1 > v) != (y2 > v):
            if u < x1 + (v - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


@dataclass
class Op:
    kind: str                     # "extrude" | "revolve"
    sketch: RecSketch
    cut: bool
    lo: float = 0.0               # выдавливание: диапазон по нормали плоскости
    hi: float = 0.0
    axis: str = ""
    tag: str = ""

    def contains(self, x: float, y: float, z: float) -> bool:
        eu, ev, n = PLANES[self.sketch.plane]
        p = (x, y, z)
        if self.kind == "extrude":
            w = _dot(p, n)
            if not self.lo <= w <= self.hi:
                return False
            return self.sketch.contains(_dot(p, eu), _dot(p, ev))
        a = AXES[self.axis]
        axial = _dot(p, a)
        rx, ry, rz = x - axial * a[0], y - axial * a[1], z - axial * a[2]
        rho = math.sqrt(rx * rx + ry * ry + rz * rz)
        al, be = _dot(a, eu), _dot(a, ev)                 # ось в координатах эскиза
        for sign in (1.0, -1.0):
            u = axial * al - sign * rho * be
            v = axial * be + sign * rho * al
            if self.sketch.contains(u, v):
                return True
        return False

    def bbox(self) -> tuple[list[float], list[float]]:
        eu, ev, n = PLANES[self.sketch.plane]
        u0, v0, u1, v1 = self.sketch.bbox()
        if self.kind == "extrude":
            lo3, hi3 = [math.inf] * 3, [-math.inf] * 3
            for u in (u0, u1):
                for v in (v0, v1):
                    for w in (self.lo, self.hi):
                        for k in range(3):
                            c = u * eu[k] + v * ev[k] + w * n[k]
                            lo3[k], hi3[k] = min(lo3[k], c), max(hi3[k], c)
            return lo3, hi3
        a = AXES[self.axis]
        al, be = _dot(a, eu), _dot(a, ev)
        corners = [(u, v) for u in (u0, u1) for v in (v0, v1)]
        axial = [u * al + v * be for u, v in corners]
        rho = max(abs(-u * be + v * al) for u, v in corners)
        lo3, hi3 = [-rho] * 3, [rho] * 3
        k = a.index(1.0)
        lo3[k], hi3[k] = min(axial), max(axial)
        return lo3, hi3


@dataclass
class Body:
    ops: list[Op] = field(default_factory=list)
    threads: list[tuple] = field(default_factory=list)

    def inside(self, x: float, y: float, z: float) -> bool:
        state = False
        for op in self.ops:
            if op.cut:
                if state and op.contains(x, y, z):
                    state = False
            elif not state and op.contains(x, y, z):
                state = True
        return state

    def tag_at(self, x: float, y: float, z: float) -> str:
        """Метка последней добавляющей операции, которой принадлежит точка (для раскраски предпросмотра)."""
        tag = ""
        for op in self.ops:
            if not op.cut and op.contains(x, y, z):
                tag = op.tag
        return tag

    def bbox(self) -> tuple[list[float], list[float]]:
        lo, hi = [math.inf] * 3, [-math.inf] * 3
        for op in self.ops:
            if op.cut:
                continue
            a, b = op.bbox()
            lo = [min(p, q) for p, q in zip(lo, a)]
            hi = [max(p, q) for p, q in zip(hi, b)]
        return lo, hi

    def volume(self, n: int = 200_000, seed: int = 1) -> float:
        """Объём методом Монте-Карло в габаритном параллелепипеде (чистый Python)."""
        lo, hi = self.bbox()
        rng = random.Random(seed)
        box = (hi[0] - lo[0]) * (hi[1] - lo[1]) * (hi[2] - lo[2])
        hits = 0
        for _ in range(n):
            if self.inside(rng.uniform(lo[0], hi[0]), rng.uniform(lo[1], hi[1]), rng.uniform(lo[2], hi[2])):
                hits += 1
        return box * hits / n


class RecPart:
    """Запись построения: те же методы, что у model3d.Part, которые вызывают формы."""

    def __init__(self):
        self.body = Body()
        self._tag = ""
        self._additive = 0

    def paint(self, tag: str) -> None:
        self._tag = tag

    def sketch(self, plane: str = "XOY") -> RecSketch:
        return RecSketch(plane)

    def _range(self, depth, direction, depth2):
        if direction == "normal":
            return 0.0, (math.inf if depth is None else depth)
        if direction == "reverse":
            return (-math.inf if depth is None else -depth), 0.0
        if direction == "both":
            d2 = depth if depth2 is None else depth2
            if depth is None:
                return -math.inf, math.inf
            return -d2, depth
        if direction == "middle":
            return -depth / 2.0, depth / 2.0
        raise ValueError(direction)

    def extrude(self, sketch, depth, *, direction="normal", depth2=None):
        if depth is None or depth <= 0:
            raise ValueError("глубина выдавливания должна быть больше нуля")
        lo, hi = self._range(depth, direction, depth2)
        self.body.ops.append(Op("extrude", sketch, False, lo, hi, tag=self._tag))
        self._additive += 1

    def cut_extrude(self, sketch, depth=None, *, direction="normal", depth2=None):
        if depth is not None and depth <= 0:
            raise ValueError("глубина выреза должна быть больше нуля")
        if not self._additive:
            raise ValueError("вырезать пока не из чего")
        lo, hi = self._range(depth, direction, depth2)
        self.body.ops.append(Op("extrude", sketch, True, lo, hi))

    def revolve(self, sketch, *, axis="OY", angle=360.0, cut=False):
        if angle != 360.0:
            raise ValueError("запись поддерживает только полный оборот")
        if sketch.plane != "XOY" or axis not in ("OX", "OY"):
            raise ValueError("запись поддерживает вращение эскиза XOY вокруг OX и OY")
        _check_one_side(sketch, axis)
        if cut and not self._additive:
            raise ValueError("вырезать пока не из чего")
        self.body.ops.append(Op("revolve", sketch, cut, axis=axis, tag="" if cut else self._tag))
        if not cut:
            self._additive += 1

    def thread(self, radius, length=None, *, start_near=None, **kwargs):
        self.body.threads.append((radius, length, start_near))

    def set_spec_section(self, *args, **kwargs):
        pass

    def __getattr__(self, name):          # свойства, цвет и прочее, что на геометрию не влияет
        if name.startswith("set_"):
            return lambda *a, **k: None
        raise AttributeError(name)


def _check_one_side(sketch: RecSketch, axis: str) -> None:
    """Профиль вращения должен лежать по одну сторону от оси (как требует КОМПАС)."""
    k = 1 if axis == "OX" else 0           # на XOY: ось OX это v = 0, ось OY это u = 0
    vals = [p[k] for loop in sketch.loops for p in loop]
    for cx, cy, r in sketch.circles:
        c = (cx, cy)[k]
        vals += [c - r, c + r]
    if min(vals) < -1e-9 and max(vals) > 1e-9:
        raise ValueError(f"профиль вращения вокруг {axis} лежит по обе стороны от оси")


def record(shape, dims, length=None) -> Body:
    """Построить форму на записи и вернуть тело."""
    part = RecPart()
    shape.build(part, dims, length)
    return part.body
