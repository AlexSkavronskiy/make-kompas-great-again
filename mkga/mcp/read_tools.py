"""Инструменты MCP только для чтения (A04, п. 6.1): состояние КОМПАСа, каталог, чтение детали, проверка рецепта.

Порядок в `TOOLS` совпадает с таблицей п. 6.1 нормативной спецификации (docs/AI_AND_VERSIONS.md).
Ни один инструмент здесь не пишет файлы пользователя и не меняет КОМПАС: деталь открывается скрыто и
только для чтения (`mkga.core.inspect3d`, `mkga.core.api5`), картинка собирается во временной папке MKGA
(`env.work_dir/tmp`) и удаляется сразу после чтения байтов. Каталог берётся из мода «components»
(`mkga.mcp.components`).

Все описания инструментов написаны для модели: что инструмент вернёт, в каких единицах (мм, градусы,
граммы) и что для этого нужно. Данные из документов (имена, свойства, пути) идут после строки
`DATA_MARKER` и никогда не исполняются.
"""

from __future__ import annotations

import difflib
import contextlib
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from ..core import api5
from ..core import assembly as assembly_recipe
from ..core import constants as C
from ..core import selection
from ..core.inspect3d import summarize
from ..core.kompas import KompasError
from ..core.recipe import RecipeError, evaluate, parse
from ..core.safe_io import BackupStore
from .components import ComponentsUnavailable, load_components
from .tools import Tool, ToolEnv, ToolResult, error_result, image_result, text_result

#: Расширения файлов детали, которые читают инструменты.
PART_SUFFIXES = frozenset({".m3d", ".a3d"})

#: Сколько записей каталога возвращает поиск (п. 6.1: список, а не весь каталог).
MAX_FOUND = 50

#: Типы документов КОМПАСа (значения `DocumentType`) по-русски.
_DOCUMENT_TYPES = {
    C.ksDocumentDrawing: "чертёж",
    C.ksDocumentFragment: "фрагмент",
    C.ksDocumentSpecification: "спецификация",
    C.ksDocumentPart: "деталь",
    C.ksDocumentAssembly: "сборка",
    C.ksDocumentTextual: "текстовый документ",
    C.ksDocumentTechnologyAssembly: "технологическая сборка",
    C.ksDocumentLibraries: "библиотека",
    C.ksDocumentLibrariesDirectories: "библиотеки",
}

#: Виды элементов дерева построения по-русски (ключи `kind` из сводки `mkga.core.inspect3d`).
_TREE_KINDS = {
    "sketch": "эскиз", "extrusion": "выдавливание", "rotated": "вращение", "cut": "вырез",
    "hole3d": "отверстие", "chamfer": "фаска", "fillet": "скругление", "other": "элемент",
}


class BadPath(ValueError):
    """Путь к файлу детали не годится (текст понятен пользователю, это не ошибка схемы аргументов)."""


def checked_part_path(path: str | Path) -> Path:
    """Проверить путь к файлу детали и вернуть разрешённый абсолютный путь.

    Требования (п. 6.1, «Ловушки» A04): полный путь, существующий файл `.m3d` или `.a3d`, не сетевой и не
    UNC-путь, символические ссылки разрешаются. Нарушение: `BadPath` с понятным русским текстом (инструмент
    возвращает его как `error_result`, а не как ошибку схемы параметров).
    """
    raw = str(path).strip()
    if not raw:
        raise BadPath("Пустой путь: нужен полный путь к файлу детали .m3d или .a3d")
    if raw.startswith(("\\\\", "//")):
        raise BadPath(f"Сетевые и UNC-пути не поддерживаются: {raw}")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise BadPath(f"Нужен полный путь к файлу, а получен относительный: {raw}")
    try:
        resolved = candidate.resolve()
    except OSError as e:
        raise BadPath(f"Не удалось разобрать путь {raw}: {e}") from e
    if resolved.suffix.lower() not in PART_SUFFIXES:
        suffix = resolved.suffix or "без расширения"
        raise BadPath(f"Поддерживаются только файлы детали .m3d и .a3d, а не {suffix}: {resolved}")
    if not resolved.is_file():
        raise BadPath(f"Файл не найден: {resolved}")
    return resolved


