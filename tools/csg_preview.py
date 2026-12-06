"""Предпросмотр и точный объём формы каталога без КОМПАС (только для разработки, нужны numpy и Pillow).

Форма строится на записи (`tests/csg_eval.py`), тело вычисляется как CSG по операциям. Инструмент рисует PNG
(два вида, раскраска по меткам `part.paint(...)`) и считает объём Монте-Карло на миллионах точек, чтобы сверить
формулу формы до живой проверки в КОМПАС. Живой тест это не заменяет: КОМПАС может построить операцию иначе.

    python tools/csg_preview.py <файл стандарта или id> [типоразмер] [--out файл.png] [--points 4000000]
    python tools/csg_preview.py --all-shapes fit_ --out-dir build/previews     # по одному типоразмеру каждой формы
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
MOD_DIR = ROOT / "mods" / "components"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(MOD_DIR))

from tests.csg_eval import AXES, PLANES, Body, record  # noqa: E402

COLORS = {
    "": (60, 62, 66), "body": (60, 62, 66), "white": (225, 225, 225), "ring": (30, 110, 230),
    "brass": (205, 165, 70), "metal": (170, 172, 178), "red": (210, 50, 40), "green": (40, 160, 70),
}


# --- векторные версии проверок ------------------------------------------------------------------------
def _sketch_contains(sk, u, v):
    inside = np.zeros(u.shape, dtype=bool)
    for cx, cy, r in sk.circles:
        inside ^= (u - cx) ** 2 + (v - cy) ** 2 <= r * r
    for loop in sk.loops:
        inn = np.zeros(u.shape, dtype=bool)
        n = len(loop)
        for i in range(n):
            x1, y1 = loop[i]
            x2, y2 = loop[(i + 1) % n]
            if y1 == y2:
                continue
            cross = (y1 > v) != (y2 > v)
            xi = x1 + (v - y1) * (x2 - x1) / (y2 - y1)
            inn ^= cross & (u < xi)
        inside ^= inn
    return inside


def _op_contains(op, x, y, z):
    eu, ev, n = PLANES[op.sketch.plane]
    if op.kind == "extrude":
        w = x * n[0] + y * n[1] + z * n[2]
        ok = (w >= op.lo) & (w <= op.hi)
        u = x * eu[0] + y * eu[1] + z * eu[2]
        v = x * ev[0] + y * ev[1] + z * ev[2]
        return ok & _sketch_contains(op.sketch, u, v)
    a = AXES[op.axis]
    axial = x * a[0] + y * a[1] + z * a[2]
    rho = np.sqrt(np.maximum((x - axial * a[0]) ** 2 + (y - axial * a[1]) ** 2 + (z - axial * a[2]) ** 2, 0.0))
    al = sum(p * q for p, q in zip(a, eu))
    be = sum(p * q for p, q in zip(a, ev))
    res = np.zeros(x.shape, dtype=bool)
    for sign in (1.0, -1.0):
        res |= _sketch_contains(op.sketch, axial * al - sign * rho * be, axial * be + sign * rho * al)
    return res


def inside_np(body: Body, x, y, z):
    state = np.zeros(x.shape, dtype=bool)
    for op in body.ops:
        hit = _op_contains(op, x, y, z)
        state = (state & ~hit) if op.cut else (state | hit)
    return state


def tag_np(body: Body, x, y, z):
    tags = np.full(x.shape, "", dtype=object)
    for op in body.ops:
        if not op.cut:
            tags[_op_contains(op, x, y, z)] = op.tag
    return tags


def volume_np(body: Body, n: int = 4_000_000, seed: int = 1) -> tuple[float, float]:
    """Объём и его стандартная ошибка."""
    lo, hi = body.bbox()
    rng = np.random.default_rng(seed)
    box = float(np.prod(np.array(hi) - np.array(lo)))
    hits = 0
    done = 0
    while done < n:
        m = min(1_000_000, n - done)
        pts = rng.uniform(lo, hi, size=(m, 3))
        hits += int(inside_np(body, pts[:, 0], pts[:, 1], pts[:, 2]).sum())
        done += m
    p = hits / n
    return box * p, box * math.sqrt(p * (1 - p) / n)


# --- рисование ----------------------------------------------------------------------------------------
def _view(body: Body, direction, up, size: int = 340):
    lo, hi = np.array(body.bbox()[0]), np.array(body.bbox()[1])
    center = (lo + hi) / 2.0
    radius = float(np.linalg.norm(hi - lo)) / 2.0 * 1.05
    d = np.array(direction, float)
    d /= np.linalg.norm(d)
    right = np.cross(d, np.array(up, float))
    right /= np.linalg.norm(right)
    upv = np.cross(right, d)
    s = np.linspace(-radius, radius, size)
    gx, gy = np.meshgrid(s, -s)
    origin = center[None, None, :] - d * radius + gx[..., None] * right + gy[..., None] * upv
    steps = 380
    step = 2 * radius / steps
    depth = np.full(gx.shape, np.nan)
    alive = np.ones(gx.shape, dtype=bool)
    for i in range(steps):
        if not alive.any():
            break
        p = origin[alive] + d * (i * step)
        hit = inside_np(body, p[:, 0], p[:, 1], p[:, 2])
        idx = np.argwhere(alive)[hit]
        depth[idx[:, 0], idx[:, 1]] = i * step
        alive[idx[:, 0], idx[:, 1]] = False
    # уточнение глубины делением отрезка пополам
    lo_d = np.where(np.isnan(depth), np.nan, depth - step)
    hi_d = depth.copy()
    mask = ~np.isnan(depth)
    for _ in range(8):
        mid = (lo_d + hi_d) / 2.0
        p = origin[mask] + d * mid[mask][:, None]
        hit = inside_np(body, p[:, 0], p[:, 1], p[:, 2])
        h = hi_d[mask]
        l_ = lo_d[mask]
        m = mid[mask]
        h[hit] = m[hit]
        l_[~hit] = m[~hit]
        hi_d[mask] = h
        lo_d[mask] = l_
    depth = hi_d
    pos = origin + d * np.nan_to_num(depth)[..., None]
    tags = np.full(gx.shape, "", dtype=object)
    probe = pos[mask] + d * (step * 0.3)
    tags[mask] = tag_np(body, probe[:, 0], probe[:, 1], probe[:, 2])
    # нормали по градиенту глубины
    dz = np.nan_to_num(depth, nan=np.nanmax(depth) if mask.any() else 0)
    gyy, gxx = np.gradient(dz, s[1] - s[0])
    normal = np.stack([-gxx, gyy, -np.ones_like(gxx)], axis=-1)
    normal /= np.linalg.norm(normal, axis=-1, keepdims=True)
    light = np.array([-0.45, 0.6, -0.65])
    light /= np.linalg.norm(light)
    shade = np.clip((normal * light).sum(-1), 0, 1) * 0.75 + 0.25
    edge = np.abs(np.gradient(dz)[0]) + np.abs(np.gradient(dz)[1]) > 6 * (s[1] - s[0])
    img = np.full(gx.shape + (3,), 255.0)
    for tag, color in COLORS.items():
        sel = mask & (tags == tag)
        img[sel] = np.array(color)[None, :] * shade[sel][:, None] + 25
    img[mask & edge] *= 0.55
    return Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))


def render(body: Body, title: str, out: Path) -> None:
    views = [_view(body, (-1, -0.8, -1.3), (0, 1, 0)), _view(body, (0.0, 0.0, -1.0), (0, 1, 0))]
    w = sum(v.width for v in views)
    canvas = Image.new("RGB", (w, views[0].height + 24), "white")
    x = 0
    for v in views:
        canvas.paste(v, (x, 24))
        x += v.width
    ImageDraw.Draw(canvas).text((6, 5), title, fill=(0, 0, 0))
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out)


def _load_standard(ref: str) -> dict:
    path = Path(ref)
    if not path.exists():
        path = MOD_DIR / "data" / "standards" / f"{ref}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv=None) -> int:
    from mkga_components import shapes
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("standard", nargs="?")
    ap.add_argument("size", nargs="?")
    ap.add_argument("--out")
    ap.add_argument("--out-dir", default="build/previews")
    ap.add_argument("--points", type=int, default=2_000_000)
    ap.add_argument("--all-shapes", metavar="PREFIX")
    ap.add_argument("--no-image", action="store_true")
    args = ap.parse_args(argv)
    jobs = []
    if args.all_shapes is not None:
        seen = set()
        for f in sorted((MOD_DIR / "data" / "standards").glob("*.json")):
            data = json.loads(f.read_text(encoding="utf-8"))
            sid = data.get("shape", "")
            if sid.startswith(args.all_shapes) and sid not in seen:
                seen.add(sid)
                jobs.append((data, next(iter(data["sizes"]))))
    else:
        data = _load_standard(args.standard)
        jobs.append((data, args.size or next(iter(data["sizes"]))))
    worst = 0.0
    for data, size in jobs:
        shape = shapes.SHAPES[data["shape"]]
        dims = data["sizes"][size]
        shape.check(dims, None)
        body = record(shape, dims)
        formula = shape.volume(dims, None)
        mc, err = volume_np(body, args.points)
        dev = (mc - formula) / formula
        worst = max(worst, abs(dev) / max(err / formula, 1e-12))
        print(f"{data['id']:42} {size:12} формула {formula:10.2f}  МК {mc:10.2f} ± {err:6.2f}  "
              f"{dev * 100:+.2f} %  ({abs(dev) * formula / err:.1f} σ)")
        if not args.no_image:
            out = Path(args.out) if args.out and len(jobs) == 1 else Path(args.out_dir) / f"{data['id']}.png"
            render(body, f"{data['id']} {size} ({data['shape']})", out)
    return 0 if worst < 5 else 1


if __name__ == "__main__":
    raise SystemExit(main())
