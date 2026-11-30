"""Проверка возможностей API КОМПАС, на которых строится ИИ-агент и контроль версий (docs/AI_AND_VERSIONS.md, п. 3).

Нужен ЗАПУЩЕННЫЙ КОМПАС (проверено на v25.0.5.0, 30.11.2026). Скрипт создаёт СВОЮ скрытую деталь (цилиндр R10 x 20 с
отверстием R3), читает из неё данные и закрывает её без сохранения. Ваши документы не затрагиваются. Что проверяется:

    python tools/probe_ai_api.py tree        # дерево построения: эскизы, операции, их параметры
    python tools/probe_ai_api.py bounds      # габариты тела (GetGabarit) и переменные детали
    python tools/probe_ai_api.py image       # картинка модели PNG/JPG без показа окна (API5)
    python tools/probe_ai_api.py summary     # сводка сохранённого файла целиком (как `python -m mkga inspect`)
    python tools/probe_ai_api.py all         # всё подряд (по умолчанию)

Это исследовательский скрипт: код чтения и картинки с задачи A03 живёт в ядре (`mkga.core.inspect3d`,
`mkga.core.api5`), здесь остаются только образец детали и наглядный вывод. Повседневная команда это
`python -m mkga inspect <файл.m3d> [--image out.png] [--json]`. Результаты и ограничения исследования:
docs/AI_AND_VERSIONS.md, раздел 3; проверка на версиях: docs/COMPATIBILITY.md.
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mkga.console import ensure_utf8_output  # noqa: E402
from mkga.core.inspect3d import read_bounds, read_tree, read_variables, render_image, summarize  # noqa: E402
from mkga.core.kompas import connect  # noqa: E402
from mkga.core.model3d import Part  # noqa: E402
from mkga.core.safe_io import BackupStore  # noqa: E402

MODES = ("tree", "bounds", "image", "summary", "all")


def build_sample(kompas) -> Part:
    """Цилиндр R10 x 20 со сквозным отверстием R3 в новой скрытой детали (владеем ею, поэтому можем закрыть)."""
    part = Part.new(kompas)
    with part.sketch("XOY") as sketch:
        sketch.circle(0, 0, 10)
    part.extrude(sketch, 20)
    with part.sketch("XOY") as hole:
        hole.circle(0, 0, 3)
    part.cut_extrude(hole, direction="both")
    part.verify_volume(math.pi * (10 ** 2 - 3 ** 2) * 20, 1e-6)
    return part


def save_sample(part: Part, folder: Path) -> Path:
    """Сохранить свою деталь в новую папку и закрыть документ.

    Запись идёт только через сессию отката `BackupStore` + `Part.save_as` (как в модах): прямой `doc.SaveAs`
    обходит снимок и запрещён (`python -m mkga check mods`). Папка откатов лежит во временной папке и удаляется
    вместе с ней.

    Закрывать обязательно: файл, открытый в КОМПАСе (даже скрыто), повторно скрыто не откроется, а картинку и сводку
    `mkga.core.inspect3d` читают именно с диска.
    """
    path = folder / "sample.m3d"
    store = BackupStore(folder / "backups", trash=lambda p: p.unlink())
    with store.begin("probe-ai-api", "сохранить образец") as session:
        part.save_as(session, path)
    part.close()
    return path


def probe_tree(top) -> None:
    print("\nДерево построения:")
    for item in read_tree(top):
        print("  ", item)


def probe_bounds(top) -> None:
    print("\nГабарит тела (мм), ожидается (-10, -10, 0, 10, 10, 20):", read_bounds(top))
    top.AddVariable("D_outer", 20.0, "Наружный диаметр")
    print("Переменные детали:", read_variables(top))


def probe_image(kompas, path: Path) -> None:
    print("\nКартинка без показа окна (API5, формат задаёт параметр, а не расширение):")
    for name in ("png", "jpg"):
        target = path.parent / f"sample.{name}"
        render_image(kompas, path, target, fmt=name)
        print(f"  {name}: {target.stat().st_size} байт, заголовок {target.read_bytes()[:4]!r}")


def probe_summary(kompas, path: Path) -> None:
    print("\nСводка сохранённого файла (`mkga.core.inspect3d.summarize`, схема 1):")
    print(json.dumps(summarize(kompas, path), ensure_ascii=False, indent=2))


def main(argv: list[str]) -> int:
    ensure_utf8_output()
    what = argv[0] if argv else "all"
    if what not in MODES:
        print(__doc__)
        return 2
    kompas = connect()
    print(f"КОМПАС {'.'.join(map(str, kompas.version))}")
    part = build_sample(kompas)
    try:
        if what in ("tree", "bounds", "all"):
            top = part.top
            if what in ("tree", "all"):
                probe_tree(top)
            if what in ("bounds", "all"):
                probe_bounds(top)
        if what in ("image", "summary", "all"):
            # Своя деталь во временной папке: файлы КОМПАС держит недолго (~$*), поэтому уборка не падает.
            with tempfile.TemporaryDirectory(prefix="mkga-probe-", ignore_cleanup_errors=True) as tmp:
                path = save_sample(part, Path(tmp))
                if what in ("image", "all"):
                    probe_image(kompas, path)
                if what in ("summary", "all"):
                    probe_summary(kompas, path)
    finally:
        part.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