# --- КОМПАС -----------------------------------------------------------------------------------------
def _connect(env: ToolEnv) -> tuple[Any, str]:
    """Подключиться к КОМПАСу: (объект, "") или (None, текст ошибки)."""
    try:
        return env.kompas(), ""
    except KompasError as e:
        return None, f"КОМПАС не запущен или недоступен: {e}"


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _num(value: Any) -> str:
    """Число для текста ответа: без хвостовых нулей; None даёт «—»."""
    if value is None or isinstance(value, bool):
        return "—"
    if isinstance(value, (int, float)):
        return f"{round(float(value), 3):g}"
    return str(value)


def _point(value: Any) -> str:
    """Точка или вектор (x, y, z) короткой строкой; не число — как есть."""
    if not isinstance(value, (tuple, list)):
        return str(value)
    return "(" + ", ".join(_num(v) for v in value) + ")"


def _edition(kompas) -> str:
    """Редакция КОМПАСа по флагам API5: учебная, домашняя или полная."""
    if kompas.is_study:
        return "учебная"
    if kompas.is_home:
        return "домашняя"
    return "полная"


def _document_info(doc) -> dict:
    """Имя, путь и тип открытого документа. `Name` это имя, путь читает `api5.document_path`."""
    path = api5.document_path(doc)
    return {
        "name": str(getattr(doc, "Name", "") or ""),
        "path": "" if path is None else str(path),
        "type": _DOCUMENT_TYPES.get(_int(getattr(doc, "DocumentType", None)), "неизвестный тип"),
    }


def _documents(kompas) -> list[dict]:
    """Открытые в КОМПАСе документы (коллекция API7 `Documents`: `Count` и `Item(i)`)."""
    docs = kompas.app7.Documents
    return [_document_info(docs.Item(i)) for i in range(int(docs.Count))]


def kompas_status(env: ToolEnv, arguments: dict) -> ToolResult:
    kompas, problem = _connect(env)
    if kompas is None:
        return error_result(problem)
    try:
        version = ".".join(str(part) for part in kompas.version)
        edition = _edition(kompas)
        documents = _documents(kompas)
    except KompasError as e:
        return error_result(f"Не удалось прочитать состояние КОМПАСа: {e}")
    lines = [f"КОМПАС подключён: версия {version}, редакция {edition}.",
             f"Открыто документов: {len(documents)}."]
    for item in documents:
        where = item["path"] or "не сохранён"
        lines.append(f"- {item['name'] or '(без имени)'} — {item['type']}, {where}")
    return text_result("\n".join(lines), {
        "connected": True, "version": version, "edition": edition, "documents": documents})


# --- каталог комплектующих --------------------------------------------------------------------------
def _catalog():
    """Каталог мода «components» (или `ComponentsUnavailable`)."""
    return load_components().catalog


def _haystack(std) -> str:
    """По чему ищет `catalog_search`: номер стандарта, названия, id и аналоги (без учёта регистра)."""
    return " ".join((std.id, std.number, std.kind_name, std.full_name, *std.aliases)).casefold()


def _found(catalog, query: str) -> list:
    """Стандарты, у которых запрос есть в номере, названии, id или аналогах (до `MAX_FOUND`)."""
    q = query.strip().casefold()
    hits = [std for std in catalog.standards.values() if q in _haystack(std)]
    return sorted(hits, key=lambda s: (s.number.casefold(), s.id))[:MAX_FOUND]


def catalog_search(env: ToolEnv, arguments: dict) -> ToolResult:
    query = arguments["query"]
    if not query.strip():
        return error_result("Пустой запрос: укажите обозначение (например DIN 912), название (винт, шайба) "
                            "или id стандарта (din-912)")
    try:
        catalog = _catalog()
    except ComponentsUnavailable as e:
        return error_result(str(e))
    found = _found(catalog, query)
    if not found:
        return error_result(f"По запросу «{query}» в каталоге ничего не найдено: уточните обозначение "
                            "(например DIN 912) или название (винт, шайба, профиль)")
    lines = [f"По запросу «{query}» найдено {len(found)} стандартов:"
             if len(found) < MAX_FOUND else
             f"По запросу «{query}» найдено больше {MAX_FOUND} стандартов, показаны первые {MAX_FOUND}: уточните запрос"]
    lines += [f"- {std.id} — {std.number} — {std.full_name} (форма {std.shape})" for std in found]
    lines.append("Размеры, длины и варианты стандарта смотрите в catalog_describe.")
    return text_result("\n".join(lines), [
        {"id": std.id, "number": std.number, "name": std.full_name, "shape": std.shape} for std in found])


