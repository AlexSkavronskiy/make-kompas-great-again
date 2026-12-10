"""Формы C04: муфты (жёсткая зажимная, кулачковые и кулачково-дисковая Олдхэма).

Ось детали OY, верх в плоскости XOZ (y = 0), тело ниже (y < 0). Модели узнаваемы по главным чертам изделия, все
размеры не из таблицы — условные (выведены из табличных d1/l1/hub), описаны ниже и в `notes` таблиц.

- `coupling_rigid` (ELESA GN 2264): жёсткая зажимная муфта. Цилиндр d1 длиной l1 со сквозным отверстием d2, одна
  сквозная прорезь под зажим вдоль всей длины (ширина 0.06·d1) и четыре зажимных винта (по два в каждой половине).
  Каждый винт видим: цековка под головку (диаметр 1.8·d_винта, условно) входит с наружной поверхности по одну
  сторону прорези и сквозное отверстие под тело винта продолжается через прорезь в другую сторону. Ось винта
  перпендикулярна прорези (вдоль Z), на расстоянии от оси (bore/2 + d1/2)/2.
- `coupling_jaw` (KTR ROTEX GS) и `coupling_jaw_seats` (MISUMI CPJC): кулачковые зажимные муфты. Две ступицы
  длиной hub и средняя зона, где кулачки обеих ступиц чередуются с зубьями звёздочки (диаметр 0.86·d1, условно).
  Два кулачка на ступицу (условно): у верхней ступицы на +X и −X, у нижней на +Z и −Z; кулачок — прямая полоса
  шириной 0.42·d1, срезанная наружной окружностью d1. В средней зоне всё вне четырёх кулачков утоплено до звёздочки,
  поэтому она видна как явно меньшее кольцо между кулачками. Чтобы кулачки читались как принадлежащие своей ступице,
  у вершины каждого кулачка вырезается осевой зазор высотой max(0.06·l1, 0.6 мм) до противоположной ступицы. У каждой
  ступицы прорезь под зажим и видимый зажимной винт (цековка + сквозное отверстие, как у жёсткой). Среднее отверстие —
  большая посадка (max d2/d3).
- `coupling_oldham` (ELESA GN 2243): кулачково-дисковая (Олдхэма). Две ступицы и средний диск (толщина 0.30·l1)
  разделены зазорами (0.10·l1, не меньше 0.5 мм); каждый зазор перекрыт прямым шипом-полосой во весь диаметр
  (ширина 0.36·d1, но шире отверстия на 0.06·d1 с каждой стороны), шипы двух зазоров перпендикулярны, как шипы
  ступиц в пазах диска. Всё условное, кроме d1, d2, d3, d5, l1.

Прорези и отверстия строятся вырезанием эскиза на XOY в обе стороны; объём считается точно. Зажимной винт это
пересечение цилиндра вдоль Z с телом вращения вокруг OY: объём его выреза считается численным интегрированием
(одномерная квадратура по z площади диска, срезанного окружностью), относительная погрешность < 1e-7.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Point, Shape, ShapeError, _need, _positive, _revolve_profile, revolved_volume

# --- условные размеры (не из таблицы, выведены из d1/l1/hub) ------------------------------------------
SLIT_W = 0.06          # ширина прорези под зажим, доля d1
SCREW_R = 0.045        # радиус тела зажимного винта, доля d1 (не больше 2 мм)
CBORE_K = 1.8          # диаметр цековки под головку = 1.8·(диаметр винта), т.е. радиус цековки = CBORE_K·r_винта
JAW_W = 0.42           # ширина кулачка, доля d1
SPIDER_OD = 0.86       # наружный диаметр звёздочки, доля d1
JAW_GAP = 0.06         # высота осевого зазора у вершины кулачка, доля l1
JAW_GAP_MIN = 0.6      # минимум осевого зазора, мм
DISC_L = 0.30          # толщина среднего диска Олдхэма, доля l1
GAP_L = 0.10           # толщина зазора Олдхэма, доля l1
GAP_MIN = 0.5          # минимум зазора Олдхэма, мм
RIB_W = 0.36           # ширина шипа Олдхэма, доля d1
RIB_MARGIN = 0.06      # шип шире отверстия хотя бы на эту долю d1 с каждой стороны
SCREW_TOL = 2e-3       # КОМПАС ошибается на 0.4-0.6 % объёма выреза винта поперёк цилиндра (живой v25, итог ~1e-4)
RIB_MAX = 0.75         # полуширина шипа не больше этой доли радиуса


def _paint(part, tag: str) -> None:
    """Метка цвета для предпросмотра без КОМПАС (tools/csg_preview.py); у настоящей детали ничего не делает."""
    fn = getattr(part, "paint", None)
    if callable(fn):
        fn(tag)


# --- геометрия зажимного винта (цековка + сквозное отверстие, ось вдоль Z) -----------------------------
def _screw_dims(d1: float, bore: float) -> tuple[float, float, float, float]:
    """Радиусы тела винта и цековки, радиальное положение оси и полувысота хода винта сквозь тело."""
    big_r = d1 / 2.0
    r_s = min(SCREW_R * d1, 2.0)
    r_cb = CBORE_K * r_s
    x_s = (d1 + bore) / 4.0                       # (bore/2 + d1/2) / 2
    h = math.sqrt(max(0.0, big_r * big_r - x_s * x_s))
    return r_s, r_cb, x_s, h


def _clip_area(r: float, x_s: float, big_r: float, z: float) -> float:
    """Площадь диска радиуса r (центр на расстоянии x_s от оси) внутри окружности радиуса big_r при сечении z."""
    X = math.sqrt(max(0.0, big_r * big_r - z * z))
    s = X - x_s
    if s >= r:
        return math.pi * r * r
    if s <= -r:
        return 0.0
    return math.pi * r * r - r * r * math.acos(s / r) + s * math.sqrt(r * r - s * s)


def _adaptive_simpson(f, a: float, b: float, tol: float = 1e-13, depth: int = 40) -> float:
    def simp(a, b, fa, fm, fb):
        return (b - a) * (fa + 4.0 * fm + fb) / 6.0

    def rec(a, b, fa, fm, fb, whole, depth):
        m = (a + b) / 2.0
        lm, rm = (a + m) / 2.0, (m + b) / 2.0
        flm, frm = f(lm), f(rm)
        left = simp(a, m, fa, flm, fm)
        right = simp(m, b, fm, frm, fb)
        delta = left + right - whole
        if depth <= 0 or abs(delta) <= 15.0 * tol:
            return left + right + delta / 15.0
        return rec(a, m, fa, flm, fm, left, depth - 1) + rec(m, b, fm, frm, fb, right, depth - 1)

    fa, fb = f(a), f(b)
    fm = f((a + b) / 2.0)
    return rec(a, b, fa, fm, fb, simp(a, b, fa, fm, fb), depth)


def _disk_int(r: float, x_s: float, big_r: float, z0: float, z1: float) -> float:
    """∫ _clip_area(r, x_s, big_r, z) dz по [z0, z1] (объём диска, срезанного телом, при сечении вдоль z)."""
    if z1 <= z0:
        return 0.0
    return _adaptive_simpson(lambda z: _clip_area(r, x_s, big_r, z), z0, z1)


def _screw_volume(d1: float, bore: float, w_slit: float) -> float:
    """Объём, вырезаемый одним зажимным винтом (цековка с +Z стороны, тело винта с −Z), без учёта уже вырезанной прорези."""
    r_s, r_cb, x_s, h = _screw_dims(d1, bore)
    half = w_slit / 2.0
    big_r = d1 / 2.0
    return _disk_int(r_s, x_s, big_r, -h, -half) + _disk_int(r_cb, x_s, big_r, half, h)


def _cut_slit(part, bore: float, d1: float, y1: float, y2: float, w: float) -> None:
    """Прорезь под зажим: радиальный паз от отверстия bore до наружного d1, ширина w, по длине [y1, y2]."""
    big_r = d1 / 2.0
    with part.sketch("XOY") as sk:
        sk.rect(bore / 2.0, y1, big_r - bore / 2.0, y2 - y1)
    part.cut_extrude(sk, w, direction="middle")


def _cut_screw(part, x_s: float, y_s: float, r_s: float, r_cb: float, h: float) -> None:
    """Зажимной винт: цековка (головка) с +Z стороны до прорези, сквозное отверстие под тело с −Z стороны."""
    with part.sketch("XOY") as sk:
        sk.circle(x_s, y_s, r_cb)
    part.cut_extrude(sk, h, direction="normal")          # цековка: от прорези (z=0) до наружной поверхности +Z
    with part.sketch("XOY") as sk:
        sk.circle(x_s, y_s, r_s)
    part.cut_extrude(sk, h, direction="reverse")         # тело винта: сквозное от прорези до поверхности −Z


# --- жёсткая зажимная муфта (GN 2264) ------------------------------------------------------------------
def _slit_area(big_r: float, r0: float, w: float) -> float:
    """Сечение прорези шириной w от радиуса r0 до наружной ДУГИ радиуса big_r (живой v25 сошёлся до 1e-11)."""
    half = w / 2.0
    return half * math.sqrt(big_r * big_r - half * half) + big_r * big_r * math.asin(half / big_r) - r0 * w


def _rigid_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d1", "d2", "l1"), "жёсткая зажимная муфта")
    _positive(dims, ("d1", "d2", "l1"))
    if dims["d2"] >= dims["d1"]:
        raise ShapeError("отверстие d2 должно быть меньше наружного диаметра d1")
    _r_s, r_cb, _x_s, _h = _screw_dims(dims["d1"], dims["d2"])
    if r_cb >= (dims["d1"] - dims["d2"]) / 4.0:
        raise ShapeError("цековка зажимного винта задевает отверстие d2 или наружную поверхность")


def _rigid_volume(dims: Mapping[str, float], length: float | None) -> float:
    d1, d2, big_l = dims["d1"], dims["d2"], dims["l1"]
    big_r, rb = d1 / 2.0, d2 / 2.0
    w = SLIT_W * d1
    base = math.pi * (big_r ** 2 - rb ** 2) * big_l
    slit = _slit_area(big_r, rb, w) * big_l
    screws = 4.0 * _screw_volume(d1, d2, w)
    return base - slit - screws


def _rigid_build(part, dims: Mapping[str, float], length: float | None) -> None:
    d1, d2, big_l = dims["d1"], dims["d2"], dims["l1"]
    big_r, rb = d1 / 2.0, d2 / 2.0
    w = SLIT_W * d1
    _revolve_profile(part, [(rb, 0.0), (big_r, 0.0), (big_r, -big_l), (rb, -big_l)])
    _cut_slit(part, d2, d1, -big_l, 0.0, w)
    r_s, r_cb, x_s, h = _screw_dims(d1, d2)
    for k in (1, 2, 4, 5):                        # по два винта в каждой половине
        _cut_screw(part, x_s, -k * big_l / 6.0, r_s, r_cb, h)


# --- кулачковые муфты (ROTEX GS, CPJC) ------------------------------------------------------------------
def _lobe_area(big_r: float, r_sp: float, hw: float) -> float:
    """Площадь целого кулачка (лепестка): {|v| <= hw, u >= sqrt(r_sp^2 - v^2), u^2+v^2 <= big_r^2}."""
    return (hw * math.sqrt(max(0.0, big_r * big_r - hw * hw)) + big_r * big_r * math.asin(hw / big_r)
            - hw * math.sqrt(max(0.0, r_sp * r_sp - hw * hw)) - r_sp * r_sp * math.asin(hw / r_sp))


def _gap_area(big_r: float, r_sp: float, hw: float) -> float:
    """Площадь осевого зазора у вершины кулачка: {|v| <= hw, u >= r_sp, u^2+v^2 <= big_r^2} (круговой сегмент)."""
    return (hw * math.sqrt(max(0.0, big_r * big_r - hw * hw))
            + big_r * big_r * math.asin(hw / big_r) - 2.0 * hw * r_sp)


def _jaw_sketch(sk, big_r: float, r_sp: float, hw: float) -> None:
    """Сечение средней зоны: окружность big_r, 4 кулачка шириной 2·hw (по ±X и ±Z), между ними утоплено до r_sp."""
    alpha = math.degrees(math.asin(hw / big_r))
    beta = math.degrees(math.asin(hw / r_sp))
    for i in range(4):
        phi = 90.0 * i
        sk.arc(0.0, 0.0, big_r, phi - alpha, phi + alpha)                       # наружная дуга кулачка
        sk.line(big_r * math.cos(math.radians(phi + alpha)), big_r * math.sin(math.radians(phi + alpha)),
                r_sp * math.cos(math.radians(phi + beta)), r_sp * math.sin(math.radians(phi + beta)))
        sk.arc(0.0, 0.0, r_sp, phi + beta, phi + 90.0 - beta)                   # дуга звёздочки между кулачками
        sk.line(r_sp * math.cos(math.radians(phi + 90.0 - beta)), r_sp * math.sin(math.radians(phi + 90.0 - beta)),
                big_r * math.cos(math.radians(phi + 90.0 - alpha)), big_r * math.sin(math.radians(phi + 90.0 - alpha)))


def _cut_jaw_gaps(part, big_r: float, r_sp: float, hw: float, hub: float, big_l: float, g: float) -> None:
    """Осевые зазоры у вершин кулачков: у кулачков ±X — над нижней ступицей, у кулачков ±Z — под верхней."""
    over = big_r * 1.05
    y_top_b = -(big_l - hub)                     # верх нижней ступицы B
    for sign in (1.0, -1.0):                     # кулачки верхней ступицы A (±X), зазор над ступицей B
        x0, x1 = sign * r_sp, sign * over
        with part.sketch("XOY") as sk:
            sk.rect(min(x0, x1), y_top_b, abs(x1 - x0), g)
        part.cut_extrude(sk, 2.0 * hw, direction="middle")     # режет полосу |z| <= hw
    for sign in (1.0, -1.0):                     # кулачки нижней ступицы B (±Z)
        z0, z1 = sign * r_sp, sign * over
        with part.sketch("YOZ") as sk:           # ось X эскиза это −Z, ось Y это −Y
            sk.rect(min(-z1, -z0), hub, abs(z1 - z0), g)
        part.cut_extrude(sk, 2.0 * hw, direction="middle")     # режет полосу |x| <= hw


def _jaw_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d1", "d2", "d3", "l1", "hub"), "кулачковая муфта")
    _positive(dims, ("d1", "d2", "d3", "l1", "hub"))
    d1, d2, d3, big_l, hub = (dims[k] for k in ("d1", "d2", "d3", "l1", "hub"))
    if d2 >= d1 or d3 >= d1:
        raise ShapeError("отверстия d2 и d3 должны быть меньше наружного диаметра d1")
    if 2.0 * hub >= big_l:
        raise ShapeError("между двумя ступицами должно оставаться место для звёздочки")
    r_sp = SPIDER_OD * d1 / 2.0
    if max(d2, d3) >= SPIDER_OD * d1:
        raise ShapeError("большая посадка больше звёздочки (увеличьте d1)")
    hw = JAW_W * d1 / 2.0
    if hw >= r_sp or math.asin(hw / r_sp) >= math.radians(45.0):
        raise ShapeError("кулачок шире звёздочки (кулачки перекрываются)")
    g = max(JAW_GAP * big_l, JAW_GAP_MIN)
    if big_l - 2.0 * hub <= 2.0 * g:
        raise ShapeError("средняя зона короче двух осевых зазоров кулачков")
    for bore in (d2, d3):
        _r_s, r_cb, _x_s, _h = _screw_dims(d1, bore)
        if r_cb >= (d1 - bore) / 4.0:
            raise ShapeError("цековка зажимного винта задевает посадку или наружную поверхность")


def _jaw_volume(dims: Mapping[str, float], length: float | None) -> float:
    d1, d2, d3, big_l, hub = (dims[k] for k in ("d1", "d2", "d3", "l1", "hub"))
    big_r = d1 / 2.0
    r_sp = SPIDER_OD * d1 / 2.0
    r2, r3, rm = d2 / 2.0, d3 / 2.0, max(d2, d3) / 2.0
    w = SLIT_W * d1
    hw = JAW_W * d1 / 2.0
    g = max(JAW_GAP * big_l, JAW_GAP_MIN)
    e = big_l - 2.0 * hub
    cross = math.pi * r_sp ** 2 + 4.0 * _lobe_area(big_r, r_sp, hw)
    body = cross * e + math.pi * big_r ** 2 * (2.0 * hub)
    bore = math.pi * (r2 ** 2 * hub + rm ** 2 * e + r3 ** 2 * hub)
    slit = (_slit_area(big_r, r2, w) + _slit_area(big_r, r3, w)) * hub
    screws = _screw_volume(d1, d2, w) + _screw_volume(d1, d3, w)
    gaps = 4.0 * _gap_area(big_r, r_sp, hw) * g
    return body - bore - slit - screws - gaps


def _jaw_build(part, dims: Mapping[str, float], length: float | None) -> None:
    d1, d2, d3, big_l, hub = (dims[k] for k in ("d1", "d2", "d3", "l1", "hub"))
    big_r = d1 / 2.0
    r_sp = SPIDER_OD * d1 / 2.0
    rm = max(d2, d3) / 2.0
    w = SLIT_W * d1
    hw = JAW_W * d1 / 2.0
    g = max(JAW_GAP * big_l, JAW_GAP_MIN)
    _paint(part, "red")
    with part.sketch("XOZ") as sk:
        _jaw_sketch(sk, big_r, r_sp, hw)
    part.extrude(sk, big_l, direction="reverse")                 # призма средней зоны (звёздочка + кулачки) на всю длину
    _paint(part, "body")
    _revolve_profile(part, [(0.0, 0.0), (big_r, 0.0), (big_r, -hub), (0.0, -hub)])   # верхняя ступица
    _revolve_profile(part, [(0.0, -big_l + hub), (big_r, -big_l + hub), (big_r, -big_l), (0.0, -big_l)])
    # отверстия: посадки d2/d3 по краям, большая посадка в средней зоне
    _revolve_profile(part, _dedupe([(0.0, 0.0), (d2 / 2.0, 0.0), (d2 / 2.0, -hub), (rm, -hub),
                                    (rm, -big_l + hub), (d3 / 2.0, -big_l + hub), (d3 / 2.0, -big_l),
                                    (0.0, -big_l)]), cut=True)
    _cut_slit(part, d2, d1, -hub, 0.0, w)                        # прорезь верхней ступицы
    _cut_slit(part, d3, d1, -big_l, -big_l + hub, w)             # прорезь нижней ступицы
    r_top, r_cb_top, x_top, h_top = _screw_dims(d1, d2)
    _cut_screw(part, x_top, -hub / 2.0, r_top, r_cb_top, h_top)
    r_bot, r_cb_bot, x_bot, h_bot = _screw_dims(d1, d3)
    _cut_screw(part, x_bot, -big_l + hub / 2.0, r_bot, r_cb_bot, h_bot)
    _cut_jaw_gaps(part, big_r, r_sp, hw, hub, big_l, g)


def _dedupe(points: list[Point]) -> list[Point]:
    out: list[Point] = []
    for p in points:
        if not out or abs(out[-1][0] - p[0]) > 1e-9 or abs(out[-1][1] - p[1]) > 1e-9:
            out.append(p)
    return out


# --- кулачково-дисковая муфта Олдхэма (GN 2243) ---------------------------------------------------------
def _oldham_dims(dims: Mapping[str, float]) -> dict[str, float]:
    d1, big_l = dims["d1"], dims["l1"]
    g = max(GAP_L * big_l, GAP_MIN)
    td = DISC_L * big_l
    h = (big_l - 2.0 * g - td) / 2.0
    rg = max(dims["d2"], dims["d3"], dims["d5"]) / 2.0
    a = max(RIB_W * d1 / 2.0, rg + RIB_MARGIN * d1)
    return {"l1": big_l, "g": g, "td": td, "h": h, "rg": rg, "a": a}


def _oldham_profile(dims: Mapping[str, float]) -> list[Point]:
    d1, d2, d3, d5 = dims["d1"], dims["d2"], dims["d3"], dims["d5"]
    o = _oldham_dims(dims)
    big_r, r2, r3, r5, rg = d1 / 2.0, d2 / 2.0, d3 / 2.0, d5 / 2.0, o["rg"]
    h, g, td, big_l = o["h"], o["g"], o["td"], o["l1"]
    return _dedupe([(r2, 0.0), (big_r, 0.0), (big_r, -big_l), (r3, -big_l),
                    (r3, -h - 2 * g - td), (rg, -h - 2 * g - td), (rg, -h - g - td), (r5, -h - g - td),
                    (r5, -h - g), (rg, -h - g), (rg, -h), (r2, -h)])


def _oldham_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d1", "d2", "d3", "d5", "l1"), "кулачково-дисковая муфта")
    _positive(dims, ("d1", "d2", "d3", "d5", "l1"))
    for key in ("d2", "d3", "d5"):
        if dims[key] >= dims["d1"]:
            raise ShapeError(f"отверстие {key} должно быть меньше наружного диаметра d1")
    o = _oldham_dims(dims)
    if o["a"] > RIB_MAX * dims["d1"] / 2.0:
        raise ShapeError("отверстие слишком велико: для шипа Олдхэма не остаётся стенки")
    if o["h"] <= 0.0:
        raise ShapeError("длина l1 мала для двух ступиц, диска и зазоров")


def _strip_in_circle(r: float, a: float) -> float:
    """Площадь полосы |x| <= a внутри окружности радиуса r."""
    if a >= r:
        return math.pi * r * r
    return 2.0 * (a * math.sqrt(r * r - a * a) + r * r * math.asin(a / r))


def _oldham_volume(dims: Mapping[str, float], length: float | None) -> float:
    o = _oldham_dims(dims)
    big_r, rg, a = dims["d1"] / 2.0, o["rg"], o["a"]
    solid = revolved_volume(_oldham_profile(dims))
    rib = _strip_in_circle(big_r, a) - _strip_in_circle(rg, a)       # шип в зазоре: полоса минус отверстие
    gap = math.pi * (big_r ** 2 - rg ** 2) - rib
    return solid - 2.0 * gap * o["g"]


def _oldham_build(part, dims: Mapping[str, float], length: float | None) -> None:
    d1 = dims["d1"]
    o = _oldham_dims(dims)
    big_r, h, g, td, a = d1 / 2.0, o["h"], o["g"], o["td"], o["a"]
    through = 2.0 * d1
    _revolve_profile(part, _oldham_profile(dims))
    # верхний зазор: остаётся шип-полоса |x| <= a (поперёк оси Z)
    with part.sketch("XOY") as sk:
        sk.rect(a, -h - g, big_r * 1.05 - a, g)
        sk.rect(-big_r * 1.05, -h - g, big_r * 1.05 - a, g)
    part.cut_extrude(sk, through, direction="middle")
    # нижний зазор: шип-полоса |z| <= a, перпендикулярно верхнему (эскиз на YOZ: вторая координата это −y)
    y1, y2 = h + g + td, h + 2 * g + td
    with part.sketch("YOZ") as sk:
        sk.polyline([(a, y1), (big_r * 1.05, y1), (big_r * 1.05, y2), (a, y2)])
        sk.polyline([(-a, y1), (-big_r * 1.05, y1), (-big_r * 1.05, y2), (-a, y2)])
    part.cut_extrude(sk, through, direction="middle")


# --- чертежи --------------------------------------------------------------------------------------------
def _jaw_draw(dims: Mapping[str, float], profile: list[Point], seat: float, seat_label: str):
    from .drawing import Circle, Line, THIN, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num

    d1, d2, d3, big_l = dims["d1"], dims["d2"], dims["d3"], dims["l1"]
    gap = 0.18 * d1
    text = 0.03 * d1 + 0.3
    prims: list = []
    for sign in (-1, 1):
        prims += _poly([(sign * x, y) for x, y in profile])
    prims += [Line(-d2 / 2, 0, d2 / 2, 0, THIN), Line(-d3 / 2, -big_l, d3 / 2, -big_l, THIN)]
    _center_v(prims, 0, gap * 0.5, -big_l - gap * 0.5)
    dim_h(prims, -d1 / 2, d1 / 2, 0, 2 * gap, f"d1 {num(d1)}", text)
    dim_h(prims, -d2 / 2, d2 / 2, 0, gap, f"d2 {num(d2)}", text)
    dim_h(prims, -d3 / 2, d3 / 2, -big_l, -big_l - gap, f"d3 {num(d3)}", text)
    dim_v(prims, -big_l, 0, d1 / 2, d1 / 2 + gap, f"l1 {num(big_l)}", text)
    dim_v(prims, -seat, 0, -d1 / 2, -d1 / 2 - gap, f"{seat_label} {num(seat)}", text)
    if seat_label == "hub":
        dim_v(prims, -big_l, seat - big_l, -d1 / 2, -d1 / 2 - gap, f"hub {num(seat)}", text)
    side = (-d1 / 2 - gap * 1.8, -big_l - gap * 1.8, d1 / 2 + gap * 2.8, 2 * gap * 1.8)
    cx = side[2] + gap + d1 / 2
    cy = -big_l / 2
    prims += [Circle(cx, cy, d1 / 2), Circle(cx, cy, d2 / 2), Circle(cx, cy, d3 / 2, THIN)]
    _center_h(prims, cx - d1 / 2 - gap * 0.5, cx + d1 / 2 + gap * 0.5, cy)
    _center_v(prims, cx, cy - d1 / 2 - gap * 0.5, cy + d1 / 2 + gap * 0.5)
    end = (cx - d1 / 2 - gap * 0.6, cy - d1 / 2 - gap * 0.6, cx + d1 / 2 + gap * 0.6, cy + d1 / 2 + gap * 0.6)
    return _finish(prims, [side, end], (("Разрез по оси", "слева"), ("Вид с торца", "справа")))


def draw_coupling_rigid(dims: Mapping[str, float], length: float | None = None):
    """Жёсткая зажимная муфта: разрез по оси с прорезью и зажимными отверстиями, вид с торца (C-образ)."""
    from .drawing import Circle, Line, THIN, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num

    d1, d2, big_l = dims["d1"], dims["d2"], dims["l1"]
    gap = 0.18 * d1
    text = 0.03 * d1 + 0.3
    prims: list = []
    for sign in (-1, 1):
        prims += _poly([(sign * d2 / 2, 0), (sign * d1 / 2, 0), (sign * d1 / 2, -big_l), (sign * d2 / 2, -big_l)])
    for k in (1, 2, 4, 5):
        y = -k * big_l / 6.0
        prims += [Line(d2 / 2, y, d1 / 2, y, THIN)]
    prims += [Line(-d2 / 2, 0, d2 / 2, 0, THIN), Line(-d2 / 2, -big_l, d2 / 2, -big_l, THIN)]
    _center_v(prims, 0, gap * 0.5, -big_l - gap * 0.5)
    dim_h(prims, -d1 / 2, d1 / 2, 0, gap, f"d1 {num(d1)}", text)
    dim_h(prims, -d2 / 2, d2 / 2, -big_l, -big_l - gap, f"d2 {num(d2)}", text)
    dim_v(prims, -big_l, 0, d1 / 2, d1 / 2 + gap, f"l1 {num(big_l)}", text)
    side = (-d1 / 2 - gap * 0.6, -big_l - gap * 1.8, d1 / 2 + gap * 2.8, gap * 1.8)
    cx = side[2] + gap + d1 / 2
    cy = -big_l / 2
    prims += [Circle(cx, cy, d1 / 2), Circle(cx, cy, d2 / 2)]
    _center_h(prims, cx - d1 / 2 - gap * 0.5, cx + d1 / 2 + gap * 0.5, cy)
    _center_v(prims, cx, cy - d1 / 2 - gap * 0.5, cy + d1 / 2 + gap * 0.5)
    end = (cx - d1 / 2 - gap * 0.6, cy - d1 / 2 - gap * 0.6, cx + d1 / 2 + gap * 0.6, cy + d1 / 2 + gap * 0.6)
    return _finish(prims, [side, end], (("Разрез по оси", "слева"), ("Вид с торца", "справа")))


def _jaw_wall_profile(dims: Mapping[str, float]) -> list[Point]:
    """Правая половина осевого сечения стенки кулачковой муфты."""
    d1, d2, d3, big_l, hub = (dims[k] for k in ("d1", "d2", "d3", "l1", "hub"))
    rm = max(d2, d3) / 2.0
    return _dedupe([(d2 / 2.0, 0.0), (d1 / 2.0, 0.0), (d1 / 2.0, -big_l), (d3 / 2.0, -big_l),
                    (d3 / 2.0, -big_l + hub), (rm, -big_l + hub), (rm, -hub), (d2 / 2.0, -hub)])


def draw_coupling_jaw(dims: Mapping[str, float], length: float | None = None):
    """Кулачковая муфта: разрез по оси со ступицами и средней зоной, вид с торца."""
    return _jaw_draw(dims, _jaw_wall_profile(dims), dims["hub"], "hub")


def draw_seated_jaw(dims: Mapping[str, float], length: float | None = None):
    """Кулачковая муфта с посадками: разрез по оси и вид с торца."""
    return draw_coupling_jaw(dims, length)


def draw_coupling_oldham(dims: Mapping[str, float], length: float | None = None):
    """Кулачково-дисковая муфта: разрез по оси со ступицами, диском и зазорами, вид с торца."""
    from .drawing import Circle, Line, THIN, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num

    d1, d2, d3, big_l = dims["d1"], dims["d2"], dims["d3"], dims["l1"]
    o = _oldham_dims(dims)
    h, g, td = o["h"], o["g"], o["td"]
    gap = 0.18 * d1
    text = 0.03 * d1 + 0.3
    profile = _oldham_profile(dims)
    prims: list = []
    for sign in (-1, 1):
        prims += _poly([(sign * x, y) for x, y in profile])
    prims += [Line(-d2 / 2, 0, d2 / 2, 0, THIN), Line(-d3 / 2, -big_l, d3 / 2, -big_l, THIN)]
    _center_v(prims, 0, gap * 0.5, -big_l - gap * 0.5)
    dim_h(prims, -d1 / 2, d1 / 2, 0, 2 * gap, f"d1 {num(d1)}", text)
    dim_h(prims, -d2 / 2, d2 / 2, 0, gap, f"d2 {num(d2)}", text)
    dim_h(prims, -d3 / 2, d3 / 2, -big_l, -big_l - gap, f"d3 {num(d3)}", text)
    dim_v(prims, -big_l, 0, d1 / 2, d1 / 2 + gap, f"l1 {num(big_l)}", text)
    dim_v(prims, -h, 0, -d1 / 2, -d1 / 2 - gap, f"d5 {num(dims['d5'])}", text)
    side = (-d1 / 2 - gap * 1.8, -big_l - gap * 1.8, d1 / 2 + gap * 2.8, 2 * gap * 1.8)
    cx = side[2] + gap + d1 / 2
    cy = -big_l / 2
    prims += [Circle(cx, cy, d1 / 2), Circle(cx, cy, d2 / 2), Circle(cx, cy, dims["d5"] / 2, THIN)]
    _center_h(prims, cx - d1 / 2 - gap * 0.5, cx + d1 / 2 + gap * 0.5, cy)
    _center_v(prims, cx, cy - d1 / 2 - gap * 0.5, cy + d1 / 2 + gap * 0.5)
    end = (cx - d1 / 2 - gap * 0.6, cy - d1 / 2 - gap * 0.6, cx + d1 / 2 + gap * 0.6, cy + d1 / 2 + gap * 0.6)
    return _finish(prims, [side, end], (("Разрез по оси", "слева"), ("Вид с торца", "справа")))


SHAPES: dict[str, Shape] = {
    "coupling_rigid": Shape("coupling_rigid", "Муфта жёсткая зажимная (прорезь и зажимные винты)",
                            ("d1", "d2", "l1"), False, "", _rigid_check, _rigid_volume, _rigid_build,
                            volume_tol=SCREW_TOL),
    "coupling_jaw": Shape("coupling_jaw", "Муфта кулачковая зажимная (кулачки и звёздочка)",
                          ("d1", "d2", "d3", "l1", "hub"), False, "", _jaw_check, _jaw_volume, _jaw_build,
                            volume_tol=SCREW_TOL),
    "coupling_jaw_seats": Shape("coupling_jaw_seats", "Муфта кулачковая с посадками (кулачки и звёздочка)",
                                ("d1", "d2", "d3", "l1", "hub"), False, "", _jaw_check, _jaw_volume, _jaw_build,
                            volume_tol=SCREW_TOL),
    "coupling_oldham": Shape("coupling_oldham", "Муфта кулачково-дисковая (Олдхэма)",
                             ("d1", "d2", "d3", "d5", "l1"), False, "", _oldham_check, _oldham_volume,
                             _oldham_build),
}

DRAWERS: dict = {"coupling_rigid": draw_coupling_rigid, "coupling_jaw": draw_coupling_jaw,
                 "coupling_jaw_seats": draw_seated_jaw, "coupling_oldham": draw_coupling_oldham}

LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "coupling_rigid": [("d1", "наружный диаметр", "d1"), ("d2", "диаметр отверстия", "d2"), ("l1", "длина", "l1")],
    "coupling_jaw": [("d1", "наружный диаметр", "d1"), ("d2", "посадка сверху", "d2"),
                     ("d3", "посадка снизу", "d3"), ("l1", "длина", "l1"), ("hub", "длина ступицы", "hub")],
    "coupling_oldham": [("d1", "наружный диаметр", "d1"), ("d2", "посадка сверху", "d2"),
                        ("d3", "посадка снизу", "d3"), ("d5", "отверстие диска", "d5"), ("l1", "длина", "l1")],
}
LEGENDS["coupling_jaw_seats"] = LEGENDS["coupling_jaw"]
