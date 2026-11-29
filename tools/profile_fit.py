"""Подгонка таблицы сечения профиля (форма `tslot_profile`) по файлу STEP производителя: КОМПАС не нужен.

Инструмент для РАЗРАБОТЧИКА каталога. Читает торцевую грань экструзии из STEP (текстовый формат), находит внешний контур и
внутренние полости, приводит сечение к системе координат формы (центр в начале координат, длинная сторона по Y) и печатает:

  * `dump`: размеры паза (отрезки у верхнего паза): по ним вручную заполняется шаблон серии (слот, скругления, канавки);
  * `fit`:  строка таблицы (`nx`, `ny`, явные полости v1..vn) для заданного шаблона серии и сравнение площади и моментов
            инерции шаблона с настоящим сечением.

Файлы STEP производителя в проект НЕ входят: скачивайте их сами со страницы товара (соблюдайте условия сайта) и указывайте путь.
В таблицу попадают только числа (размеры), геометрия строится кодом формы.

    python tools/profile_fit.py dump 222X.step --p 20
    python tools/profile_fit.py fit  224X.step --series 20
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "mods" / "components"))
from mkga_components import profile_section as ps  # noqa: E402

# Шаблоны серий (слот, наружный угол, центральный и угловые каналы одной ячейки). Значения прочитаны `dump` по
# квадратному сечению серии и подобраны так, чтобы площадь сечения совпала с настоящей (см. docs/tasks).
SERIES: dict[str, dict] = {}
_series_file = Path(__file__).with_name("profile_series.json")
if _series_file.is_file():
    SERIES = json.loads(_series_file.read_text(encoding="utf-8"))


# --- разбор STEP --------------------------------------------------------------------------------------------
def _floats(s: str) -> list[float]:
    return [float(x) for x in re.findall(r"-?\d+\.?\d*(?:[eE][-+]?\d+)?", s)]


def _refs(s: str) -> list[int]:
    return [int(x) for x in re.findall(r"#(\d+)", s)]


def read_loops(path: Path) -> list[list[tuple]]:
    """Контуры торцевой грани (плоская грань с наибольшим числом рёбер) в её собственных 2D-координатах:
    список контуров, каждый список примитивов ("L", p0, p1) | ("A", p0, p1, c, r, ccw)."""
    text = Path(path).read_text(encoding="latin-1")
    ents = {int(m.group(1)): (m.group(2), m.group(3))
            for m in re.finditer(r"#(\d+)\s*=\s*([A-Z0-9_]+)\s*\((.*?)\)\s*;", text, re.S)}

    def point(i):
        return tuple(_floats(ents[i][1][ents[i][1].index("(") + 1:]))

    def direction(i):
        return tuple(_floats(ents[i][1][ents[i][1].index("(") + 1:]))

    def axis(i):
        """(начало, ось Z, ось X) размещения AXIS2_PLACEMENT_3D."""
        r = _refs(ents[i][1])
        loc = point(r[0])
        zd = direction(r[1]) if len(r) > 1 else (0.0, 0.0, 1.0)
        xd = direction(r[2]) if len(r) > 2 else None
        if xd is None:
            xd = (1.0, 0.0, 0.0) if abs(zd[0]) < 0.9 else (0.0, 1.0, 0.0)
        return loc, zd, xd

    best = None
    for fid, (t, a) in ents.items():
        if t != "ADVANCED_FACE":
            continue
        r = _refs(a)
        st, sa = ents[r[-1]]
        if st != "PLANE":
            continue
        edges = sum(len(_refs(ents[_refs(ents[b][1])[0]][1])) for b in r[:-1])
        if best is None or edges > best[0]:
            best = (edges, r[:-1], axis(_refs(sa)[0]))
    if best is None:
        raise SystemExit("в файле нет плоской грани")
    _, bounds, (origin, n, xd) = best
    nn = math.sqrt(sum(c * c for c in n))
    n = tuple(c / nn for c in n)
    # ортонормированный базис грани: ex вдоль xd (без составляющей по n), ey = n x ex
    dot = sum(a * b for a, b in zip(xd, n))
    ex = tuple(a - dot * b for a, b in zip(xd, n))
    ln = math.sqrt(sum(c * c for c in ex))
    ex = tuple(c / ln for c in ex)
    ey = (n[1] * ex[2] - n[2] * ex[1], n[2] * ex[0] - n[0] * ex[2], n[0] * ex[1] - n[1] * ex[0])

    def to2d(pt):
        v = tuple(a - b for a, b in zip(pt, origin))
        return (sum(a * b for a, b in zip(v, ex)), sum(a * b for a, b in zip(v, ey)))

    loops = []
    for b in bounds:
        loop_id = _refs(ents[b][1])[0]
        prims = []
        for oe in _refs(ents[loop_id][1]):
            oa = ents[oe][1]
            orient = oa.strip().endswith(".T.")
            ea = ents[_refs(oa)[0]][1]
            r = _refs(ea)
            same = ".T." in ea.split(",")[-1]
            p1, p2 = point(_refs(ents[r[0]][1])[0]), point(_refs(ents[r[1]][1])[0])
            a1, a2 = (p1, p2) if orient else (p2, p1)
            ct, ca = ents.get(r[2], ("UNKNOWN", ""))          # B-сплайны и прочие кривые: заменяются хордой между концами
            if ct == "LINE" or ct not in ("CIRCLE",):
                prims.append(("L", to2d(a1), to2d(a2)))
            elif ct == "CIRCLE":
                loc, zd, _xd = axis(_refs(ca)[0])
                rad = _floats(ca[ca.rindex(",") + 1:])[-1]
                ccw_axis = same if orient else not same
                aligned = sum(a * b for a, b in zip(zd, n)) > 0
                ccw = ccw_axis if aligned else not ccw_axis
                prims.append(("A", to2d(a1), to2d(a2), to2d(loc), rad, ccw))
        loops.append(prims)
    return loops


def sample(loop: list[tuple], per_arc: int = 90) -> list[tuple[float, float]]:
    pts = []
    for pr in loop:
        if pr[0] == "L":
            pts.append(pr[1])
            continue
        _, p0, p1, c, r, ccw = pr
        s = math.atan2(p0[1] - c[1], p0[0] - c[0])
        e = math.atan2(p1[1] - c[1], p1[0] - c[0])
        sw = (e - s) % (2 * math.pi) if ccw else -((s - e) % (2 * math.pi))
        if math.hypot(p0[0] - p1[0], p0[1] - p1[1]) < 1e-9:
            sw = 2 * math.pi if ccw else -2 * math.pi
        n = max(8, int(abs(sw) / (math.pi / per_arc * 2)))
        pts += [(c[0] + r * math.cos(s + sw * k / n), c[1] + r * math.sin(s + sw * k / n)) for k in range(n)]
    return pts


def moments(pts):
    return ps._poly_moments(pts)


class Section2D:
    """Сечение из STEP в системе координат формы: центр bbox в нуле, длинная сторона по Y."""

    def __init__(self, loops):
        pts_all = [sample(l) for l in loops]
        areas = [abs(moments(p)[0]) for p in pts_all]
        order = sorted(range(len(loops)), key=lambda i: -areas[i])
        outer = pts_all[order[0]]
        xs, ys = [p[0] for p in outer], [p[1] for p in outer]
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        self.rotated = (max(xs) - min(xs)) > (max(ys) - min(ys)) + 1e-6

        def tr(p):
            x, y = p[0] - cx, p[1] - cy
            return (-y, x) if self.rotated else (x, y)

        self.loops = [[tr(p) for p in pts_all[i]] for i in order]
        self.prims_outer = loops[order[0]]
        self._tr = tr
        self.width = (max(ys) - min(ys)) if self.rotated else (max(xs) - min(xs))
        self.height = (max(xs) - min(xs)) if self.rotated else (max(ys) - min(ys))

    def voids(self):
        """[(area, cx, cy, w, h)] для внутренних полостей."""
        out = []
        for pts in self.loops[1:]:
            a, sx, sy, _, _ = moments(pts)
            sign = 1 if a > 0 else -1
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            out.append((abs(a), sx * sign / abs(a), sy * sign / abs(a), max(xs) - min(xs), max(ys) - min(ys)))
        return out

    def void_polygons(self, eps: float = 0.15, area_scale: float = 1.0):
        """Контуры полостей, упрощённые до многоугольников (допуск eps мм), площадь подогнана под настоящую (умноженную на area_scale)."""
        out = []
        for pts in self.loops[1:]:
            real = abs(moments(pts)[0])
            poly = rdp_closed(pts, eps)
            signed, sx, sy, _, _ = moments(poly)
            a = abs(signed)
            sgn = 1 if signed > 0 else -1
            cx, cy = sx * sgn / a, sy * sgn / a
            k = math.sqrt(real * area_scale / a)           # подгон площади масштабом от центра тяжести
            out.append([(round(cx + (x - cx) * k, 3), round(cy + (y - cy) * k, 3)) for x, y in poly])
        return out

    def properties(self):
        """(площадь, Ix, Iy) настоящего сечения, мм2 и мм4 относительно центра тяжести."""
        parts = []
        for k, pts in enumerate(self.loops):
            a = moments(pts)[0]
            want = k == 0
            parts.append(pts if (a > 0) == want else pts[::-1])
        A = Cx = Cy = Ixx = Iyy = 0.0
        for pts in parts:
            a, sx, sy, jx, jy = moments(pts)
            A, Cx, Cy, Ixx, Iyy = A + a, Cx + sx, Cy + sy, Ixx + jx, Iyy + jy
        xc, yc = Cx / A, Cy / A
        return A, Ixx - A * yc * yc, Iyy - A * xc * xc

    def top_slot_lines(self, p: float):
        """Отрезки внешнего контура у верхнего паза (x >= 0), в системе формы: для ручного заполнения шаблона серии."""
        out = []
        hy = self.height / 2
        for pr in self.prims_outer:
            pts = [self._tr(q) for q in (pr[1], pr[2])]
            if all(q[0] >= -1e-6 and q[0] <= p / 2 + 0.5 and q[1] >= hy - p / 2 for q in pts):
                if pr[0] == "L":
                    out.append(("L", pts[0], pts[1]))
                else:
                    out.append(("A", pts[0], pts[1], self._tr(pr[3]), pr[4]))
        return out


# --- упрощение контура ---------------------------------------------------------------------------------------
def _rdp(points, eps):
    if len(points) < 3:
        return list(points)
    (x1, y1), (x2, y2) = points[0], points[-1]
    dx, dy = x2 - x1, y2 - y1
    norm = math.hypot(dx, dy) or 1e-12
    best, idx = 0.0, 0
    for i in range(1, len(points) - 1):
        d = abs(dy * points[i][0] - dx * points[i][1] + x2 * y1 - y2 * x1) / norm
        if d > best:
            best, idx = d, i
    if best <= eps:
        return [points[0], points[-1]]
    return _rdp(points[: idx + 1], eps)[:-1] + _rdp(points[idx:], eps)


def rdp_closed(points, eps):
    """Упрощение замкнутого контура (Дуглас-Пекер): разрез по самой удалённой от первой точке."""
    n = len(points)
    far = max(range(n), key=lambda i: math.hypot(points[i][0] - points[0][0], points[i][1] - points[0][1]))
    a = _rdp(points[: far + 1], eps)
    b = _rdp(points[far:] + points[:1], eps)
    return a[:-1] + b[:-1]


# --- подгонка ----------------------------------------------------------------------------------------------
def fit_void(a: float, cx: float, cy: float, w: float, h: float) -> dict:
    """Полость как скруглённый прямоугольник: габарит w x h по bbox, радиус подбирается под площадь."""
    r = 0.0
    if w * h - a > 1e-6:
        r = math.sqrt((w * h - a) / (4 - math.pi))
    m = min(w, h) / 2
    if r > m:                                     # получается «таблетка» или круг: подгоняем длинную сторону под площадь
        r = m
        if abs(w - h) < 1e-6 or a <= math.pi * m * m:
            d = 2 * math.sqrt(a / math.pi)
            w = h = d
            r = d / 2
        elif w >= h:
            w = (a - math.pi * r * r) / (2 * r) + 2 * r
        else:
            h = (a - math.pi * r * r) / (2 * r) + 2 * r
    return {"x": round(cx, 3), "y": round(cy, 3), "w": round(w, 3), "h": round(h, 3), "r": round(r, 3)}


def detect_mask(sec: "Section2D", p: float, sw: float) -> int:
    """Стороны с пазами (бит 1 нижняя, 2 правая, 4 верхняя, 8 левая): у паза грань лежит у линии стороны по обе стороны от оси."""
    hx, hy = sec.width / 2, sec.height / 2
    pts = sec.loops[0]
    mask = 0
    for k in range(4):
        near_neg = near_pos = False
        for x, y in pts:
            if k == 0:
                u, dist = x, abs(y + hy)
            elif k == 1:
                u, dist = y, abs(x - hx)
            elif k == 2:
                u, dist = -x, abs(y - hy)
            else:
                u, dist = -y, abs(x + hx)
            if dist < 0.3 and sw / 2 + 0.3 < abs(u) < p / 2:
                near_neg |= u < 0
                near_pos |= u > 0
        if near_neg and near_pos:
            mask |= 1 << k
    return mask


def fit_special(sec: "Section2D", tpl: dict, p: float, mask: int, cut: str) -> dict:
    """Профиль с пазами на двух соседних сторонах (R: дуга, T: фаска): все полости явно многоугольниками."""
    row = {k: v for k, v in tpl.items() if not k.startswith(("core_", "lobe_", "ch_", "web_"))}
    row.update(nx=1, ny=1, sm=mask, cut_kind=2 if cut == "arc" else 1)
    if cut == "chamfer":
        # катет фаски: сторона минус отрезок грани, оставшийся у конца стороны без паза
        hx, hy = sec.width / 2, sec.height / 2
        slotted = [bool(mask >> k & 1) for k in range(4)]
        a = next(k for k in range(4) if slotted[k] and slotted[(k + 1) % 4])
        k = (a + 2) % 4                                          # первая сторона без пазов
        pts = sec.loops[0]
        legs = []
        for x, y in pts:
            on = {0: abs(y + hy), 1: abs(x - hx), 2: abs(y - hy), 3: abs(x + hx)}[k] < 0.3
            if on:
                legs.append({0: x + hx, 1: y + hy, 2: hx - x, 3: hy - y}[k])   # расстояние от начала стороны вдоль неё (против часовой)
        leg = max(legs) if legs else 0.0
        row["cut_c"] = round(p - leg, 3)
    for n, poly in enumerate(sec.void_polygons(), 1):
        row[f"v{n}_np"] = len(poly)
        for i, (x, y) in enumerate(poly, 1):
            row[f"v{n}_p{i}x"], row[f"v{n}_p{i}y"] = x, y
    return row


def fit(path: Path, series: str, p: float | None = None, cut: str | None = None) -> dict:
    tpl = dict(SERIES[series])
    p = p or tpl["p"]
    sec = Section2D(read_loops(path))
    mask = detect_mask(sec, p, tpl["sw"]) if abs(sec.width - sec.height) < 0.5 else 15
    if mask != 15 and cut:
        row = fit_special(sec, tpl, p, mask, cut)
        mine = ps.section(row)
        A, Ix, Iy = sec.properties()
        if abs(mine.area() / A - 1) > 0.004:
            v_real = sum(v[0] for v in sec.voids())
            k = (abs(ps.path_area(mine.outer)) - A) / v_real if v_real > 0 else 1.0
            if 0.6 < k < 1.4:
                row2 = {kk: vv for kk, vv in row.items() if not (kk[:1] == "v" and kk[1:2].isdigit())}
                for n, poly in enumerate(sec.void_polygons(area_scale=k), 1):
                    row2[f"v{n}_np"] = len(poly)
                    for i, (x, y) in enumerate(poly, 1):
                        row2[f"v{n}_p{i}x"], row2[f"v{n}_p{i}y"] = x, y
                trial = ps.section(row2)
                if not ps.void_conflicts(trial):
                    row, mine = row2, trial
        mix, miy = mine.inertia()
        diag = {"размер": f"{sec.width:.1f}x{sec.height:.1f}", "повёрнуто": sec.rotated, "ячеек": "1x1", "маска пазов": mask,
                "срез": cut, "cut_c": row.get("cut_c"), "явных полостей": len(sec.voids()),
                "площадь STEP": round(A, 3), "площадь шаблона": round(mine.area(), 3),
                "отличие площади %": round(100 * (mine.area() / A - 1), 2),
                "Ix STEP": round(Ix), "Ix шаблона": round(mix), "Iy STEP": round(Iy), "Iy шаблона": round(miy)}
        return {"row": row, "diag": diag, "sec": sec}
    nx, ny = round(sec.width / p), round(sec.height / p)
    row = dict(tpl, nx=nx, ny=ny)
    for k in [k for k in row if k.startswith("v") and k[1:2].isdigit()]:
        del row[k]
    for k in ("web_w", "web_t", "web_r"):
        row.pop(k, None)
    w, h = nx * p, ny * p
    cells = [((i + 0.5) * p - w / 2, (j + 0.5) * p - h / 2) for i in range(nx) for j in range(ny)]
    core_area = ps.void_area(ps.section(dict(tpl, nx=1, ny=1)).voids[0]) if tpl.get("core_d") or tpl.get("core_w") else 0.0
    ch_off = tpl.get("ch_off")
    ch_area = None
    if tpl.get("ch_w"):
        ch_area = ps.void_area(ps.rounded_rect(0, 0, tpl["ch_w"], tpl.get("ch_h", tpl["ch_w"]), tpl.get("ch_r", 0)))
    corners = [(sx * (w / 2 - ch_off), sy * (h / 2 - ch_off)) for sx in (-1, 1) for sy in (-1, 1)] if ch_off else []
    cores_found, chans_found, extra = set(), set(), []
    for (a, cx, cy, vw, vh) in sec.voids():
        hit = None
        if core_area and abs(a / core_area - 1) < 0.05:
            for k, c in enumerate(cells):
                if math.hypot(c[0] - cx, c[1] - cy) < 1.0:
                    hit = ("core", k)
        if hit is None and ch_area and abs(a / ch_area - 1) < 0.05:
            for k, c in enumerate(corners):
                if math.hypot(c[0] - cx, c[1] - cy) < 1.0:
                    hit = ("ch", k)
        if hit and hit[0] == "core":
            cores_found.add(hit[1])
        elif hit:
            chans_found.add(hit[1])
        else:
            extra.append(fit_void(a, cx, cy, vw, vh))
    if len(cores_found) != len(cells):             # не во всех ячейках есть типовой канал: описываем все полости явно
        row.pop("core_d", None), row.pop("core_w", None), row.pop("core_h", None), row.pop("core_r", None)
        row.pop("lobe_r", None), row.pop("lobe_d", None)
        for (a, cx, cy, vw, vh) in sec.voids():
            if core_area and abs(a / core_area - 1) < 0.05 and any(math.hypot(c[0] - cx, c[1] - cy) < 1.0 for c in cells):
                extra.append(fit_void(a, cx, cy, vw, vh))
    if len(chans_found) != len(corners) and corners:
        for k in ("ch_off", "ch_w", "ch_h", "ch_r"):
            row.pop(k, None)
        for (a, cx, cy, vw, vh) in sec.voids():
            if ch_area and abs(a / ch_area - 1) < 0.05 and any(math.hypot(c[0] - cx, c[1] - cy) < 1.0 for c in corners):
                extra.append(fit_void(a, cx, cy, vw, vh))
    for n, v in enumerate(extra, 1):
        for k, val in v.items():
            row[f"v{n}_{k}"] = val
    mine = ps.section(row)
    if ps.void_conflicts(mine):                    # простые фигуры наезжают на паз или друг на друга: полости многоугольниками
        row = {k: v for k, v in row.items()
               if not (k.startswith(("core_", "lobe_", "ch_", "web_")) or (k[:1] == "v" and k[1:2].isdigit()))}
        for n, poly in enumerate(sec.void_polygons(), 1):
            row[f"v{n}_np"] = len(poly)
            for i, (x, y) in enumerate(poly, 1):
                row[f"v{n}_p{i}x"], row[f"v{n}_p{i}y"] = x, y
        extra = sec.voids()
        mine = ps.section(row)
    A, Ix, Iy = sec.properties()
    if abs(mine.area() / A - 1) > 0.004:           # паз или стенки чуть другие: подгоняем площадь размером полостей (масса важнее)
        v_real = sum(v[0] for v in sec.voids())
        target = abs(ps.path_area(mine.outer)) - A
        k = target / v_real if v_real > 0 else 1.0
        if 0.6 < k < 1.4:
            row2 = {kk: vv for kk, vv in row.items()
                    if not (kk.startswith(("core_", "lobe_", "ch_", "web_")) or (kk[:1] == "v" and kk[1:2].isdigit()))}
            for n, poly in enumerate(sec.void_polygons(area_scale=k), 1):
                row2[f"v{n}_np"] = len(poly)
                for i, (x, y) in enumerate(poly, 1):
                    row2[f"v{n}_p{i}x"], row2[f"v{n}_p{i}y"] = x, y
            trial = ps.section(row2)
            if not ps.void_conflicts(trial):
                row, mine = row2, trial
    mix, miy = mine.inertia()
    diag = {"размер": f"{w:g}x{h:g}", "повёрнуто": sec.rotated, "ячеек": f"{nx}x{ny}", "явных полостей": len(extra),
            "площадь STEP": round(A, 3), "площадь шаблона": round(mine.area(), 3),
            "отличие площади %": round(100 * (mine.area() / A - 1), 2),
            "Ix STEP": round(Ix), "Ix шаблона": round(mix), "Iy STEP": round(Iy), "Iy шаблона": round(miy)}
    return {"row": row, "diag": diag, "sec": sec}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dump", help="отрезки у верхнего паза для заполнения шаблона серии")
    d.add_argument("step", type=Path)
    d.add_argument("--p", type=float, required=True, help="шаг пазов (серия)")
    f = sub.add_parser("fit", help="строка таблицы и сравнение с настоящим сечением")
    f.add_argument("step", type=Path)
    f.add_argument("--series", required=True)
    f.add_argument("--p", type=float)
    f.add_argument("--cut", choices=("arc", "chamfer"), help="профиль с пазами на двух сторонах: R (arc) или T (chamfer)")
    args = ap.parse_args(argv)
    if args.cmd == "dump":
        sec = Section2D(read_loops(args.step))
        print(f"габарит {sec.width:.3f} x {sec.height:.3f}; полостей {len(sec.voids())}")
        for a, cx, cy, vw, vh in sec.voids():
            print(f"  полость площадь {a:.3f} центр ({cx:.2f}, {cy:.2f}) габарит {vw:.2f} x {vh:.2f}")
        print("отрезки у верхнего паза (x >= 0, система формы):")
        for pr in sec.top_slot_lines(args.p):
            if pr[0] == "L":
                print("  L", tuple(round(v, 3) for v in pr[1]), "->", tuple(round(v, 3) for v in pr[2]))
            else:
                print("  A", tuple(round(v, 3) for v in pr[1]), "->", tuple(round(v, 3) for v in pr[2]),
                      "центр", tuple(round(v, 3) for v in pr[3]), "R", round(pr[4], 3))
        return 0
    res = fit(args.step, args.series, args.p, args.cut)
    print(json.dumps(res["diag"], ensure_ascii=False, indent=1))
    print(json.dumps(res["row"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