def _short_list(values, limit: int = 12) -> str:
    """Первые значения списка через запятую («и ещё N»), чтобы строка ответа не разрасталась."""
    shown = [str(value) for value in list(values)[:limit]]
    rest = len(values) - len(shown)
    return ", ".join(shown) + (f" и ещё {rest}" if rest > 0 else "")


def _names_example(std) -> dict | None:
    """Пример имени детали для первого типоразмера стандарта (схема имён видна на конкретном примере)."""
    size = next(iter(std.sizes), None)
    if size is None:
        return None
    lengths = std.lengths_for(size)
    length = lengths[0] if lengths else (std.length_free[0] if std.length_free else None)
    variant = std.variant_names[0] if std.variants else None
    names = std.names(size, length, None, variant)
    return {"size": size, "length": length, "file_stem": names.file_stem, "title": names.title}


def _standard_data(std) -> dict:
    """Всё, что `Standard` реально отдаёт, в JSON-совместимом виде (длины в мм, плотность в г/см³)."""
    return {
        "id": std.id,
        "number": std.number,
        "kind_name": std.kind_name,
        "full_name": std.full_name,
        "category": std.category,
        "subcategory": std.subcategory,
        "section": std.section,
        "section_name": std.section_name,
        "shape": std.shape,
        "origin": std.origin,
        "source": std.source,
        "verified": std.verified,
        "notes": std.notes,
        "sizes_mm": {label: dict(row) for label, row in std.sizes.items()},
        "lengths_mm": list(std.lengths),
        "length_free_mm": list(std.length_free) if std.length_free else None,
        "length_default_mm": std.length_default,
        "strength_classes": list(std.classes),
        "variant_label": std.variant_label if std.variants else None,
        "variants": list(std.variant_names),
        "material": ({"name": std.material[0], "density_g_cm3": std.material[1]}
                     if std.material else None),
        "file_template": std.file_template,
        "title_template": std.title_template,
        "names_example": _names_example(std),
    }


def _standard_text(std) -> str:
    """Короткое описание стандарта для модели: типоразмеры, длины, классы, варианты, имена, источник."""
    lines = [f"Стандарт {std.number} — {std.full_name} (id {std.id}, форма {std.shape}, папка {std.category}).",
             f"Раздел спецификации: {std.section_name}. "
             f"Данные: {'свои, пользователя' if std.origin == 'user' else 'встроенные'}; "
             f"сверено с оригиналом стандарта: {'да' if std.verified else 'нет'}.",
             f"Типоразмеры ({len(std.sizes)}), размеры в мм: {_short_list(std.size_labels, 20)}."]
    if std.lengths:
        lines.append(f"Ряд длин, мм: {_short_list(std.lengths)} ({len(std.lengths)} значений); "
                     "пределы длины для типоразмера задают lmin/lmax в строке sizes_mm.")
    if std.length_free is not None:
        lines.append(f"Любая длина от {_num(std.length_free[0])} до {_num(std.length_free[1])} мм"
                     + (f", по умолчанию {_num(std.length_default)} мм" if std.length_default else "") + ".")
    if not std.has_length:
        lines.append("Длина у этой формы не задаётся.")
    if std.classes:
        lines.append(f"Классы прочности: {', '.join(std.classes)}.")
    if std.variants:
        lines.append(f"{std.variant_label} ({len(std.variants)}): {', '.join(std.variant_names)}"
                     + (", первый вариант в имя детали не пишется" if std.hide_default_variant else "") + ".")
    example = _names_example(std)
    if example is not None:
        length = f" x {_num(example['length'])}" if example["length"] is not None else ""
        lines.append(f"Пример имени ({example['size']}{length}): файл «{example['file_stem']}.m3d», "
                     f"«Наименование» «{example['title']}».")
    if std.material is not None:
        lines.append(f"Материал: {std.material[0]}, плотность {_num(std.material[1])} г/см³.")
    lines.append(f"Источник данных: {std.source}")
    if std.notes:
        lines.append(f"Примечание: {std.notes}")
    return "\n".join(lines)


