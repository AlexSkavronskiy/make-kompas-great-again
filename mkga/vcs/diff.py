"""Различия версий (A07): сводки детали, рецепты и картинки «было/стало».

Нормативно: `docs/AI_AND_VERSIONS.md`, п. 5.2-5.3; задача `docs/tasks/A07-versions-window-and-diff.md`, шаг 1.
Здесь только СРАВНЕНИЕ: git и COM-подключение живут в соседних модулях `mkga.vcs` (их этот модуль не
импортирует), поэтому различия считаются без репозитория и проверяются на фейковом КОМПАСе.

    from mkga.vcs.diff import diff_summaries, format_changes, diff_recipes, render_versions

    changes = diff_summaries(старая_сводка, новая_сводка)   # сводки схемы `schema: 1` (inspect3d)
    print(format_changes(changes))                          # русский текст для окна и MCP
    print(diff_recipes(старый_рецепт, новый_рецепт))        # unified diff по `recipe.to_text`
    images = render_versions(kompas, [("v1.m3d", b1), ("v2.m3d", b2)], work_dir)   # картинки версий

Что сравнивается в сводке (п. 5.2): `mass_g`, `volume_mm3`, `bbox_mm` (габарит целиком), `props.*`,
`variables.*` (по имени) и `tree` (по имени элемента). `file`, `schema` и `kompas_version` не сравниваются:
это не свойство детали, а паспорт сводки. `a is None` значит «файла не было» (новый), `b is None` — «файл
удалён»; оба `None` дают пустой список.

Поле `Change.field` это устойчивый читаемый путь:

    mass_g, volume_mm3, bbox_mm                     — величина сводки
    props.material, props.density_g_cm3             — свойство детали
    variables.D, variables.D.note                   — переменная по имени и её примечание
    tree["Элемент выдавливания:1"]                  — элемент дерева целиком (добавлен/удалён)
    tree["Элемент выдавливания:1"].depth_normal     — параметр элемента
    tree["Элемент выдавливания:1"].sketch.plane     — вложенный эскиз операции

Элементы дерева сопоставляются по имени («Эскиз:1», «Элемент выдавливания:1»), а не по номеру в списке:
перестановка элементов не выдаётся за изменение, а переименование читается как удаление плюс добавление.
Индексы `tree[2]` не используются: порядок дерева у разных версий может отличаться.

Числа сравниваются с допуском 1e-6: `|a-b| <= 1e-6 * max(1, |a|, |b|)`, то есть до единицы это абсолютный
допуск 1e-6, а для больших значений — относительный 1e-6 (объём 6283.185307 и 6283.185308 равны). Строки,
`None` и логические значения сравниваются точно. Допуск один (`NUMERIC_TOLERANCE`) и намеренно не
настраивается: различия версий должны быть одинаковыми в окне, в MCP и в журнале.
"""

from __future__ import annotations

import difflib
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from ..core import api5, recipe
from ..core.recipe import RecipeError
from ..core.safe_io import BackupStore

__all__ = [
    "NUMERIC_TOLERANCE", "Change", "diff_recipes", "diff_summaries", "format_changes", "render_versions",
]

#: Допуск сравнения чисел: абсолютный до 1 и относительный для больших значений (см. docstring).
NUMERIC_TOLERANCE = 1e-6

#: Виды изменений (`Change.kind`).
ADDED, REMOVED, CHANGED = "added", "removed", "changed"

#: Русские названия свойств сводки и элементов дерева (для текста, не для сравнения).
_PROP_LABELS = {
    "title": "наименование",
    "marking": "обозначение",
    "material": "материал",
    "density_g_cm3": "плотность",
    "spec_section": "раздел спецификации",
}
_PROP_UNITS = {"density_g_cm3": " г/см³"}
_PARAM_LABELS = {
    "kind": "вид",
    "plane": "плоскость",
    "sketch": "эскиз",
    "axis": "ось",
    "direction": "направление",
    "end_type": "тип выдавливания",
    "depth_normal": "глубина",
    "depth_reverse": "глубина в обратную сторону",
    "angle": "угол",
    "radius": "радиус",
    "length": "длина",
    "result": "результат операции",
    "name": "имя",
}
_KIND_LABELS = {
    "sketch": "эскиз",
    "extrusion": "выдавливание",
    "rotated": "вращение",
    "cut": "вырез",
    "hole3d": "отверстие",
    "chamfer": "фаска",
    "fillet": "скругление",
    "thread": "резьба",
    "other": "элемент",
}
_MARKS = {ADDED: "+", REMOVED: "−", CHANGED: "~"}
_KIND_ORDER = (REMOVED, CHANGED, ADDED)
_KIND_NAMES = {REMOVED: "удалено", CHANGED: "изменено", ADDED: "добавлено"}


