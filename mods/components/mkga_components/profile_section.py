"""Сечение алюминиевого конструкционного профиля с T-пазами: рамка минус пазы минус внутренние полости.

Всё считается чистой математикой, КОМПАС не нужен: контур состоит из отрезков и дуг (`Seg`), площадь точная (формула
Грина), поэтому объём профиля = площадь * длина совпадает с построением в КОМПАС до 1e-6. Моменты инерции считаются
численно (для сверки с данными каталога производителя).

Сечение задаётся ТАБЛИЦЕЙ размеров (одна строка = один профиль), см. `docs/ADDING_PARTS.md`, форма `tslot_profile`:

    p, nx, ny          шаг пазов (серия профиля, мм) и число ячеек по X и по Y: размер профиля nx*p на ny*p
    rc / cc            скругление наружных углов (радиус) или фаска (катет); можно одно из двух, обе 0 = острые углы
    sm, cut_kind, cut_c  стороны с пазами (маска: 1 нижняя, 2 правая, 4 верхняя, 8 левая; по умолчанию 15 = все) и срез угла
                       между двумя сторонами БЕЗ пазов: cut_kind = 1 фаска (катет cut_c), 2 дуга радиусом, равным стороне,
                       с центром в противоположном углу (сектор четверти круга, профили «R»). Нужны ровно две соседние стороны
                       с пазами, сечение 1х1; тогда все полости задаются явно (v1_...).
    слот (на каждой стороне по одному на ячейку):
      ow, od           ширина входа у поверхности и глубина этой ступеньки (ow = sw или od = 0: ступеньки нет)
      vs               1: вход косой (V-паз): вместо ступеньки скос от ширины ow у поверхности до sw на глубине od
      sw, lip          ширина горловины и толщина «губы» (расстояние от поверхности до нижней стороны губы)
      cw, d1           ширина полости и глубина, до которой стенки полости прямые
      bw, D            ширина дна и полная глубина паза (от дна полости до поверхности); от d1 до D стенка идёт под углом
      r1, r2           скругления: стенка/скос и скос/дно
      rt               скругление верхних углов полости (если нет канавок)
      nt_u0, nt_u1, nt_d, nt_in   V-канавки на наружной грани рядом с пазом (у серии 15): от u0 до u1 от оси паза, глубина nt_d,
                       боковые стороны наклонены на nt_in
      gw, gh           канавки в верхних углах полости: ширина (от стенки внутрь) и высота (выше нижней стороны губы)
    полости (необязательные):
      core_d, lobe_r, lobe_d     центральный канал в каждой ячейке: круг диаметром core_d и 4 лепестка радиусом lobe_r
                                 на расстоянии lobe_d от центра по диагоналям (лепестков нет, если lobe_r = 0)
      core_w, core_h, core_r     центральная полость скруглённым прямоугольником (вместо круга)
      ch_off, ch_w, ch_h, ch_r   угловые каналы (4 в углах всего профиля): центр на ch_off от обеих наружных сторон,
                                 скруглённый прямоугольник ch_w x ch_h с радиусом ch_r (круг, если ch_r*2 = ch_w = ch_h)
      web_w, web_t, web_r        облегчающая полость в перемычке между соседними ячейками: web_t поперёк перемычки,
                                 web_w вдоль неё, радиус web_r
      v1_x, v1_y, v1_w, v1_h, v1_r, v1_k, v2_x, ...   любые другие полости (нумерация подряд): центр, размеры и радиус
                                 скругления; v_k = 0 скруглённый прямоугольник (круг, если v_r*2 = v_w = v_h), v_k = 1 ромб
                                 с диагоналями v_w (по X) и v_h (по Y)
      v1_np, v1_p1x, v1_p1y, v1_p2x, ...   полость-многоугольник: число вершин и их координаты (упрощённый контур полости)

Что упрощено относительно настоящего профиля: мелкие «крючки» под губой (R0,25), радиусы около 0,25 мм и форма
внутренних каналов (они заменены кругом с лепестками или скруглённым прямоугольником с той же площадью).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping, Sequence

Point = tuple[float, float]
EPS = 1e-9


class SectionError(ValueError):
    """Недопустимые размеры сечения (текст понятен пользователю)."""


@dataclass(frozen=True)
class Seg:
    """Элемент контура: отрезок "L" или дуга "A". Контур обходится p0 -> p1; у дуги ccw = против часовой стрелки."""

    kind: str
    p0: Point
    p1: Point
    c: Point | None = None
    r: float = 0.0
    ccw: bool = True

    def sketch_angles(self) -> tuple[float, float]:
        """Углы (в градусах) для дуги эскиза КОМПАС: дуга всегда идёт против часовой от start к end."""
        a0 = math.degrees(math.atan2(self.p0[1] - self.c[1], self.p0[0] - self.c[0]))
        a1 = math.degrees(math.atan2(self.p1[1] - self.c[1], self.p1[0] - self.c[0]))
        return (a0, a1) if self.ccw else (a1, a0)

    def sweep(self) -> float:
        """Угол дуги со знаком (радианы): + против часовой."""
        a0 = math.atan2(self.p0[1] - self.c[1], self.p0[0] - self.c[0])
        a1 = math.atan2(self.p1[1] - self.c[1], self.p1[0] - self.c[0])
        d = (a1 - a0) % (2 * math.pi) if self.ccw else -((a0 - a1) % (2 * math.pi))
        return d


@dataclass(frozen=True)
class Circle:
    cx: float
    cy: float
    r: float


Path = list  # список Seg (замкнутый контур)


# --- примитивы ---------------------------------------------------------------------------------------------
def _sub(a: Point, b: Point) -> Point:
    return (a[0] - b[0], a[1] - b[1])


def _norm(a: Point) -> float:
    return math.hypot(a[0], a[1])


def _unit(a: Point) -> Point:
    n = _norm(a)
    return (a[0] / n, a[1] / n)


def round_polygon(points: Sequence[Point], radii: Sequence[float]) -> Path:
    """Замкнутый контур по вершинам с скруглением (радиус 0 = острая вершина). Точки в порядке обхода."""
    n = len(points)
    if len(radii) != n:
        raise SectionError("радиусов должно быть столько же, сколько вершин")
    cuts: list[tuple[Point, Point, Seg | None]] = []   # (вход, выход, дуга) для каждой вершины
    tangents = [0.0] * n
    for i in range(n):
        p, a, b = points[i], points[i - 1], points[(i + 1) % n]
        r = radii[i]
        if r <= EPS:
            cuts.append((p, p, None))
            continue
        u, v = _unit(_sub(a, p)), _unit(_sub(b, p))
        cos_t = max(-1.0, min(1.0, u[0] * v[0] + u[1] * v[1]))
        half = math.acos(cos_t) / 2.0
        if half < 1e-6 or abs(half - math.pi / 2) < 1e-9:
            cuts.append((p, p, None))            # вершина на прямой: скруглять нечего
            continue
        t = r / math.tan(half)
        tangents[i] = t
        t1, t2 = (p[0] + u[0] * t, p[1] + u[1] * t), (p[0] + v[0] * t, p[1] + v[1] * t)
        bis = _unit((u[0] + v[0], u[1] + v[1]))
        dist = r / math.sin(half)
        c = (p[0] + bis[0] * dist, p[1] + bis[1] * dist)
        d1, d2 = (-u[0], -u[1]), v                # направление входа в вершину и выхода из неё
        left_turn = d1[0] * d2[1] - d1[1] * d2[0] > 0
        cuts.append((t1, t2, Seg("A", t1, t2, c, r, left_turn)))
    for i in range(n):                           # скругления соседних вершин не должны налезать друг на друга
        j = (i + 1) % n
        seg_len = _norm(_sub(points[j], points[i]))
        if tangents[i] + tangents[j] > seg_len + 1e-7:
            raise SectionError("скругления слишком велики для длины стороны контура")
    path: Path = []
    for i in range(n):
        t1, t2, arc = cuts[i]
        nxt_in = cuts[(i + 1) % n][0]
        if arc is not None:
            path.append(arc)
        if _norm(_sub(nxt_in, t2)) > 1e-9:
            path.append(Seg("L", t2, nxt_in))
    return path


def rounded_rect(cx: float, cy: float, w: float, h: float, r: float) -> Path | Circle:
    """Скруглённый прямоугольник (против часовой). Если он является кругом, возвращается Circle."""
    r = min(r, w / 2, h / 2)
    if r > 0 and abs(w - h) < 1e-9 and abs(2 * r - w) < 1e-9:
        return Circle(cx, cy, w / 2)
    pts = [(cx - w / 2, cy - h / 2), (cx + w / 2, cy - h / 2), (cx + w / 2, cy + h / 2), (cx - w / 2, cy + h / 2)]
    return round_polygon(pts, [r] * 4)


def _arc(c: Point, r: float, a0_deg: float, a1_deg: float) -> Seg:
    """Дуга против часовой от угла a0 к a1 (градусы)."""
    a0, a1 = math.radians(a0_deg), math.radians(a1_deg)
    return Seg("A", (c[0] + r * math.cos(a0), c[1] + r * math.sin(a0)),
               (c[0] + r * math.cos(a1), c[1] + r * math.sin(a1)), c, r, True)


def clover(cx: float, cy: float, core_d: float, lobe_r: float, lobe_d: float) -> Path | Circle:
    """Круг диаметром core_d с четырьмя лепестками (круги радиуса lobe_r на расстоянии lobe_d по диагоналям)."""
    r0 = core_d / 2.0
    if lobe_r <= EPS:
        return Circle(cx, cy, r0)
    cos_a = (r0 * r0 + lobe_d * lobe_d - lobe_r * lobe_r) / (2 * r0 * lobe_d)
    if not -1.0 < cos_a < 1.0:
        raise SectionError("лепестки центрального канала не пересекаются с кругом")
    alpha = math.degrees(math.acos(cos_a))        # угол пересечения круга с лепестком, от диагонали
    path: Path = []
    c0 = (cx, cy)
    for k in range(4):
        diag = 45.0 + 90.0 * k
        prev_diag = diag - 90.0
        path.append(_arc(c0, r0, prev_diag + alpha, diag - alpha))        # дуга основного круга между лепестками
        lc = (cx + lobe_d * math.cos(math.radians(diag)), cy + lobe_d * math.sin(math.radians(diag)))
        p1 = path[-1].p1
        a_start = math.degrees(math.atan2(p1[1] - lc[1], p1[0] - lc[0]))
        p2 = (cx + r0 * math.cos(math.radians(diag + alpha)), cy + r0 * math.sin(math.radians(diag + alpha)))
        a_end = math.degrees(math.atan2(p2[1] - lc[1], p2[0] - lc[0]))
        if a_end <= a_start:
            a_end += 360.0
        path.append(_arc(lc, lobe_r, a_start, a_end))                      # наружная дуга лепестка
    return path


# --- площади ------------------------------------------------------------------------------------------------
def path_area(path: Path) -> float:
    """Площадь со знаком (+ если обход против часовой), точно: Грин для отрезков и дуг."""
    total = 0.0
    for s in path:
        if s.kind == "L":
            total += 0.5 * (s.p0[0] * s.p1[1] - s.p1[0] * s.p0[1])
        else:
            a0 = math.atan2(s.p0[1] - s.c[1], s.p0[0] - s.c[0])
            sw = s.sweep()
            a1 = a0 + sw
            cx, cy, r = s.c[0], s.c[1], s.r
            total += 0.5 * (r * r * sw + cx * r * (math.sin(a1) - math.sin(a0)) - cy * r * (math.cos(a1) - math.cos(a0)))
    return total


def void_area(v: Path | Circle) -> float:
    return math.pi * v.r ** 2 if isinstance(v, Circle) else abs(path_area(v))


def path_points(path: Path, per_arc: int = 48) -> list[Point]:
    """Точки контура для численных расчётов (дуги разбиваются на отрезки)."""
    pts: list[Point] = []
    for s in path:
        if s.kind == "L":
            pts.append(s.p0)
        else:
            a0 = math.atan2(s.p0[1] - s.c[1], s.p0[0] - s.c[0])
            sw = s.sweep()
            n = max(2, int(per_arc * abs(sw) / (math.pi / 2)))
            for k in range(n):
                a = a0 + sw * k / n
                pts.append((s.c[0] + s.r * math.cos(a), s.c[1] + s.r * math.sin(a)))
    return pts


def _poly_moments(pts: Sequence[Point]) -> tuple[float, float, float, float, float]:
    """Площадь, статические моменты и осевые моменты инерции многоугольника относительно начала координат."""
    a = sx = sy = ixx = iyy = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        c = x0 * y1 - x1 * y0
        a += c
        sx += (x0 + x1) * c
        sy += (y0 + y1) * c
        ixx += (y0 * y0 + y0 * y1 + y1 * y1) * c
        iyy += (x0 * x0 + x0 * x1 + x1 * x1) * c
    return a / 2, sx / 6, sy / 6, ixx / 12, iyy / 12


# --- сечение ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Section:
    outer: Path
    voids: tuple  # Path | Circle

    def area(self) -> float:
        return abs(path_area(self.outer)) - sum(void_area(v) for v in self.voids)

    def inertia(self) -> tuple[float, float]:
        """(Ix, Iy) в мм^4 относительно центра тяжести сечения (изгиб вокруг осей X и Y)."""
        parts = [(path_points(self.outer), 1.0)]
        for v in self.voids:
            pts = ([(v.cx + v.r * math.cos(t * math.pi / 90), v.cy + v.r * math.sin(t * math.pi / 90)) for t in range(180)]
                   if isinstance(v, Circle) else path_points(v))
            parts.append((pts, -1.0))
        total = sx = sy = ixx = iyy = 0.0
        for pts, sign in parts:
            a, mx, my, jx, jy = _poly_moments(pts)
            k = sign if a > 0 else -sign              # привести к положительной ориентации
            total += k * a
            sx += k * mx
            sy += k * my
            ixx += k * jx
            iyy += k * jy
        xc, yc = sx / total, sy / total
        return ixx - total * yc * yc, iyy - total * xc * xc


REQUIRED = ("p", "nx", "ny", "sw", "lip", "cw", "d1", "bw", "D")
OPTIONAL_DEFAULTS = {"rc": 0.0, "cc": 0.0, "ow": 0.0, "od": 0.0, "r1": 0.0, "r2": 0.0}


def check(dims: Mapping[str, float]) -> None:
    """Проверка размеров сечения (ShapeError/SectionError с понятным текстом)."""
    for k in REQUIRED:
        if dims.get(k) is None:
            raise SectionError(f"в таблице нет размера {k}")
    for k in ("p", "sw", "lip", "cw", "bw", "D"):
        if not dims[k] > 0:
            raise SectionError(f"размер {k} должен быть больше нуля, получено {dims[k]}")
    nx, ny = dims["nx"], dims["ny"]
    if nx != int(nx) or ny != int(ny) or nx < 1 or ny < 1:
        raise SectionError("nx и ny: целое число ячеек, не меньше 1")
    p = dims["p"]
    if not (dims["sw"] <= dims["cw"] and dims["bw"] <= dims["cw"]):
        raise SectionError("горловина sw и дно bw не могут быть шире полости cw")
    if not (dims["lip"] <= dims["d1"] <= dims["D"]):
        raise SectionError("глубины должны идти по возрастанию: lip <= d1 <= D")
    if dims["cw"] >= p - 2.0:
        raise SectionError(f"полость cw={dims['cw']:g} не помещается в шаг {p:g} (нужна стенка между пазами)")
    if dims["D"] >= p / 2:
        raise SectionError(f"глубина паза D={dims['D']:g} больше половины шага {p:g}")
    if dims.get("nt_u1", 0) > 0 and not (dims["nt_u1"] < dims["p"] / 2 and dims.get("nt_u0", 0) > dims["sw"] / 2):
        raise SectionError("канавка на грани должна лежать между пазом и серединой шага")
    if dims.get("gw", 0) > 0 and dims.get("lip", 0) - dims.get("gh", 0) <= dims.get("od", 0):
        raise SectionError("канавка gh доходит до ступеньки входа")
    if dims.get("ow", 0) > dims["cw"]:
        raise SectionError("вход ow шире полости cw")
    sm = int(dims.get("sm", 15))
    if sm != 15:
        slotted = [bool(sm >> k & 1) for k in range(4)]
        adjacent = sum(slotted) == 2 and any(slotted[k] and slotted[(k + 1) % 4] for k in range(4))
        if not adjacent or nx != 1 or ny != 1:
            raise SectionError("sm: пазы допустимы на всех сторонах или на двух соседних (сечение 1х1)")
        if int(dims.get("cut_kind", 0)) not in (1, 2):
            raise SectionError("при пазах на двух сторонах нужен срез угла: cut_kind = 1 (фаска) или 2 (дуга)")
        if dims.get("cut_kind") == 1 and not 0 < dims.get("cut_c", 0) < p:
            raise SectionError("cut_c: катет фаски, больше 0 и меньше стороны")
    if dims.get("rc", 0) > 0 and dims.get("cc", 0) > 0:
        raise SectionError("у наружных углов либо скругление rc, либо фаска cc, но не оба сразу")
    _check_voids_inside(section(dims))             # строится без ошибок, полости не пересекаются с контуром и друг с другом


def _inside(pt: Point, poly: Sequence[Point]) -> bool:
    """Точка внутри многоугольника (чёт-нечёт)."""
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _void_points(v, per_arc: int = 6) -> list[Point]:
    if isinstance(v, Circle):
        return [(v.cx + v.r * math.cos(t * math.pi / 12), v.cy + v.r * math.sin(t * math.pi / 12)) for t in range(24)]
    return path_points(v, per_arc)


def void_conflicts(sec: "Section") -> list[tuple[int, int | None]]:
    """Полости, нарушающие правило «целиком в материале»: [(номер, с чем)], с чем = None для наружного контура. Нумерация с 0."""
    outer = path_points(sec.outer, 6)
    pts = [_void_points(v) for v in sec.voids]
    found: list[tuple[int, int | None]] = []
    for i, vp in enumerate(pts):
        if not all(_inside(p, outer) for p in vp) or any(_inside(p, vp) for p in outer):
            found.append((i, None))
        for j, other in enumerate(pts):
            if i < j and (any(_inside(p, other) for p in vp) or any(_inside(p, vp) for p in other)):
                found.append((i, j))
    return found


def _check_voids_inside(sec: "Section") -> None:
    """Полости обязаны лежать целиком в материале: иначе контуры пересекаются, и КОМПАС строит сечение неверно."""
    for i, j in void_conflicts(sec):
        if j is None:
            raise SectionError(f"полость {i + 1} пересекает наружный контур (паз или край профиля): уменьшите её")
        raise SectionError(f"полости {i + 1} и {j + 1} пересекаются")


def slot_points(d: Mapping[str, float], notch_left: bool = True, notch_right: bool = True) -> list[tuple[float, float, float]]:
    """Вершины одного паза слева направо по ходу обхода: (u поперёк, глубина, радиус скругления).

    notch_left/notch_right: есть ли V-канавка на грани слева/справа от паза (у соседних пазов одной стороны между ними её нет)."""
    ow, od, sw, lip, cw = d.get("ow", 0.0), d.get("od", 0.0), d["sw"], d["lip"], d["cw"]
    d1, bw, depth = d["d1"], d["bw"], d["D"]
    r1, r2 = d.get("r1", 0.0), d.get("r2", 0.0)
    pts: list[tuple[float, float, float]] = []
    if ow > sw + EPS and od > EPS and d.get("vs", 0):
        left = [(-ow / 2, 0.0, 0.0), (-sw / 2, od, 0.0)]                        # V-паз: скос входа
    elif ow > sw + EPS and od > EPS:
        left = [(-ow / 2, 0.0, 0.0), (-ow / 2, od, 0.0), (-sw / 2, od, 0.0)]
    else:
        left = [(-sw / 2, 0.0, 0.0)]
    gw, gh = d.get("gw", 0.0), d.get("gh", 0.0)
    left += [(-sw / 2, lip, 0.0)]
    if gw > EPS and gh > EPS:                       # канавки в верхних углах полости (фиксируют гайку)
        left += [(-cw / 2 + gw, lip, 0.0), (-cw / 2 + gw, lip - gh, 0.0), (-cw / 2, lip - gh, 0.0)]
    else:
        left += [(-cw / 2, lip, d.get("rt", 0.0))]
    if abs(cw - bw) > EPS and depth > d1 + EPS:
        left += [(-cw / 2, d1, r1), (-bw / 2, depth, r2)]
    else:
        left += [(-cw / 2, depth, r2)]
    nt0, nt1, ntd, nti = d.get("nt_u0", 0.0), d.get("nt_u1", 0.0), d.get("nt_d", 0.0), d.get("nt_in", 0.0)
    notch = nt1 > nt0 > 0 and ntd > EPS                # V-канавки на наружной грани по обе стороны паза
    if notch and notch_left:
        pts += [(-nt1, 0.0, 0.0), (-nt1 + nti, ntd, 0.0), (-nt0 - nti, ntd, 0.0), (-nt0, 0.0, 0.0)]
    pts += left
    pts += [(-u, dep, r) for (u, dep, r) in reversed(left)]   # правая половина: зеркало левой от дна к поверхности
    if notch and notch_right:
        pts += [(nt0, 0.0, 0.0), (nt0 + nti, ntd, 0.0), (nt1 - nti, ntd, 0.0), (nt1, 0.0, 0.0)]
    return pts


def _outer_path(d: Mapping[str, float]) -> Path:
    p, nx, ny = d["p"], int(d["nx"]), int(d["ny"])
    w, h = nx * p, ny * p
    hx, hy = w / 2, h / 2
    rc, cc = d.get("rc", 0.0), d.get("cc", 0.0)
    corners = [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]
    dirs = [(1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0)]          # обход против часовой
    normals = [(0.0, 1.0), (-1.0, 0.0), (0.0, -1.0), (1.0, 0.0)]       # внутрь материала (слева по ходу)
    counts = [nx, ny, nx, ny]
    slot_variants = {(a, b): slot_points(d, a, b) for a in (True, False) for b in (True, False)}
    sm = int(d.get("sm", 15))
    if sm != 15:
        return _outer_two_sides(d, sm, corners, dirs, normals, slot_variants)
    pts: list[Point] = []
    radii: list[float] = []
    for side in range(4):
        start, dv, nv = corners[side], dirs[side], normals[side]
        if cc > EPS:                                                    # фаска: вместо угла две вершины
            back = dirs[side - 1]
            pts.append((start[0] - back[0] * cc, start[1] - back[1] * cc))
            radii.append(0.0)
            pts.append((start[0] + dv[0] * cc, start[1] + dv[1] * cc))
            radii.append(0.0)
        else:
            pts.append(start)
            radii.append(rc)
        for k in range(counts[side]):
            s = (k + 0.5) * p
            cx, cy = start[0] + dv[0] * s, start[1] + dv[1] * s
            for (u, depth, r) in slot_variants[(k == 0, k == counts[side] - 1)]:
                pts.append((cx + dv[0] * u + nv[0] * depth, cy + dv[1] * u + nv[1] * depth))
                radii.append(r)
    return round_polygon(pts, radii)


def _outer_two_sides(d, sm, corners, dirs, normals, slot_variants) -> Path:
    """Контур профиля с пазами на двух соседних сторонах и срезом угла (фаска или дуга) на противоположном."""
    p = d["p"]
    slotted = [bool(sm >> k & 1) for k in range(4)]
    a = next(k for k in range(4) if slotted[k] and slotted[(k + 1) % 4])
    rc = d.get("rc", 0.0)
    kind = int(d["cut_kind"])
    pts: list[Point] = []
    radii: list[float] = []
    for side in (a, (a + 1) % 4):
        start, dv, nv = corners[side], dirs[side], normals[side]
        pts.append(start)
        radii.append(0.0 if (side == a and kind == 2) else rc)
        cx, cy = start[0] + dv[0] * 0.5 * p, start[1] + dv[1] * 0.5 * p
        for (u, depth, r) in slot_variants[(True, True)]:
            pts.append((cx + dv[0] * u + nv[0] * depth, cy + dv[1] * u + nv[1] * depth))
            radii.append(r)
    end = corners[(a + 2) % 4]                      # конец второй стороны с пазами
    first = corners[a]
    if kind == 1:
        leg = p - d["cut_c"]
        d2, d3 = dirs[(a + 2) % 4], dirs[(a + 3) % 4]
        pts.append(end)
        radii.append(rc)
        pts.append((end[0] + d2[0] * leg, end[1] + d2[1] * leg))
        radii.append(0.0)
        pts.append((first[0] - d3[0] * leg, first[1] - d3[1] * leg))
        radii.append(0.0)
        return round_polygon(pts, radii)
    pts.append(end)
    radii.append(0.0)
    path = round_polygon(pts, radii)
    chord = path.pop()                              # хорда end -> first заменяется дугой сектора
    centre = corners[(a + 1) % 4]
    return path + [Seg("A", chord.p0, chord.p1, centre, p, True)]


def section(d: Mapping[str, float]) -> Section:
    p, nx, ny = d["p"], int(d["nx"]), int(d["ny"])
    w, h = nx * p, ny * p
    voids: list = []
    centers = [((i + 0.5) * p - w / 2, (j + 0.5) * p - h / 2) for i in range(nx) for j in range(ny)]
    for cx, cy in centers:
        if d.get("core_w"):
            voids.append(rounded_rect(cx, cy, d["core_w"], d.get("core_h", d["core_w"]), d.get("core_r", 0.0)))
        elif d.get("core_d"):
            voids.append(clover(cx, cy, d["core_d"], d.get("lobe_r", 0.0), d.get("lobe_d", 0.0)))
    if d.get("ch_w"):
        off, cw_, ch_h = d["ch_off"], d["ch_w"], d.get("ch_h", d["ch_w"])
        for sx in (-1, 1):
            for sy in (-1, 1):
                voids.append(rounded_rect(sx * (w / 2 - off), sy * (h / 2 - off), cw_, ch_h, d.get("ch_r", 0.0)))
    if d.get("web_w"):
        for i in range(nx - 1):                       # перемычки между ячейками вдоль X (поперёк перемычки ось X)
            for j in range(ny):
                voids.append(rounded_rect((i + 1) * p - w / 2, (j + 0.5) * p - h / 2, d["web_t"], d["web_w"], d.get("web_r", 0.0)))
        for i in range(nx):
            for j in range(ny - 1):
                voids.append(rounded_rect((i + 0.5) * p - w / 2, (j + 1) * p - h / 2, d["web_w"], d["web_t"], d.get("web_r", 0.0)))
    n = 1                                              # явные полости v1..vn: скруглённые прямоугольники или ромбы
    while f"v{n}_w" in d or f"v{n}_np" in d:
        if f"v{n}_np" in d:                            # полость-многоугольник: вершины v_p1x, v_p1y, v_p2x, ...
            cnt = int(d[f"v{n}_np"])
            poly = [(d[f"v{n}_p{i}x"], d[f"v{n}_p{i}y"]) for i in range(1, cnt + 1)]
            if _poly_moments(poly)[0] < 0:
                poly.reverse()
            voids.append(round_polygon(poly, [0.0] * cnt))
            n += 1
            continue
        x, y, vw, vh, vr = d[f"v{n}_x"], d[f"v{n}_y"], d[f"v{n}_w"], d.get(f"v{n}_h", d[f"v{n}_w"]), d.get(f"v{n}_r", 0.0)
        if d.get(f"v{n}_k", 0) == 1:                   # ромб с диагоналями vw (по X) и vh (по Y), углы скруглены радиусом vr
            voids.append(round_polygon([(x + vw / 2, y), (x, y + vh / 2), (x - vw / 2, y), (x, y - vh / 2)], [vr] * 4))
        else:
            voids.append(rounded_rect(x, y, vw, vh, vr))
        n += 1
    return Section(_outer_path(d), tuple(voids))


def draw(sketch, sec: Section) -> None:
    """Нарисовать сечение в открытом эскизе (внешний контур и полости; КОМПАС сам делает отверстия во вложенных контурах)."""
    def draw_path(path: Path) -> None:
        for seg in path:
            if seg.kind == "L":
                sketch.line(seg.p0[0], seg.p0[1], seg.p1[0], seg.p1[1])
            else:
                a0, a1 = seg.sketch_angles()
                sketch.arc(seg.c[0], seg.c[1], seg.r, a0, a1)

    draw_path(sec.outer)
    for v in sec.voids:
        if isinstance(v, Circle):
            sketch.circle(v.cx, v.cy, v.r)
        else:
            draw_path(v)