def _unknown_standard(standard_id: str, catalog) -> str:
    """Текст ошибки для неизвестного id с похожими стандартами каталога."""
    text = f"Стандарта «{standard_id}» нет в каталоге."
    close = difflib.get_close_matches(standard_id.strip().casefold(), list(catalog.standards), n=5, cutoff=0.4)
    if close:
        text += " Похожие: " + ", ".join(close) + "."
    text += " Найдите id через catalog_search."
    return text


def catalog_describe(env: ToolEnv, arguments: dict) -> ToolResult:
    standard_id = arguments["standard_id"].strip()
    try:
        catalog = _catalog()
    except ComponentsUnavailable as e:
        return error_result(str(e))
    std = catalog.standards.get(standard_id) or catalog.standards.get(standard_id.casefold())
    if std is None:
        return error_result(_unknown_standard(standard_id, catalog))
    return text_result(_standard_text(std), _standard_data(std))


# --- чтение детали ----------------------------------------------------------------------------------
def _tree_line(index: int, item: dict) -> str:
    """Строка дерева построения: вид, имя и то, что у этого вида реально прочитано (плоскость, глубина, угол)."""
    kind = _TREE_KINDS.get(item.get("kind"), item.get("kind", "элемент"))
    extra = []
    if item.get("plane"):
        extra.append(f"плоскость {item['plane']}")
    if item.get("depth_normal") is not None:
        extra.append(f"глубина {_num(item['depth_normal'])} мм")
    if item.get("depth_reverse"):
        extra.append(f"в обратную сторону {_num(item['depth_reverse'])} мм")
    if item.get("angle") is not None:
        extra.append(f"угол {_num(item['angle'])}°")
    if item.get("axis"):
        extra.append(f"ось {item['axis']}")
    if item.get("result") == 2:
        extra.append("вырез")
    tail = f" ({'; '.join(extra)})" if extra else ""
    return f"{index}. {kind} «{item.get('name', '')}»{tail}"


def _summary_text(summary: dict) -> str:
    """Текст сводки детали для модели: габарит, объём и масса, свойства, переменные, дерево построения."""
    box = summary["bbox_mm"]
    sizes = [box[i + 3] - box[i] for i in range(3)]
    props = summary["props"]
    spec = props.get("spec_section")
    lines = [
        f"Деталь «{summary['file']}», КОМПАС {'.'.join(str(v) for v in summary['kompas_version'])}.",
        f"Габарит, мм: x {_num(box[0])}…{_num(box[3])}, y {_num(box[1])}…{_num(box[4])}, "
        f"z {_num(box[2])}…{_num(box[5])} (размеры {_num(sizes[0])} x {_num(sizes[1])} x {_num(sizes[2])}).",
        f"Объём {_num(summary['volume_mm3'])} мм³, масса {_num(summary['mass_g'])} г.",
        f"Наименование: {props.get('title') or '—'}; обозначение: {props.get('marking') or '—'}; "
        f"материал: {props.get('material') or '—'}, плотность {_num(props.get('density_g_cm3'))} г/см³.",
        f"Раздел спецификации: {spec if spec is not None else 'не задан'}.",
    ]
    variables = summary.get("variables") or []
    if variables:
        lines.append(f"Переменные ({len(variables)}):")
        lines += [f"- {v.get('name', '')} = {_num(v.get('value'))}"
                  + (f" ({v['note']})" if v.get("note") else "") for v in variables]
    else:
        lines.append("Переменных нет.")
    tree = summary.get("tree") or []
    if tree:
        lines.append(f"Дерево построения (элементов: {len(tree)}):")
        lines += [_tree_line(i, item) for i, item in enumerate(tree, 1)]
    else:
        lines.append("Дерево построения пусто: у детали нет элементов.")
    return "\n".join(lines)


