"""Значки модов в поставке (T09): рисуются растеризатором MKGA (без Pillow) и сохраняются PNG 256x256 в папки модов.

    python tools/gen_mod_icons.py            # перерисовать mods/<id>/icon.png
    python tools/gen_mod_icons.py --check    # только сверить: файлы совпадают с тем, что рисует скрипт
    python tools/gen_mod_icons.py --preview out.png   # лист для просмотра: 256, 64, 32 и 16 (увеличены) на светлом и тёмном

Стиль как у значка MKGA (`mkga/ui/icon.py`): скруглённый квадрат цвета мода и белый знак. Знаки крупные и простые,
чтобы читаться и в 16 пикселях; цвет фона с белым даёт контраст не меньше 4.5, поэтому значок одинаково виден на
светлой и тёмной панели задач.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mkga.ui import raster  # noqa: E402
from mkga.ui.mod_icon import polygon_sdf, polyline_sdf  # noqa: E402

SIZE = 256
WHITE = "#FFFFFF"


def _base(size: int, color: str) -> raster.Image:
    img = raster.Image(size, size)
    img.rrect(0, 0, size, size, size * 0.22, color)
    return img


def _pts(size: int, points):
    return [(x * size, y * size) for x, y in points]


def draw_components(size: int = SIZE) -> raster.Image:
    """«Каталог комплектующих»: болт с шестигранной головкой и резьбой (вид сбоку)."""
    color = "#0F7B6C"
    img = _base(size, color)
    s = size
    img.rrect(0.25 * s, 0.15 * s, 0.50 * s, 0.22 * s, 0.045 * s, WHITE)            # головка
    shank = [(0.385, 0.35), (0.615, 0.35), (0.615, 0.78), (0.565, 0.85), (0.435, 0.85), (0.385, 0.78)]
    img.fill_sdf(polygon_sdf(_pts(s, shank)), WHITE)                               # стержень с фаской
    for x in (0.415, 0.585):                                                        # грани шестигранника
        img.fill_sdf(polyline_sdf(_pts(s, [(x, 0.175), (x, 0.345)]), 0.035 * s), color)
    for i in range(4):                                                              # витки резьбы
        y = 0.48 + 0.085 * i
        img.fill_sdf(polyline_sdf(_pts(s, [(0.36, y + 0.035), (0.64, y - 0.035)]), 0.026 * s), color)
    return img


def _bezier(p0, p1, p2, p3, steps: int = 24):
    out = []
    for i in range(steps + 1):
        t = i / steps
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t ** 2, t ** 3
        out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return out


def draw_versions(size: int = SIZE) -> raster.Image:
    """GitCAD (мод `versions`): ветка версий, три фиксации и ответвление."""
    color = "#C2410C"
    img = _base(size, color)
    s = size
    a, b, c = (0.34, 0.24), (0.34, 0.76), (0.67, 0.34)
    stroke = 0.085 * s
    img.fill_sdf(polyline_sdf(_pts(s, [a, b]), stroke), WHITE)
    img.fill_sdf(polyline_sdf(_pts(s, _bezier(c, (0.67, 0.56), (0.40, 0.54), (0.34, 0.70))), stroke), WHITE)
    for x, y in (a, b, c):
        img.circle(x * s, y * s, 0.115 * s, WHITE)
        img.circle(x * s, y * s, 0.055 * s, color)
    return img


def draw_agent(size: int = SIZE) -> raster.Image:
    """«ИИ-агент»: облачко чата с тремя точками."""
    color = "#6D28D9"
    img = _base(size, color)
    s = size
    img.rrect(0.16 * s, 0.21 * s, 0.68 * s, 0.47 * s, 0.14 * s, WHITE)
    img.fill_sdf(polygon_sdf(_pts(s, [(0.29, 0.6), (0.47, 0.6), (0.25, 0.83)])), WHITE)
    for x in (0.33, 0.5, 0.67):
        img.circle(x * s, 0.445 * s, 0.058 * s, color)
    return img


def draw_bom(size: int = SIZE) -> raster.Image:
    """«Ведомость и раскрой»: хлыст, разрезанный на куски разной длины, над строками ведомости."""
    color = "#1D4ED8"
    img = _base(size, color)
    s = size
    x = 0.16
    for width in (0.30, 0.20, 0.14):                                                # куски хлыста с пропилами
        img.rrect(x * s, 0.22 * s, width * s, 0.14 * s, 0.03 * s, WHITE)
        x += width + 0.035
    for i, width in enumerate((0.68, 0.56, 0.62)):                                  # строки ведомости
        img.rrect(0.16 * s, (0.50 + 0.11 * i) * s, width * s, 0.055 * s, 0.027 * s, WHITE)
    return img


ICONS = {"components": draw_components, "versions": draw_versions, "agent": draw_agent, "bom": draw_bom}


def icon_path(mod_id: str) -> Path:
    return ROOT / "mods" / mod_id / "icon.png"


def preview(out: Path) -> Path:
    """Лист для глаз (нужен Pillow): каждый значок 256, 64, 32, 16 и он же 32 и 16, увеличенные в 4 раза, на светлом и
    тёмном фоне, как в панели задач."""
    import io

    from PIL import Image

    from mkga.ui import mod_icon
    rows = [(mod_id, icon_path(mod_id).read_bytes()) for mod_id in ICONS]
    rows.append(("hub", None))
    cell = 270
    sheet = Image.new("RGBA", (cell * 6, cell * len(rows) * 2), (0, 0, 0, 0))
    for r, (mod_id, data) in enumerate(rows):
        choice = (mod_icon.IconChoice(mod_icon.FILE, mod_id, data=data) if data
                  else mod_icon.IconChoice(mod_icon.MKGA, mod_id))
        for half, bg in enumerate(((243, 243, 243, 255), (32, 32, 32, 255))):
            y = (2 * r + half) * cell
            sheet.paste(Image.new("RGBA", (cell * 6, cell), bg), (0, y))
            x = 7
            for size, zoom in ((256, 1), (64, 1), (32, 1), (16, 1), (32, 4), (16, 8)):
                im = Image.open(io.BytesIO(mod_icon.png_bytes(choice, size))).convert("RGBA")
                if zoom > 1:
                    im = im.resize((size * zoom, size * zoom), Image.NEAREST)
                sheet.alpha_composite(im, (x, y + 7))
                x += max(im.width, 40) + 7
    sheet.save(out)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="только сверить файлы с рисунком скрипта")
    ap.add_argument("--preview", type=Path, help="сохранить лист для просмотра (нужен Pillow)")
    args = ap.parse_args(argv)
    if args.preview:
        print(preview(args.preview))
        return 0
    bad = 0
    for mod_id, draw in ICONS.items():
        data = draw(SIZE).to_png()
        path = icon_path(mod_id)
        if args.check:
            same = path.is_file() and path.read_bytes() == data
            print(f"{'OK ' if same else 'ОТЛИЧАЕТСЯ'} {path.relative_to(ROOT)}")
            bad += not same
        else:
            path.write_bytes(data)
            print(f"{path.relative_to(ROOT)}: {len(data)} байт")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
