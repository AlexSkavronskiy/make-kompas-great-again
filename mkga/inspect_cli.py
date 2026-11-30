"""Команда `python -m mkga inspect <файл.m3d>`: сводка сохранённой детали и её картинка (задача A03).

Документ открывается скрыто и только на чтение, файл пользователя не меняется: читаются масса, объём,
габарит, свойства, переменные и дерево построения; по `--image` сохраняется изометрия в PNG или JPG без
показа окна. Число открытых документов и активный документ пользователя остаются прежними.

    python -m mkga inspect Деталь.m3d
    python -m mkga inspect Деталь.m3d --json
    python -m mkga inspect Деталь.m3d --image Деталь.png
    python -m mkga inspect Деталь.m3d --image /tmp/д.jpg

Сводка печатается по схеме `schema: 1` из `mkga.core.inspect3d`: `file`, `kompas_version`, `mass_g`,
`volume_mm3`, `bbox_mm`, `props`, `variables`, `tree`. С `--json` в stdout идёт только JSON.

Формат картинки выбирается расширением файла: `.png`, `.jpg` или `.jpeg`. Другие расширения отвергаются
(BMP не поддерживается). Картинку пишет КОМПАС, поэтому путь берётся под защиту сессии отката ДО записи:
существующий файл попадёт в снимок, `python -m mkga undo <id>` его вернёт, а при ошибке (в том числе внутри
КОМПАСа) сессия откатывается сама. Документы пользователя команда не закрывает (docs/PRINCIPLES.md, п. 1).

Модуль отдельный, чтобы не трогать `mkga/__main__.py` при параллельной работе: команда подключается
одной строкой `inspect_cli.register(sub)` в `build_parser`, а разбор аргументов и запуск лежат здесь.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core.api5 import RASTER_FORMATS, render_image
from .core.kompas import KompasError
from .core.safe_io import BackupStore, SafeIOError

#: Имя команды в `python -m mkga <команда>`.
COMMAND = "inspect"

#: Версия схемы сводки, которую понимает команда (`mkga.core.inspect3d`, docs/tasks/A03).
SUMMARY_SCHEMA = 1

#: Поля элемента дерева по схеме сводки: вид элемента -> ключи, которые печатаются для человека.
_TREE_KEYS = {
    "sketch": ("plane",),
    "extrusion": ("sketch", "direction", "end_type", "depth_normal", "depth_reverse", "result"),
    "rotated": ("sketch", "axis", "direction", "angle", "result"),
}


def register(subparsers) -> argparse.ArgumentParser:
    """Добавить команду `inspect` в argparse (вызывается из `mkga.__main__.build_parser`).

    Соглашения те же, что у остальных команд: русские подсказки, результат в stdout, ошибки в stderr.
    `sub.set_defaults(func=run)` позволяет вызывать команду и через `args.func(args)`. Фейковый КОМПАС
    здесь не предлагается: сводка читается из сохранённого файла, и в отдельном процессе у фейка нет
    построения этой детали (для проверки без КОМПАСа есть тесты на `mkga.core.fake`).
    """
    s = subparsers.add_parser(
        COMMAND,
        help="сводка сохранённой детали и картинка (документ открывается скрыто, только чтение)")
    s.add_argument("path", type=Path, help="файл детали, например Деталь.m3d")
    s.add_argument("--image", type=Path, metavar="ФАЙЛ",
                   help="сохранить картинку в этот файл: расширение .png, .jpg или .jpeg")
    s.add_argument("--json", action="store_true", help="сводка в JSON (схема 1: для ИИ и инструментов)")
    s.set_defaults(func=run)
    return s


def _fmt_number(value, digits: int = 3) -> str:
    try:
        return f"{float(value):.{digits}f}".rstrip("0").rstrip(".") or "0"
    except (TypeError, ValueError):
        return "—"


def _print_props(props: dict) -> None:
    """Свойства из `props` схемы: наименование, обозначение, материал, плотность, раздел спецификации."""
    lines = []
    for key, label in (("title", "наименование"), ("marking", "обозначение")):
        value = props.get(key)
        if value not in (None, ""):
            lines.append(f"{label}: {value}")
    material = props.get("material")
    density = props.get("density_g_cm3")
    if material:
        lines.append(f"материал: {material}" + (f" ({_fmt_number(density)} г/см³)" if density else ""))
    section = props.get("spec_section")
    if section not in (None, ""):
        lines.append(f"раздел спецификации: {section}")
    if lines:
        print("Свойства: " + "; ".join(lines))


def _tree_line(item: dict) -> str:
    """Строка элемента дерева: только ключи, которые есть в схеме для этого вида."""
    kind = item.get("kind", "other")
    parts = []
    for key in _TREE_KEYS.get(kind, ()):
        value = item.get(key)
        if value in (None, ""):
            continue
        if isinstance(value, dict):          # ссылка на элемент дерева: печатаем его имя
            value = value.get("name")
            if not value:
                continue
        parts.append(f"{key}={value if isinstance(value, str) else _fmt_number(value)}")
    name = item.get("name", "?")
    return f"  {name:28} {kind}" + (f": {', '.join(parts)}" if parts else "")


def _print_summary(summary: dict) -> None:
    """Сводка для человека: поля схемы `schema: 1`, те же значения, что в JSON."""
    version = summary.get("kompas_version") or []
    print(f"Файл: {summary.get('file', '—')}")
    print("КОМПАС: " + (".".join(str(v) for v in version) if version else "версия не определена"))
    print(f"Масса: {_fmt_number(summary.get('mass_g'))} г, "
          f"объём: {_fmt_number(summary.get('volume_mm3'))} мм³")
    bbox = summary.get("bbox_mm")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 6:
        print("Габарит: " + " ".join(_fmt_number(v) for v in bbox) + " мм (x1 y1 z1 x2 y2 z2)")
    else:
        print("Габарит: не прочитан")
    _print_props(summary.get("props") or {})

    variables = summary.get("variables") or []
    if variables:
        print("Переменные:")
        for v in variables:
            note = f"  # {v['note']}" if v.get("note") else ""
            print(f"  {v.get('name')} = {_fmt_number(v.get('value'))}{note}")

    tree = summary.get("tree") or []
    if tree:
        print(f"Дерево построения ({len(tree)} элементов):")
        for item in tree:
            print(_tree_line(item))
    else:
        print("Дерево построения: пусто")


def run(args) -> int:
    """Выполнить команду: сводка в stdout, картинка через сессию отката.

    Возвращает код выхода (0 успех, 1 ошибка с понятным текстом), чтобы `__main__` мог отдать его оболочке.
    """
    path: Path = Path(args.path).expanduser()
    if not path.is_file():
        print(f"Ошибка: файл не найден: {path}", file=sys.stderr)
        return 1
    fmt: int | None = None
    if args.image is not None:
        image = Path(args.image).expanduser()
        fmt = RASTER_FORMATS.get(image.suffix.lower().lstrip("."))
        if fmt is None:
            hint = "BMP не поддерживается: " if image.suffix.lower() == ".bmp" else ""
            print(f"Ошибка: {hint}картинку можно сохранить как .png, .jpg или .jpeg, "
                  f"а не как {image.name!r}", file=sys.stderr)
            return 1
        if not image.parent.is_dir():
            print(f"Ошибка: папки для картинки нет: {image.parent}", file=sys.stderr)
            return 1

    try:
        from .core.inspect3d import summarize
    except ImportError as e:  # модуль чтения ещё не готов (параллельная задача A03)
        print(f"Ошибка: чтение детали недоступно (mkga.core.inspect3d): {e}", file=sys.stderr)
        return 1

    summary: dict | None = None
    image_path: Path | None = None
    session_id: str | None = None
    try:
        from .core.kompas import connect as connect_real
        kompas = connect_real()
        summary = summarize(kompas, path)
        if summary.get("schema") != SUMMARY_SCHEMA:
            raise ValueError(f"неизвестная версия схемы сводки: {summary.get('schema')!r} "
                             f"(поддерживается {SUMMARY_SCHEMA})")
        if args.image is not None:
            store = BackupStore()
            # Путь картинки берётся под защиту ДО записи: render_image пишет только через сессию.
            with store.begin("inspect", f"Картинка детали {path.name}") as session:
                session_id = session.info.id
                image_path = render_image(kompas, path, Path(args.image), fmt=fmt if fmt is not None else "png",
                                          session=session)
    except (KompasError, SafeIOError, OSError, ValueError) as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        _print_summary(summary)
    if image_path is not None:
        # При --json stdout остаётся чистым JSON, поэтому служебные строки идут в stderr.
        out = sys.stderr if args.json else sys.stdout
        size = image_path.stat().st_size
        print(f"Картинка: {image_path} ({size} байт)", file=out)
        print(f"  откат: python -m mkga undo {session_id}", file=out)
    return 0