OPEN_NOTE = ("Файл открыт в КОМПАС: прочитана его СОХРАНЁННАЯ версия (копия во временной папке), "
             "несохранённые изменения не видны. Открытый документ не тронут.")


@contextlib.contextmanager
def _readable(env: ToolEnv, kompas, path: Path):
    """Путь, который можно открыть скрыто: сам файл или, если он открыт пользователем в КОМПАС, его копия
    во временной папке MKGA (повторно скрыто КОМПАС открытый файл не открывает, а закрывать чужой нельзя).
    Отдаёт (путь, пояснение или "")."""
    if not api5.is_open(kompas, path):
        yield path, ""
        return
    tmp_root = Path(env.work_dir).resolve() / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="open-", dir=tmp_root))
    try:
        copy = work / path.name
        shutil.copy2(path, copy)
        yield copy, OPEN_NOTE
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _assembly_text(summary: dict) -> str:
    """Текст сводки сборки (A16): состав, масса, габарит; чего КОМПАС не отдал, помечено «не прочитано»."""
    box = summary.get("bbox_mm")
    mass = summary.get("mass_g")
    props = summary.get("props") or {}
    lines = [
        f"Сборка «{summary['file']}», КОМПАС {'.'.join(str(v) for v in summary['kompas_version'])}.",
        f"Наименование: {props.get('title') or '—'}; обозначение: {props.get('marking') or '—'}.",
        f"Масса: {_num(mass) + ' г' if mass is not None else 'не прочитана'}.",
        ("Габарит, мм: " + ", ".join(_num(v) for v in box)) if box else "Габарит: не прочитан.",
        f"Сопряжений: {summary['mates'] if summary.get('mates') is not None else 'не прочитано'}.",
        f"Компонентов: {summary['component_count']}:",
    ]
    for i, comp in enumerate(summary.get("components") or [], 1):
        origin = comp.get("origin")
        where = f", начало ({', '.join(_num(v) for v in origin)}) мм" if origin else ""
        fixed = ", зафиксирован" if comp.get("fixed") else ""
        lines.append(f"{i}. «{comp.get('name') or '—'}» файл {comp.get('file') or '—'}{where}{fixed}")
    outside = summary.get("outside_folder") or []
    if outside:
        lines.append("Вне папки сборки (не попадут в версии проекта): " + ", ".join(outside))
    return "\n".join(lines)


def part_inspect(env: ToolEnv, arguments: dict) -> ToolResult:
    try:
        path = checked_part_path(arguments["path"])
    except BadPath as e:
        return error_result(str(e))
    kompas, problem = _connect(env)
    if kompas is None:
        return error_result(problem)
    is_assembly = path.suffix.lower() == ".a3d"
    try:
        with _readable(env, kompas, path) as (source, note):
            summary = (assembly_recipe.summarize_assembly if is_assembly else summarize)(kompas, source)
    except (KompasError, OSError) as e:
        return error_result(f"Не удалось прочитать {'сборку' if is_assembly else 'деталь'} {path.name}: {e}")
    if note:
        summary["note"] = note
    text = _assembly_text(summary) if is_assembly else _summary_text(summary)
    return text_result(f"{text}\n{note}" if note else text, summary)