@dataclass(frozen=True)
class Change:
    """Одно различие: вид (`added`/`removed`/`changed`), путь поля, значения до и после, строка по-русски."""

    kind: str
    field: str
    before: Any
    after: Any
    text: str


# --- сравнение и запись значений -------------------------------------------------------------------
def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _equal(before, after) -> bool:
    """Равны ли значения: числа с допуском `NUMERIC_TOLERANCE`, остальное точно."""
    if _is_number(before) and _is_number(after):
        a, b = float(before), float(after)
        return abs(a - b) <= NUMERIC_TOLERANCE * max(1.0, abs(a), abs(b))
    return bool(before == after)


def _fmt(value) -> str:
    """Значение для текста: числа без хвостовых нулей, строки в «», None как «—»."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "да" if value else "нет"
    if _is_number(value):
        if value == 0:
            return "0"
        return f"{round(float(value), 6):.6f}".rstrip("0").rstrip(".")
    if isinstance(value, str):
        return f"«{value}»" if value else "—"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_fmt(item) for item in value) + "]"
    return str(value)


def _box_equal(before, after) -> bool:
    """Габариты равны, если совпадают по каждой из шести координат с тем же допуском."""
    try:
        old = [float(value) for value in before]
        new = [float(value) for value in after]
    except (TypeError, ValueError):
        return _equal(before, after)
    return len(old) == len(new) and all(_equal(a, b) for a, b in zip(old, new))


def _box_text(box) -> str:
    """Габарит текстом: размеры по осям и диапазоны координат (видно и размер, и перенос)."""
    try:
        x1, y1, z1, x2, y2, z2 = (float(value) for value in box)
    except (TypeError, ValueError):
        return _fmt(box)
    sizes = " × ".join(_fmt(hi - lo) for lo, hi in ((x1, x2), (y1, y2), (z1, z2)))
    ranges = ", ".join(f"{axis} {_fmt(lo)}…{_fmt(hi)}"
                       for axis, lo, hi in (("x", x1, x2), ("y", y1, y2), ("z", z1, z2)))
    return f"{sizes} мм ({ranges})"


def _label(path: str) -> str:
    """Название параметра элемента дерева по пути внутри элемента (`sketch.plane` -> «эскиз.плоскость»)."""
    return ".".join(_PARAM_LABELS.get(part, part) for part in path.split("."))


def _kind_suffix(kind) -> str:
    """Название вида элемента в скобках; у незнакомого вида скобок нет (лучше молчать, чем показать «thread»)."""
    label = _KIND_LABELS.get(str(kind or ""))
    return f" ({label})" if label else ""


# --- разбор сводки: свойства, переменные, дерево -----------------------------------------------------
def _mapping(value, where: str) -> dict:
    """Словарь из сводки; отсутствие даёт {}, а чужая структура это ошибка, а не «почти та же сводка»."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TypeError(f"сводка: {where} должен быть словарём, а не {type(value).__name__}")
    return value


def _sequence(value, where: str) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    raise TypeError(f"сводка: {where} должен быть списком, а не {type(value).__name__}")


def _variables(items) -> dict[str, dict]:
    """Переменные по имени (порядок как в сводке): `[{"name", "value", "note"}]`."""
    out: dict[str, dict] = {}
    for index, item in enumerate(_sequence(items, "variables")):
        if not isinstance(item, dict):
            raise TypeError(f"сводка: variables[{index}] должен быть словарём")
        name = str(item.get("name") or "").strip()
        if name:
            out[name] = item
    return out


def _tree(items) -> dict[str, dict]:
    """Элементы дерева по имени (порядок как в сводке): `[{"kind", "name", ...параметры}]`."""
    out: dict[str, dict] = {}
    for index, item in enumerate(_sequence(items, "tree")):
        if not isinstance(item, dict):
            raise TypeError(f"сводка: tree[{index}] должен быть словарём")
        out[str(item.get("name") or f"#{index + 1}")] = item
    return out


