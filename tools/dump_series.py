"""Печатает, какие длины и типоразмеры сейчас есть у каждого стандарта каталога комплектующих (таблица Markdown).

Нужен для задач по рядам длин и диаметров (docs/tasks/C01-full-length-series.md): видно, где диапазон `lmin`..`lmax`
или ряд `lengths` уже, чем в стандарте. Ничего не меняет.

    python tools/dump_series.py                 # все стандарты с длиной
    python tools/dump_series.py din-912 iso-7380-1
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "mods" / "components" / "data" / "standards"


def fmt(x) -> str:
    return "?" if x is None else f"{x:g}"


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(ROOT))
    from mkga.console import ensure_utf8_output
    ensure_utf8_output()
    wanted = set(argv)
    print("| id | форма | ряд длин (мин…макс, шт.) | типоразмер: lmin…lmax |")
    print("|---|---|---|---|")
    for path in sorted(DATA.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if wanted and data["id"] not in wanted:
            continue
        lengths = data.get("lengths")
        if not lengths:
            continue
        rows = "; ".join(f"{k}: {fmt(v.get('lmin'))}…{fmt(v.get('lmax'))}" for k, v in data["sizes"].items())
        print(f"| {data['id']} | {data['shape']} | {fmt(lengths[0])}…{fmt(lengths[-1])} ({len(lengths)}) | {rows} |")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