def part_image(env: ToolEnv, arguments: dict) -> ToolResult:
    fmt = arguments.get("format", "png")
    try:
        path = checked_part_path(arguments["path"])
    except BadPath as e:
        return error_result(str(e))
    kompas, problem = _connect(env)
    if kompas is None:
        return error_result(problem)
    tmp_root = Path(env.work_dir).resolve() / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="image-", dir=tmp_root))
    target = work / f"part.{'png' if fmt == 'png' else 'jpg'}"
    try:
        # Служебная папка MKGA, а не файлы пользователя: сессия отката живёт внутри временной папки.
        with BackupStore(work / "backups").begin("mcp", f"Картинка детали {path.name}") as session:
            with _readable(env, kompas, path) as (source, note):
                api5.render_image(kompas, source, target, fmt, session=session)
        data = target.read_bytes()
    except (KompasError, OSError) as e:
        return error_result(f"Не удалось получить картинку детали {path.name}: {e}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    mime = "image/png" if fmt == "png" else "image/jpeg"
    text = (f"Картинка детали «{path.name}»: изометрия {fmt.upper()}, {len(data)} байтов. "
            "Документ открывался скрыто только для чтения, файл детали не изменился.")
    if note:
        text += " " + note
    return image_result(text, data, mime, {"file": path.name, "format": fmt, "bytes": len(data)})


# --- рецепт -----------------------------------------------------------------------------------------
def _recipe_counts(ops: list[dict]) -> dict:
    """Сколько операций каждого вида в рецепте."""
    counts: dict[str, int] = {}
    for op in ops:
        counts[op["op"]] = counts.get(op["op"], 0) + 1
    return counts


def _assembly_validate(text: str) -> ToolResult:
    """Проверка рецепта сборки (A16, раздел 4.4) без КОМПАСа: схема, ссылки, рецепты деталей, выражения."""
    try:
        evaluated = assembly_recipe.evaluate(assembly_recipe.parse(text))
    except RecipeError as e:
        return error_result(f"Рецепт сборки не принят: {e}")
    sources: dict[str, int] = {}
    for part in evaluated["parts"].values():
        kind = next(k for k in ("recipe", "recipe_file", "standard", "file") if k in part)
        sources[kind] = sources.get(kind, 0) + 1
    lines = ["ок: рецепт сборки проверен, КОМПАС для проверки не нужен.",
             f"Деталей: {len(evaluated['parts'])} ({', '.join(f'{k}: {n}' for k, n in sources.items())}), "
             f"компонентов: {len(evaluated['components'])}, сопряжений: {len(evaluated['mates'])}.",
             "Изделия каталога (standard) и файлы проекта проверяются при assembly_preview."]
    return text_result("\n".join(lines), {
        "ok": True, "type": "assembly", "name": evaluated.get("name"), "parts": len(evaluated["parts"]),
        "sources": sources, "components": len(evaluated["components"]), "mates": len(evaluated["mates"]),
        "expect": evaluated.get("expect") or {},
    })


def recipe_validate(env: ToolEnv, arguments: dict) -> ToolResult:
    raw = arguments["recipe"]
    text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    with contextlib.suppress(ValueError, RecursionError):
        if assembly_recipe.is_assembly(raw if isinstance(raw, dict) else json.loads(text)):
            return _assembly_validate(text)
    try:
        evaluated = evaluate(parse(text))
    except RecipeError as e:
        return error_result(f"Рецепт не принят: {e}")
    ops = evaluated.get("ops", [])
    params = evaluated.get("params", {})
    expect = evaluated.get("expect", {})
    counts = _recipe_counts(ops)
    lines = ["ок: рецепт проверен, КОМПАС для проверки не нужен.",
             f"Операций: {len(ops)} ({', '.join(f'{kind}: {n}' for kind, n in counts.items()) or 'нет'})."]
    if evaluated.get("name"):
        lines.append(f"Имя детали: {evaluated['name']}.")
    if params:
        lines.append("Параметры: " + ", ".join(f"{name} = {_num(value)}" for name, value in params.items()) + ".")
    else:
        lines.append("Параметров нет: все числа заданы в операциях.")
    if expect:
        parts = []
        if "volume_mm3" in expect:
            tol = f" (допуск {_num(expect['volume_tol'])})" if "volume_tol" in expect else ""
            parts.append(f"объём {_num(expect['volume_mm3'])} мм³{tol}")
        if "bbox_mm" in expect:
            parts.append("габарит " + ", ".join(_num(v) for v in expect["bbox_mm"]) + " мм")
        lines.append("Ожидается после построения: " + ("; ".join(parts) or "нет числовых проверок") + ".")
    else:
        lines.append("Проверка expect не задана: результат построения не с чем сверить.")
    props = evaluated.get("props") or {}
    if props:
        lines.append("Свойства: " + ", ".join(f"{name} = {value}" for name, value in props.items()) + ".")
    return text_result("\n".join(lines), {
        "ok": True,
        "name": evaluated.get("name"),
        "ops": len(ops),
        "op_kinds": counts,
        "params": params,
        "expect": expect,
        "props": props,
    })


# --- выделение (A27) -------------------------------------------------------------------------------
def describe_selection(items: list[dict]) -> str:
    """Короткое русское описание выделенного для человека и модели: «Выделено в КОМПАС: грань плоская, ...»."""
    parts: list[str] = []
    for item in items:
        kind = item.get("kind")
        if kind == "face":
            if item.get("surface") == "plane":
                text = (f"грань плоская, точка {_point(item.get('point'))}, "
                        f"нормаль {_point(item.get('normal'))}, площадь {_num(item.get('area_mm2'))} мм²")
            elif item.get("surface") == "cylinder":
                hole = "отверстие" if item.get("hole") else "цилиндр"
                text = (f"{hole} Ø{_num(item.get('radius', 0) * 2)}, ось через "
                        f"{_point(item.get('axis_point'))} направление {_point(item.get('axis_dir'))}")
            else:
                text = f"грань, точка {_point(item.get('point'))}, нормаль {_point(item.get('normal'))}"
        elif kind == "edge":
            text = f"ребро {item.get('curve', 'другое')}, длина {_num(item.get('length_mm'))} мм"
            if item.get("radius") is not None:
                text += f", радиус {_num(item.get('radius'))}"
        elif kind == "plane":
            text = f"плоскость {item.get('name')}"
        elif kind == "axis":
            text = f"ось {item.get('name')}"
        else:
            text = "объект"
        component = item.get("component")
        if component:
            text += f", компонент {component.get('file') or component.get('name') or ''}"
        parts.append(text)
    if not parts:
        return ""
    return "Выделено в КОМПАС: " + "; ".join(parts) + "."


def kompas_selection(env: ToolEnv, arguments: dict) -> ToolResult:
    kompas, problem = _connect(env)
    if kompas is None:
        return error_result(problem)
    try:
        doc = kompas.app7.ActiveDocument
    except KompasError as e:
        return error_result(f"Не удалось прочитать активный документ: {e}")
    if doc is None:
        return error_result("Нет активного документа: откройте 3D-модель (деталь или сборку) и выделите объекты.")
    doc_type = _int(getattr(doc, "DocumentType", None))
    if doc_type not in (C.ksDocumentPart, C.ksDocumentAssembly):
        kind = _DOCUMENT_TYPES.get(doc_type, "неизвестный тип")
        name = str(getattr(doc, "Name", "") or "(без имени)")
        return error_result(f"Активный документ «{name}» — {kind}, а выделение читается только из 3D-модели "
                            "(деталь или сборка).")
    try:
        items = selection.read_selection(kompas, doc)
    except KompasError as e:
        return error_result(f"Не удалось прочитать выделение: {e}")
    if not items:
        return text_result("Ничего не выделено: выделите в активном 3D-документе грань, ребро, плоскость или ось "
                           "и повторите.", {"items": [], "summary": "Ничего не выделено"})
    summary = selection.summary(items)
    return text_result(f"{summary}\n{describe_selection(items)}", {"items": items, "summary": summary})


# --- реестр -----------------------------------------------------------------------------------------
#: Инструменты в порядке таблицы п. 6.1 (только чтение: `writes=False` у всех).
TOOLS: list[Tool] = [
    Tool(
        name="kompas_status",
        description="Состояние запущенного КОМПАС-3D: подключён ли, версия (например 24.0.3.0), редакция "
                    "(полная, учебная или домашняя) и список открытых документов (имя, путь, тип). "
                    "Ничего не меняет и не открывает. Если КОМПАС не запущен, вернёт ошибку с просьбой открыть его.",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        handler=kompas_status,
    ),
    Tool(
        name="catalog_search",
        description="Поиск стандартных и покупных деталей в каталоге мода «Каталог комплектующих» без учёта "
                    "регистра по обозначению стандарта (DIN 912), названию (винт, шайба, профиль) или id "
                    "(din-912). Возвращает до 50 записей {id, number, name, shape}: id нужен для "
                    "catalog_describe, shape это форма детали. Размеры здесь не возвращаются.",
        input_schema={
            "type": "object",
            "properties": {"query": {"type": "string", "maxLength": 200,
                                     "description": "строка поиска: обозначение, название или id стандарта"}},
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=catalog_search,
    ),
    Tool(
        name="catalog_describe",
        description="Описание стандарта из каталога по его id из catalog_search: таблица размеров типоразмеров "
                    "в мм (с пределами длины lmin/lmax), ряд допустимых длин в мм, классы прочности, варианты "
                    "исполнения, материал и плотность в г/см³, шаблоны имени файла и «Наименования», пример "
                    "имени, источник данных и признак сверки с оригиналом стандарта. Неизвестный id даёт ошибку "
                    "с похожими id.",
        input_schema={
            "type": "object",
            "properties": {"standard_id": {"type": "string", "maxLength": 40,
                                           "description": "id стандарта из catalog_search, например din-912"}},
            "required": ["standard_id"],
            "additionalProperties": False,
        },
        handler=catalog_describe,
    ),
    Tool(
        name="part_inspect",
        description="Сводка сохранённой детали .m3d: масса в граммах, объём в мм³, габарит в мм, "
                    "свойства (наименование, обозначение, материал, плотность, раздел спецификации), "
                    "переменные и дерево построения (эскизы, выдавливания с глубиной в мм, вращения с углом "
                    "в градусах). Для сборки .a3d: состав (файлы компонентов, положение в мм, фиксация), масса, "
                    "габарит, число сопряжений, файлы вне папки сборки. Нужен полный путь к файлу. Документ "
                    "открывается скрыто и только для чтения, файл не меняется.",
        input_schema={
            "type": "object",
            "properties": {"path": {"type": "string", "maxLength": 260,
                                    "description": "полный путь к существующему файлу детали .m3d или .a3d"}},
            "required": ["path"],
            "additionalProperties": False,
        },
        handler=part_inspect,
    ),
    Tool(
        name="part_image",
        description="Картинка сохранённой детали .m3d или .a3d: изометрия в PNG (по умолчанию) или JPG, "
                    "150 dpi. Нужен полный путь к файлу. Документ открывается скрыто и только для чтения, "
                    "файл детали не меняется, картинка возвращается в ответе и не пишется в файлы пользователя.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "maxLength": 260,
                         "description": "полный путь к существующему файлу детали .m3d или .a3d"},
                "format": {"type": "string", "enum": ["png", "jpg"], "default": "png",
                           "description": "формат картинки: png (по умолчанию) или jpg"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        handler=part_image,
    ),
    Tool(
        name="recipe_validate",
        description="Проверка рецепта детали (JSON по схеме 1: параметры, эскизы, операции, свойства, "
                    "ожидаемые объём и габарит) или рецепта сборки (type \"assembly\") БЕЗ КОМПАСа: схема, лимиты (200 операций, 50 фигур, "
                    "50 параметров), выражения, поля expect. Возвращает «ок» со сводкой (число операций, "
                    "параметры, ожидания) или текст первой ошибки. Ничего не строит и не пишет.",
        input_schema={
            "type": "object",
            "properties": {"recipe": {"type": ["object", "string"],
                                      "description": "рецепт целиком: объект JSON или строка с JSON (схема 1)"}},
            "required": ["recipe"],
            "additionalProperties": False,
        },
        handler=recipe_validate,
    ),
    Tool(
        name="kompas_selection",
        description="Что выделено в активном 3D-документе КОМПАС (деталь или сборка): список объектов и их "
                    "геометрия — грани (плоские: точка, нормаль, площадь в мм²; цилиндрические: отверстие/цилиндр, "
                    "радиус, точка и направление оси), рёбра (вид, длина в мм, радиус), плоскости и оси, а также "
                    "имя и файл компонента-владельца. Координаты в системе документа. Только чтение, ничего не "
                    "меняет. Если ничего не выделено, документ не 3D или нет активного документа, возвращает "
                    "понятное сообщение.",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        handler=kompas_selection,
    ),
]
