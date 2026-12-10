"""Рёбра детали без мыши: описание ребра и выбор рёбер по геометрии (для скруглений и фасок, задача A25).

Чистый Python, КОМПАС не нужен: `Part.edges()` (mkga.core.model3d) читает рёбра тела и отдаёт список `Edge`,
а `select_edges` выбирает нужные по простым признакам. Так рецепт и ИИ-агент называют рёбра словами
(«верхние круговые рёбра радиуса 10», «вертикальные рёбра»), а не щелчком.

Факты v25.0.5.0 (проба 10.12.2026): `IFeature7.ModelObjects(o3d_edge)` отдаёт кроме рёбер тела ещё рёбра эскизов
(`IsSketchEdge`) и контуры плоскостей по умолчанию (`Curve3DType` 9); их отбрасывает `Part.edges()`.
У полного круга начальная и конечная точки совпадают (`GetPoint(True)` = `GetPoint(False)`), радиус в
`MathCurve.Radius`, у отрезка радиус 0.

Объём после скругления и фаски (проверено на v25, совпадение до 1e-15):
- скругление радиуса r ребра длины L между перпендикулярными гранями снимает (1 - pi/4)·r²·L;
- фаска d×d снимает d²/2·L; у четырёх верхних рёбер коробки одной операцией дополнительно +4·d³/3 (углы
  считаются один раз): снято sum(d²/2·L) - 4·d³/3;
- скругление r наружной круговой кромки цилиндра радиуса R: 2·pi·(R - r + 2r/(3(4 - pi)))·(1 - pi/4)·r²;
- фаска d наружной круговой кромки: 2·pi·(R - d/3)·d²/2.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

AXIS_NAMES = ("x", "y", "z")
KINDS = ("line", "circle", "arc", "other")


class EdgeSelectError(ValueError):
    """Селектор рёбер задан неверно или не нашёл ни одного ребра."""


@dataclass(frozen=True)
class Edge:
    """Ребро тела: вид, концы (мм, система координат детали), длина и радиус (у отрезка 0)."""

    index: int
    kind: str
    start: tuple[float, float, float]
    end: tuple[float, float, float]
    length: float
    radius: float = 0.0
    raw: Any = field(default=None, compare=False, repr=False)

    def coords(self, axis: int) -> tuple[float, float]:
        return self.start[axis], self.end[axis]

    def direction(self) -> tuple[float, float, float] | None:
        """Единичное направление отрезка; None у кривых и вырожденных рёбер."""
        if self.kind != "line":
            return None
        d = [b - a for a, b in zip(self.start, self.end)]
        n = math.sqrt(sum(v * v for v in d))
        return None if n < 1e-12 else (d[0] / n, d[1] / n, d[2] / n)

    def describe(self) -> str:
        p = lambda t: "(" + ", ".join(f"{v:g}" for v in t) + ")"  # noqa: E731
        if self.kind == "circle":
            return f"#{self.index} окружность R{self.radius:g} через {p(self.start)}"
        if self.kind == "line":
            return f"#{self.index} отрезок {p(self.start)}-{p(self.end)} L{self.length:g}"
        name = {"arc": f"дуга R{self.radius:g}"}.get(self.kind, "кривая")
        return f"#{self.index} {name} {p(self.start)}-{p(self.end)} L{self.length:g}"


def _axis(name: Any, where: str) -> int:
    if not isinstance(name, str) or name.lower().lstrip("o") not in AXIS_NAMES:
        raise EdgeSelectError(f"{where}: ось {name!r}, допустимы x, y, z")
    return AXIS_NAMES.index(name.lower().lstrip("o"))


SELECTOR_KEYS = ("kind", "radius", "parallel", "at", "max", "min", "index")


def select_edges(edges: Sequence[Edge], selector: Mapping[str, Any], tol: float = 1e-4) -> list[Edge]:
    """Рёбра, подходящие под ВСЕ условия селектора (пустой селектор = все рёбра).

    kind: "line" | "circle" | "arc"; radius: радиус окружности или дуги; parallel: "x" | "y" | "z" (отрезки вдоль
    оси); at: {"z": 20} все известные точки ребра на этой координате; max / min: "x" | "y" | "z" рёбра, целиком
    лежащие на наибольшей (наименьшей) координате тела по этой оси (например "max": "z" это верхние рёбра);
    index: список номеров рёбер из `Part.edges()` (последнее средство, номера меняются при перестроении).
    Ничего не нашлось: EdgeSelectError со списком рёбер, чтобы было видно, что есть.
    """
    unknown = [k for k in selector if k not in SELECTOR_KEYS]
    if unknown:
        raise EdgeSelectError(f"неизвестные поля селектора рёбер: {', '.join(map(str, unknown))} "
                              f"(допустимы {', '.join(SELECTOR_KEYS)})")
    found = list(edges)
    if "index" in selector:
        wanted = selector["index"]
        if not isinstance(wanted, (list, tuple)) or not all(isinstance(i, int) for i in wanted):
            raise EdgeSelectError("index: нужен список номеров рёбер")
        found = [e for e in found if e.index in set(wanted)]
    if "kind" in selector:
        kind = selector["kind"]
        if kind not in KINDS[:3]:
            raise EdgeSelectError(f"kind {kind!r}, допустимы line, circle, arc")
        found = [e for e in found if e.kind == kind]
    if "radius" in selector:
        r = float(selector["radius"])
        found = [e for e in found if e.kind in ("circle", "arc") and abs(e.radius - r) <= tol]
    if "parallel" in selector:
        a = _axis(selector["parallel"], "parallel")
        found = [e for e in found if (d := e.direction()) is not None and abs(abs(d[a]) - 1.0) <= 1e-6]
    if "at" in selector:
        at = selector["at"]
        if not isinstance(at, Mapping) or not at:
            raise EdgeSelectError('at: нужен объект вида {"z": 20}')
        for name, value in at.items():
            a = _axis(name, "at")
            found = [e for e in found if all(abs(c - float(value)) <= tol for c in e.coords(a))]
    for key, pick in (("max", max), ("min", min)):
        if key in selector:
            a = _axis(selector[key], key)
            if edges:
                level = pick(c for e in edges for c in e.coords(a))
                found = [e for e in found if all(abs(c - level) <= tol for c in e.coords(a))]
    if not found:
        listing = "; ".join(e.describe() for e in list(edges)[:40]) or "у тела нет рёбер"
        raise EdgeSelectError(f"по селектору {dict(selector)} не найдено ни одного ребра. Рёбра тела: {listing}")
    return found


def box_edges(x1: float, y1: float, z1: float, x2: float, y2: float, z2: float) -> list[Edge]:
    """12 рёбер прямоугольного параллелепипеда (для фейка и тестов)."""
    xs, ys, zs = (x1, x2), (y1, y2), (z1, z2)
    out: list[Edge] = []
    for a in range(3):
        b, c = [i for i in range(3) if i != a]
        for vb in ((xs, ys, zs)[b]):
            for vc in ((xs, ys, zs)[c]):
                p, q = [0.0] * 3, [0.0] * 3
                p[a], q[a] = (xs, ys, zs)[a]
                p[b] = q[b] = vb
                p[c] = q[c] = vc
                out.append(Edge(len(out), "line", tuple(p), tuple(q), abs(q[a] - p[a])))
    return out


# --- объём, снятый скруглением и фаской (формулы проверены на v25, см. docstring модуля) -------------
def fillet_line_removed(r: float, length: float) -> float:
    return (1.0 - math.pi / 4.0) * r * r * length


def chamfer_line_removed(d: float, length: float, d2: float | None = None) -> float:
    return d * (d if d2 is None else d2) / 2.0 * length


def fillet_circle_removed(big_r: float, r: float) -> float:
    """Скругление наружной круговой кромки торца цилиндра радиуса big_r."""
    return 2.0 * math.pi * (big_r - r + 2.0 * r / (3.0 * (4.0 - math.pi))) * (1.0 - math.pi / 4.0) * r * r


def chamfer_circle_removed(big_r: float, d: float) -> float:
    """Фаска d×d наружной круговой кромки торца цилиндра радиуса big_r."""
    return 2.0 * math.pi * (big_r - d / 3.0) * d * d / 2.0


def total_length(edges: Iterable[Edge]) -> float:
    return sum(e.length for e in edges)