def _flat(prefix: str, value) -> dict[str, Any]:
    """Плоские значения вложенного словаря: `{"sketch.plane": "Плоскость XOY"}`."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key in sorted(value, key=str):
            out.update(_flat(f"{prefix}.{key}" if prefix else str(key), value[key]))
        return out
    return {prefix: value}


def _item_fields(item: dict) -> dict[str, Any]:
    """Параметры элемента дерева плоско: имя элемента это часть пути снаружи, поэтому оно пропускается."""
    fields: dict[str, Any] = {}
    keys = sorted(item, key=str)
    if "kind" in keys:                       # вид элемента читается первым
        keys.remove("kind")
        keys.insert(0, "kind")
    for key in keys:
        if key == "name":
            continue
        fields.update(_flat(str(key), item[key]))
    return fields


# --- различия сводок -------------------------------------------------------------------------------
def diff_summaries(a: dict | None, b: dict | None) -> list[Change]:
    """Различия двух сводок детали (`mkga.core.inspect3d.summarize`) списком `Change`.

    `a` это «было», `b` это «стало»; `None` значит, что файла не было (новый) или файл удалён. Порядок
    изменений устойчив: масса, объём, габарит, свойства (по алфавиту), переменные (по алфавиту), дерево
    (в порядке «стало», затем удалённые элементы). Сводка без различий даёт пустой список.
    """
    for value, where in ((a, "было"), (b, "стало")):
        if value is not None and not isinstance(value, dict):
            raise TypeError(f"сводка «{where}» должна быть словарём, а не {type(value).__name__}")
    if a is None and b is None:
        return []
    if a is None:
        name = b.get("file") or "—"
        return [Change(ADDED, "file", None, b.get("file"), f"новый файл: {name}")]
    if b is None:
        name = a.get("file") or "—"
        return [Change(REMOVED, "file", a.get("file"), None, f"удалён файл: {name}")]

    changes: list[Change] = []
    for field, label, unit in (("mass_g", "масса", " г"), ("volume_mm3", "объём", " мм³")):
        before, after = a.get(field), b.get(field)
        if not _equal(before, after):
            changes.append(Change(CHANGED, field, before, after,
                                  f"{label}: {_fmt(before)}{unit} → {_fmt(after)}{unit}"))

    before, after = a.get("bbox_mm"), b.get("bbox_mm")
    if not _box_equal(before, after):
        changes.append(Change(CHANGED, "bbox_mm", before, after,
                              f"габарит: {_box_text(before)} → {_box_text(after)}"))

    props_a, props_b = _mapping(a.get("props"), "props"), _mapping(b.get("props"), "props")
    for key in sorted(set(props_a) | set(props_b), key=str):
        before, after = props_a.get(key), props_b.get(key)
        if _equal(before, after):
            continue
        unit = _PROP_UNITS.get(key, "")
        label = _PROP_LABELS.get(key, key)
        changes.append(Change(CHANGED, f"props.{key}", before, after,
                              f"свойство «{label}»: {_fmt(before)}{unit} → {_fmt(after)}{unit}"))

    vars_a, vars_b = _variables(a.get("variables")), _variables(b.get("variables"))
    for name in sorted(set(vars_a) | set(vars_b)):
        old, new = vars_a.get(name), vars_b.get(name)
        field = f"variables.{name}"
        if old is None:
            note = new.get("note") or ""
            tail = f" ({note})" if note else ""
            changes.append(Change(ADDED, field, None, new.get("value"),
                                  f"добавлена переменная {name} = {_fmt(new.get('value'))}{tail}"))
            continue
        if new is None:
            changes.append(Change(REMOVED, field, old.get("value"), None,
                                  f"удалена переменная {name} (была {_fmt(old.get('value'))})"))
            continue
        before, after = old.get("value"), new.get("value")
        if not _equal(before, after):
            changes.append(Change(CHANGED, field, before, after,
                                  f"переменная {name}: {_fmt(before)} → {_fmt(after)}"))
        before, after = old.get("note"), new.get("note")
        if not _equal(before, after):
            changes.append(Change(CHANGED, f"{field}.note", before, after,
                                  f"примечание переменной {name}: {_fmt(before)} → {_fmt(after)}"))

    tree_a, tree_b = _tree(a.get("tree")), _tree(b.get("tree"))
    names = list(tree_b) + [name for name in tree_a if name not in tree_b]
    for name in names:
        old, new = tree_a.get(name), tree_b.get(name)
        field = f'tree["{name}"]'
        if old is None:
            changes.append(Change(ADDED, field, None, new,
                                  f"добавлен элемент «{name}»{_kind_suffix(new.get('kind'))}"))
            continue
        if new is None:
            changes.append(Change(REMOVED, field, old, None,
                                  f"удалён элемент «{name}»{_kind_suffix(old.get('kind'))}"))
            continue
        fields_a, fields_b = _item_fields(old), _item_fields(new)
        for path in sorted(set(fields_a) | set(fields_b)):
            before, after = fields_a.get(path), fields_b.get(path)
            if _equal(before, after):
                continue
            changes.append(Change(CHANGED, f"{field}.{path}", before, after,
                                  f"элемент «{name}»: {_label(path)} "
                                  f"{_fmt(before)} → {_fmt(after)}"))
    return changes


def format_changes(changes: Iterable[Change]) -> str:
    """Русский текст различий для окна и MCP: заголовок со счётом и строки с метками +, −, ~."""
    items = list(changes)
    if not items:
        return "Различий нет."
    counts = {kind: sum(1 for change in items if change.kind == kind) for kind in _KIND_ORDER}
    summary = ", ".join(f"{_KIND_NAMES[kind]} {counts[kind]}" for kind in _KIND_ORDER if counts[kind])
    lines = [f"Различия: {len(items)} ({summary})"]
    known = {kind: index for index, kind in enumerate(_KIND_ORDER)}
    for change in sorted(items, key=lambda item: known.get(item.kind, len(known))):
        lines.append(f"  {_MARKS.get(change.kind, '?')} {change.text}")
    return "\n".join(lines)


# --- различия рецептов -----------------------------------------------------------------------------
def _recipe_lines(text, name: str) -> tuple[list[str], str | None]:
    """Канонические строки рецепта (`recipe.parse` + `to_text`) или исходные строки и замечание."""
    if text is None:
        return [], None
    if not isinstance(text, str):
        raise TypeError(f"рецепт «{name}» должен быть текстом, а не {type(text).__name__}")
    try:
        return recipe.to_text(recipe.parse(text)).splitlines(), None
    except RecipeError as exc:
        return text.splitlines(), f"рецепт «{name}» не разобран: {exc}"


def diff_recipes(text_a: str | None, text_b: str | None, name_a: str = "было",
                 name_b: str = "стало") -> str:
    """Построчные различия двух рецептов (`unified diff`), `None` значит «рецепта не было».

    Тексты приводятся к каноническому виду `recipe.to_text`, поэтому порядок ключей и пробелы сами по себе
    различием не считаются. Если текст не разбирается, сравнивается он сам, а в начале появляется замечание:
    так неверный старый рецепт виден, а не исчезает молча.
    """
    lines_a, note_a = _recipe_lines(text_a, name_a)
    lines_b, note_b = _recipe_lines(text_b, name_b)
    notes = [(note + " — сравниваю исходный текст.") for note in (note_a, note_b) if note]
    diff = list(difflib.unified_diff(lines_a, lines_b, fromfile=name_a, tofile=name_b, n=3, lineterm=""))
    if not diff:
        same = (text_a or "") == (text_b or "")
        message = "Различий нет." if same else "Различий нет: рецепты совпадают в каноническом виде."
        return "\n".join(notes + [message])
    return "\n".join(notes + diff)


# --- картинки версий -------------------------------------------------------------------------------
def _version_name(name) -> str:
    """Имя файла версии внутри временной папки: только имя, всегда с суффиксом `.m3d`."""
    file_name = str(name).replace("\\", "/").split("/")[-1].strip()
    if not file_name:
        raise ValueError("у версии пустое имя файла")
    return file_name if file_name.lower().endswith(".m3d") else file_name + ".m3d"


def render_versions(kompas, versions: Sequence[tuple[str, bytes]], work_dir, fmt="png") -> list[bytes]:
    """Снять картинку каждой версии во временной папке и вернуть байты картинок.

    `versions`: пары (имя файла, байты версии) — например содержимое из git (`git show <id>:<путь>`).
    Каждая версия пишется в СВОЮ новую папку внутри `work_dir` под своим именем (с суффиксом `.m3d`),
    снимается `mkga.core.api5.render_image` (скрытое открытие, окно не показывается) через `BackupStore`
    внутри этой же папки, байты читаются, папка удаляется всегда (`shutil.rmtree` в `finally`).

    Рабочий файл пользователя не открывается и не меняется: во временную папку попадут только переданные
    байты, поэтому `work_dir` должен быть служебной папкой (в MCP это `work_dir`).
    """
    work = Path(work_dir).expanduser()
    work.mkdir(parents=True, exist_ok=True)
    suffix = ".jpg" if api5.format_code(fmt) == api5.JPG else ".png"   # формат проверяется здесь же
    images: list[bytes] = []
    for version in versions:
        if not isinstance(version, (tuple, list)) or len(version) != 2:
            raise ValueError(f"версия должна быть парой (имя файла, байты), а не {version!r}")
        name, data = version
        file_name = _version_name(name)
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise ValueError(f"версия «{file_name}»: нужны непустые байты файла (.m3d)")
        folder = Path(tempfile.mkdtemp(prefix="mkga-version-", dir=work))
        try:
            src = folder / file_name
            src.write_bytes(bytes(data))
            store = BackupStore(folder / "backups")
            with store.begin("vcs", f"Картинка версии {file_name}") as session:
                target = api5.render_image(kompas, src, folder / f"view{suffix}", fmt=fmt, session=session)
            images.append(target.read_bytes())
        finally:
            shutil.rmtree(folder, ignore_errors=True)   # папка версии не должна остаться даже при ошибке
    return images
