"""Чтение сборки КОМПАС в ведомость: покупные, стандартные изделия, профиль и подсборки.

Обход только для чтения. Состав сборки и подсборок читается через
:func:`mkga.core.assembly.summarize_assembly`, свойства и габарит деталей — через
:func:`mkga.core.inspect3d.summarize`. Документы, уже открытые пользователем, не закрываются.

Длина профиля: у детали каталога из наименования («..., длина 500 мм», шаблон `title_template` каталога),
затем свойство/переменная детали, затем наибольший габарит (строка помечается «проверьте», задача M04).
"""

from __future__ import annotations

import contextlib
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from mkga.core import com_iface, inspect3d
from mkga.core.assembly import summarize_assembly
from mkga.core.settings import Settings

MAX_DEPTH = 8

SECTION_NAMES = {
    5: "Документация",
    10: "Комплексы",
    15: "Сборочные единицы",
    20: "Детали",
    25: "Стандартные изделия",
    30: "Прочие изделия",
    35: "Материалы",
    40: "Комплекты",
}
KIND_NAMES = {
    "purchased": "Покупное изделие",
    "standard": "Стандартное изделие",
    "profile": "Профиль",
    "part": "Деталь",
    "assembly": "Сборочная единица",
}

_CATALOG_PROFILE = re.compile(
    r"^(?:Профиль(?:\s+алюминиевый)?|Уголок(?:\s+алюминиевый)?|"
    r"Рельс\s+(?:миниатюрной|профильной)\s+линейной\s+направляющей|"
    r"Винт\s+ходовой\s+трапецеидальный|Винт\s+трапецеидальный)\b",
    re.IGNORECASE,
)
_LENGTH_WORD = re.compile(r"длин|length|lenght", re.IGNORECASE)
#: Каталог пишет длину профиля в наименование: «{full_name} {size}, длина {length} мм[, {variant}]».
_CATALOG_TITLE_LENGTH = re.compile(r",\s*длина\s+(\d+(?:[.,]\d+)?)\s*мм\b")

# C08: укороченная деталь несёт заготовку в «Наименовании» как «(из M8 x 45)», а в «Примечании» как
# «Из M8 x 45, укоротить до 41». Для ведомости покупки нужна заготовка, а не фактическая длина.
_CUT_SIZE = r"[^\s,;()]*\d[^\s,;()]*"
_CUT_LABEL = rf"{_CUT_SIZE}\s*[xх]\s*\d+(?:[.,]\d+)?"
_CUT_FROM_TITLE = re.compile(r"\(\s*из\s+(" + _CUT_LABEL + r")\s*\)", re.IGNORECASE)
_CUT_FROM_NOTE = re.compile(r"\bиз\s+(" + _CUT_LABEL + r")", re.IGNORECASE)
_CUT_NOTE_CLAUSE = re.compile(
    r"\s*\bиз\s+" + _CUT_LABEL + r"(?:\s*,\s*укоротить\s+до\s+\d+(?:[.,]\d+)?)?", re.IGNORECASE)


# Крепёж без раздела спецификации в детали (модели из чужих библиотек): узнаём по наименованию со стандартом.
# Имена файлов бывают вида «- Шайба 6 DIN 125», с неразрывными пробелами и кириллической «М» (живой v25).
_STANDARD_NAME = re.compile(
    r"^[\s\-–]*(?:Винт|Болт|Гайка|Шайба|Шпилька|Штифт|Шплинт|Заклёпка|Заклепка|Кольцо|Шуруп|Саморез)\b"
    r".*\b(?:DIN|ISO|ГОСТ|GOST|ОСТ)\b", re.IGNORECASE)
_PROFILE_NAME = re.compile(r"^[\s\-–]*(?:Профиль|Конструкционный\s+профиль|Труба\s+профильная)\b",
                           re.IGNORECASE)
_EXECUTION = re.compile(r"-\d{1,3}$")


def clean_text(text: Any) -> str:
    """Неразрывные и прочие пробелы -> обычный пробел, лишние пробелы убраны."""
    return " ".join(str(text or "").replace("\xa0", " ").split())


def base_designation(designation: str | None) -> str:
    """Обозначение без номера исполнения: «АБВ.001-05» -> «АБВ.001»."""
    return _EXECUTION.sub("", clean_text(designation))


def looks_standard(*texts: Any) -> bool:
    """Похоже на стандартный крепёж по наименованию или имени файла (DIN, ISO, ГОСТ)."""
    return any(_STANDARD_NAME.search(clean_text(text)) for text in texts if text)


def looks_profile(*texts: Any) -> bool:
    """Наименование начинается с «Профиль» / «Конструкционный профиль»: длина потом по габариту с проверкой."""
    return any(_PROFILE_NAME.search(clean_text(text)) for text in texts if text)


def _items(value: Any) -> list:
    """Коллекция COM (Count/Item), кортеж, одиночный объект или None -> список."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    count = getattr(value, "Count", None)
    if count is not None and hasattr(value, "Item"):
        try:
            return [value.Item(i) for i in range(int(count))]
        except Exception:  # noqa: BLE001
            return []
    return [value]


def spec_sections(doc) -> dict[str, int]:
    """Разделы объектов спецификации сборки: ключ файла детали -> номер раздела.

    Живой v25 (11.12.2026): у моделей из чужих библиотек раздела в свойствах детали нет, он записан в
    объектах спецификации СБОРКИ: ``doc.SpecificationDescriptions.Item(i).BaseObjects``, у объекта ``Section``
    и ``Geometry`` (``IPart7`` с ``FileName``). Вложенные детали подсборок там тоже есть. Графы не читаются:
    так 800 объектов читаются за секунды, а не за полминуты.
    """
    found: dict[str, int] = {}
    try:
        descriptions = doc.SpecificationDescriptions
    except Exception:  # noqa: BLE001 - нет спецификации: раздел останется неизвестным
        return found
    for description in _items(descriptions):
        try:
            objects = description.BaseObjects
        except Exception:  # noqa: BLE001
            continue
        for obj in _items(objects):
            try:
                section = int(obj.Section)
                geometry = obj.Geometry
            except Exception:  # noqa: BLE001 - объект без раздела или без геометрии (документ, материал)
                continue
            for part in _items(geometry):
                try:
                    name = part.FileName
                except Exception:  # noqa: BLE001
                    continue
                if name:
                    found.setdefault(file_key(str(name)), section)
    return found


def parse_cut_from(text: Any) -> str | None:
    """«... (из M8 x 45)» или «Из M8 x 45, укоротить до 41» -> «M8 x 45»; иначе None."""
    value = str(text or "")
    match = _CUT_FROM_TITLE.search(value) or _CUT_FROM_NOTE.search(value)
    return " ".join(match.group(1).split()) if match else None


def purchase_name(name: str | None, cut_from: str | None = None) -> str:
    """Наименование для закупки: фактическая длина заменяется заготовкой, пометка «(из ...)» убирается."""
    text = str(name or "")
    cut = cut_from or parse_cut_from(text)
    if not cut:
        return text
    base = _CUT_NOTE_CLAUSE.sub("", _CUT_FROM_TITLE.sub("", text)).strip()
    match = re.match(r"^(.*?)\s*[xх]\s*(\d+(?:[.,]\d+)?)$", cut)
    if match:
        size, blank = match.group(1).strip(), match.group(2)
        pattern = re.compile(r"(" + re.escape(size) + r")\s*[xх]\s*\d+(?:[.,]\d+)?", re.IGNORECASE)
        found = list(pattern.finditer(base))
        if found:
            last = found[-1]
            return base[:last.start()] + f"{size} x {blank}" + base[last.end():]
    return f"{base} (заготовка {cut})" if base else f"заготовка {cut}"


@dataclass(frozen=True)
class BomRow:
    """Строка ведомости. Неизвестные поля остаются ``None`` и показываются как «—»."""

    designation: str | None
    name: str | None
    section: str | None
    material: str | None
    mass_kg: float | None
    quantity: int
    file: str
    kind: str
    cut_from: str | None = None       # заготовка из «(из M8 x 45)» (C08), иначе None
    purchase_name: str | None = None  # наименование для закупки (M8 x 45 вместо M8 x 41)
    source_name: str | None = None    # исходное наименование детали, если оно заменено заготовкой


@dataclass(frozen=True)
class ProfileRow:
    """Строка профиля; ``length_source``: ``catalog``, ``property`` или ``bbox``."""

    section_key: str
    material: str | None
    length_mm: float | None
    length_source: str
    needs_check: bool
    quantity: int
    file: str


@dataclass
class Bom:
    """Результат обхода сборки."""

    path: str
    rows: list[BomRow] = field(default_factory=list)
    profiles: list[ProfileRow] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def file_key(path: str | os.PathLike[str]) -> str:
    """Ключ файла для группировки: на Windows без учёта регистра, как в файловой системе."""
    try:
        text = str(Path(path).expanduser().resolve())
    except (OSError, ValueError):
        text = str(path)
    return text.casefold() if os.name == "nt" else text


def default_data_dir() -> Path:
    """Папка данных мода вне папки мода: ``%APPDATA%\\MKGA\\data\\bom`` (или XDG на Linux)."""
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "MKGA" / "data" / "bom"


class ProfileMarks:
    """Пометки «это профиль» в JSON-файле данных мода (не в папке мода и не в файлах пользователя).

    ``True`` — человек отметил деталь как профиль, ``False`` — явно снял пометку
    (в том числе с автоматически распознанного каталожного профиля).
    """

    def __init__(self, data_dir: str | Path):
        self.path = Path(data_dir) / "profiles.json"
        self._settings = Settings(self.path)

    def _items(self) -> dict[str, bool]:
        raw = self._settings.get("profiles", {})
        if not isinstance(raw, dict):
            return {}
        return {str(k): v for k, v in raw.items() if isinstance(v, bool)}

    def get(self, path: str | Path) -> bool | None:
        return self._items().get(file_key(path))

    def set(self, path: str | Path, is_profile: bool) -> None:
        items = self._items()
        items[file_key(path)] = bool(is_profile)
        self._settings.set("profiles", items)

    def as_dict(self) -> dict[str, bool]:
        return self._items()


def section_name(value: Any) -> str | None:
    """Номер раздела спецификации -> понятное название; неизвестное остаётся числом."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return str(value) if str(value).strip() else None
    return SECTION_NAMES.get(number, f"Раздел {number}")


def is_catalog_profile(name: str | None, title: str | None = None, file: str | None = None) -> bool:
    """Похоже ли имя/наименование/файл на профиль из каталога MKGA.

    В каталоге 0.16 нет отдельной пометки «профиль MKGA» и свойства длины, поэтому
    используются его шаблоны имён. Переименованную вручную деталь так не узнать —
    её можно отметить галочкой, пометка запомнится.
    """
    texts = [title or "", Path(file).stem if file else "", name or ""]
    for text in texts:
        text = str(text).strip()
        if not _CATALOG_PROFILE.match(text):
            continue
        if re.search(r",\s*длина\s+\d+(?:[.,]\d+)?\s*мм", text, re.IGNORECASE):
            return True
        if re.search(r"(?:\s+-\s+|\s+x\s+)\d+(?:[.,]\d+)?(?:\s|$)", text, re.IGNORECASE):
            return True
    return False


def profile_section_key(name: str | None, title: str | None = None, file: str | None = None,
                        designation: str | None = None) -> str:
    """Общий ключ сечения без длины и исполнения: «Профиль 20х20 - 1000» -> «Профиль 20х20»."""
    stem = Path(file).stem if file else ""
    for text in (stem, title or "", name or ""):
        text = str(text).strip()
        if not text:
            continue
        m = re.match(r"^(.*?),\s*длина\s+\d+(?:[.,]\d+)?\s*мм(?:\s*,.*)?$", text, re.IGNORECASE)
        if m:
            return m.group(1).strip()
        m = re.match(r"^(.*?)\s+-\s+\d+(?:[.,]\d+)?(?:\s+-.*)?$", text)
        if m:
            return m.group(1).strip()
        m = re.match(r"^(.*?)\s+x\s+\d+(?:[.,]\d+)?(?:\s+-.*)?$", text, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return base_designation(designation) or clean_text(name) or stem


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) and result > 0 else None


def _length_from_variables(summary: Mapping[str, Any]) -> tuple[float | None, bool]:
    """(длина, похоже на служебное поле каталога MKGA) из переменных детали."""
    for var in summary.get("variables") or ():
        if not isinstance(var, Mapping):
            continue
        label = f"{var.get('name', '')} {var.get('note', '')}"
        if not _LENGTH_WORD.search(label):
            continue
        value = _number(var.get("value"))
        if value is not None:
            return value, "mkga" in label.casefold()
    return None, False


def _length_from_properties_xml(xml: Any) -> tuple[float | None, bool]:
    """Длина из XML хранилища свойств (``IPropertyKeeper.Properties``), если свойство так называется."""
    if not isinstance(xml, str):
        return None, False
    for attrs_text in re.findall(r"<property\b([^>]*)>", xml, re.IGNORECASE | re.DOTALL):
        attrs = {k.casefold(): v for k, v in re.findall(r"([\w:.-]+)\s*=\s*[\"']([^\"']*)[\"']", attrs_text)}
        label = " ".join(attrs.get(k, "") for k in ("id", "name", "title"))
        if not _LENGTH_WORD.search(label):
            continue
        value = _number(attrs.get("value"))
        if value is not None:
            return value, "mkga" in label.casefold()
    return None, False


def _open_document(kompas, path: Path):
    for doc in inspect3d._documents(kompas):
        opened = inspect3d.document_path(doc)
        if opened is not None and file_key(opened) == file_key(path):
            return doc
    return None


def _properties_xml(kompas, path: Path) -> Any:
    """XML свойств детали, включая уже открытый документ (его не закрываем)."""
    src = Path(path).expanduser()
    if not src.is_file():
        return None
    if inspect3d.is_open(kompas, src):
        doc = _open_document(kompas, src)
        if doc is None:
            return None
        with contextlib.suppress(Exception):
            return com_iface.get(doc, "IPropertyKeeper", "Properties")
        return None
    active = inspect3d._active_document(kompas)
    doc = inspect3d._open_owned(kompas, src)
    try:
        xml = com_iface.get(doc, "IPropertyKeeper", "Properties")
    except BaseException:
        with contextlib.suppress(Exception):
            inspect3d._close_hidden(doc, src)
        raise
    inspect3d._close_hidden(doc, src)
    inspect3d._check_active(kompas, active, src)
    return xml


def _profile_length(kompas, path: str, summary: Mapping[str, Any], auto: bool,
                    name: str | None = None) -> tuple[float | None, str, bool]:
    """Длина профиля: наименование детали каталога, свойство/переменная, затем габарит."""
    props = summary.get("props") or {}
    match = _CATALOG_TITLE_LENGTH.search(name or "") if auto else None
    if match:
        return float(match.group(1).replace(",", ".")), "catalog", False
    for key in ("catalog_length_mm", "profile_length_mm", "mkga_length_mm"):
        value = _number(props.get(key))
        if value is not None:
            return value, "catalog" if auto else "property", False
    for key in ("length_mm", "length"):
        value = _number(props.get(key))
        if value is not None:
            return value, "property", False

    value, mkga_hint = _length_from_variables(summary)
    if value is None:
        try:
            xml_value, xml_mkga = _length_from_properties_xml(_properties_xml(kompas, Path(path)))
        except Exception:  # noqa: BLE001 - свойство длины необязательно: ниже останется габарит
            xml_value, xml_mkga = None, False
        value, mkga_hint = xml_value, xml_mkga
    if value is not None:
        source = "catalog" if auto and mkga_hint else "property"
        return value, source, False

    bbox = summary.get("bbox_mm")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 6:
        try:
            length = max(float(bbox[3]) - float(bbox[0]), float(bbox[4]) - float(bbox[1]),
                         float(bbox[5]) - float(bbox[2]))
        except (TypeError, ValueError):
            length = 0.0
        if math.isfinite(length) and length > 0:
            return length, "bbox", True
    return None, "bbox", True


@dataclass
class _Leaf:
    file: str
    name: str | None
    mass_g: float | None
    quantity: int = 0


class _Collector:
    def __init__(self, kompas, *, marks: ProfileMarks, max_depth: int, inspect_parts: bool = True):
        self.kompas = kompas
        self.marks = marks
        self.max_depth = max_depth
        self.inspect_parts = inspect_parts
        self.assemblies: dict[str, dict] = {}
        self.parts: dict[str, dict | None] = {}
        self.rows: dict[tuple[str, str], BomRow] = {}
        self.leaves: dict[str, _Leaf] = {}
        self.errors: list[str] = []
        self.parents: dict[str, list[str]] = {}          # ключ детали -> сборки, где она стоит (сначала верхняя)
        self.spec_maps: dict[str, dict[str, int]] = {}
        self.top: str | None = None
        self.profile_bases: set[str] = set()

    def error(self, text: str) -> None:
        if text not in self.errors:
            self.errors.append(text)

    def assembly(self, path: str | Path) -> dict:
        src = Path(path).expanduser()
        key = file_key(src)
        if key in self.assemblies:
            return self.assemblies[key]
        if inspect3d.is_open(self.kompas, src):
            doc = _open_document(self.kompas, src)
            if doc is not None:
                from mkga.core import assembly as assembly_core
                summary = assembly_core._read_assembly(self.kompas, src, doc)
                self.assemblies[key] = summary
                return summary
        summary = summarize_assembly(self.kompas, src)
        self.assemblies[key] = summary
        return summary

    def spec_map(self, path: str | Path) -> dict[str, int]:
        """Разделы объектов спецификации сборки (кэш на файл). Открытый пользователем документ не закрывается."""
        src = Path(path).expanduser()
        key = file_key(src)
        if key in self.spec_maps:
            return self.spec_maps[key]
        found: dict[str, int] = {}
        try:
            if inspect3d.is_open(self.kompas, src):
                doc = _open_document(self.kompas, src)
                found = spec_sections(doc) if doc is not None else {}
            elif src.is_file():
                active = inspect3d._active_document(self.kompas)
                doc = inspect3d._open_owned(self.kompas, src)
                try:
                    found = spec_sections(doc)
                finally:
                    with contextlib.suppress(Exception):
                        inspect3d._close_hidden(doc, src)
                inspect3d._check_active(self.kompas, active, src)
        except Exception as exc:  # noqa: BLE001 - без разделов сборки останутся разделы деталей и имена
            self.error(f"{src.name}: не удалось прочитать спецификацию сборки ({exc})")
        self.spec_maps[key] = found
        return found

    def assembly_section(self, leaf_file: str) -> int | None:
        """Раздел детали по объектам спецификации: сначала верхняя сборка, затем сборка, где деталь стоит."""
        key = file_key(leaf_file)
        owners = ([self.top] if self.top else []) + self.parents.get(key, [])
        for owner in dict.fromkeys(owners):
            section = self.spec_map(owner).get(key)
            if section is not None:
                return section
        return None

    def part(self, path: str | Path) -> dict | None:
        src = Path(path).expanduser()
        key = file_key(src)
        if key in self.parts:
            return self.parts[key]
        if not src.is_file():
            self.error(f"Файл компонента не найден: {src}")
            self.parts[key] = None
            return None
        try:
            if inspect3d.is_open(self.kompas, src):
                doc = _open_document(self.kompas, src)
                summary = inspect3d._read_summary(self.kompas, src, doc) if doc is not None else None
            else:
                summary = inspect3d.summarize(self.kompas, src)
        except Exception as exc:  # noqa: BLE001 - один битый компонент не должен ронять всю ведомость
            self.error(f"{src.name}: не удалось прочитать свойства ({exc})")
            summary = None
        self.parts[key] = summary
        return summary

    def add_row(self, row: BomRow) -> None:
        key = (row.kind, file_key(row.file) if row.file else f"name:{row.name or ''}")
        old = self.rows.get(key)
        self.rows[key] = row if old is None else BomRow(
            old.designation, old.name, old.section, old.material, old.mass_kg,
            old.quantity + row.quantity, old.file, old.kind,
            old.cut_from, old.purchase_name, old.source_name)

    def add_assembly_row(self, file: str, name: str | None, quantity: int) -> dict | None:
        try:
            summary = self.assembly(file)
        except Exception as exc:  # noqa: BLE001 - битая подсборка остаётся строкой с пустыми полями
            self.error(f"{Path(file).name}: не удалось прочитать подсборку ({exc})")
            summary = None
        props = (summary or {}).get("props") or {}
        mass = (summary or {}).get("mass_g")
        row = BomRow(
            designation=props.get("marking") or None,
            name=props.get("title") or name or None,
            section="Сборочные единицы",
            material=None,
            mass_kg=float(mass) / 1000.0 if isinstance(mass, (int, float)) else None,
            quantity=quantity,
            file=file,
            kind="assembly",
        )
        self.add_row(row)
        return summary

    def walk(self, path: str | Path, multiplier: int, stack: frozenset[str], depth: int) -> None:
        src = Path(path).expanduser()
        try:
            summary = self.assembly(src)
        except Exception as exc:  # noqa: BLE001 - вложенная сборка: ошибка в список, верхний уровень падает
            if depth == 0:
                raise
            self.error(f"{src.name}: не удалось прочитать сборку ({exc})")
            return
        parent = src.parent
        for comp in (summary or {}).get("components") or ():
            if not isinstance(comp, Mapping):
                continue
            raw_file = str(comp.get("file") or "")
            file = raw_file
            if raw_file and not Path(raw_file).is_absolute():
                file = str(parent / raw_file)
            name = str(comp.get("name") or "") or None
            mass = comp.get("mass_g")
            if file.lower().endswith(".a3d"):
                self.add_assembly_row(file, name, multiplier)
                if not file:
                    self.error(f"{src.name}: у компонента-подсборки не указан файл")
                    continue
                key = file_key(file)
                if key in stack:
                    self.error(f"Циклическая ссылка на подсборку: {file}")
                    continue
                if depth + 1 >= self.max_depth:
                    self.error(f"Превышена глубина вложенности {self.max_depth}: {file}")
                    continue
                self.walk(file, multiplier, stack | {key}, depth + 1)
                continue
            key = file_key(file) if file else f"name:{name or ''}"
            leaf = self.leaves.get(key)
            if leaf is None:
                leaf = _Leaf(file=file, name=name, mass_g=float(mass) if isinstance(mass, (int, float)) else None)
                self.leaves[key] = leaf
            leaf.quantity += multiplier
            if file:
                owners = self.parents.setdefault(file_key(file), [])
                if str(src) not in owners:
                    owners.append(str(src))
            if leaf.mass_g is None and isinstance(mass, (int, float)):
                leaf.mass_g = float(mass)

    def finish(self) -> None:
        # Исполнения профиля (АБВ.001-01 ...) часто без наименования: профилем считается всё семейство
        # обозначения, если хотя бы одна деталь в нём названа «Профиль ...».
        for leaf in self.leaves.values():
            summary = self.part(leaf.file) if self.inspect_parts and leaf.file else None
            props = (summary or {}).get("props") or {}
            name = props.get("title") or leaf.name
            if looks_profile(name, Path(leaf.file).stem if leaf.file else ""):
                base = base_designation(props.get("marking"))
                if base:
                    self.profile_bases.add(base)
        for leaf in self.leaves.values():
            self._add_leaf(leaf)

    def _add_leaf(self, leaf: _Leaf) -> None:
        summary = self.part(leaf.file) if self.inspect_parts and leaf.file else None
        props = (summary or {}).get("props") or {}
        name = props.get("title") or leaf.name
        designation = props.get("marking") or None
        material = props.get("material") or None
        spec = props.get("spec_section")
        try:
            spec_number = int(spec) if spec is not None and not isinstance(spec, bool) else None
        except (TypeError, ValueError):
            spec_number = None
        if spec_number is None and leaf.file and self.inspect_parts:
            spec_number = self.assembly_section(leaf.file)
            if spec_number is not None:
                spec = spec_number
        stem = Path(leaf.file).stem if leaf.file else ""
        if spec_number is None and looks_standard(name, stem):
            spec_number = spec = 25
        mass = (summary or {}).get("mass_g")
        if not isinstance(mass, (int, float)):
            mass = leaf.mass_g
        mass_kg = float(mass) / 1000.0 if isinstance(mass, (int, float)) else None
        auto = is_catalog_profile(name, file=leaf.file)
        generic = not auto and spec_number not in (25, 30) and (
            looks_profile(name, stem) or (bool(designation) and base_designation(designation) in self.profile_bases))
        marked = self.marks.get(leaf.file) if leaf.file else None
        profile = (auto or generic) if marked is None else marked
        if profile:
            kind = "profile"
        elif spec_number == 25:
            kind = "standard"
        elif spec_number == 30:
            kind = "purchased"
        else:
            kind = "part"
        cut_from = parse_cut_from(name)
        if cut_from is None:
            for key in ("note", "comment", "description"):
                cut_from = parse_cut_from(props.get(key))
                if cut_from:
                    break
        if cut_from is None and isinstance(summary, Mapping):
            cut_from = parse_cut_from(summary.get("properties_xml"))
        if cut_from is None and spec_number == 25 and leaf.file and self.inspect_parts:
            # Свойство «Примечание» лежит в XML хранилища свойств; для стандартных изделий его можно прочитать
            # тем же скрытым открытием, что и длину профиля. Наименование с «(из ...)» остаётся основным форматом.
            try:
                cut_from = parse_cut_from(_properties_xml(self.kompas, Path(leaf.file)))
            except Exception:  # noqa: BLE001 - примечание необязательно: без него остаётся наименование
                cut_from = None
        source_name = name if cut_from else None
        buy_name = purchase_name(name, cut_from) if cut_from else None
        row_name = buy_name if cut_from and not profile else name
        self.add_row(BomRow(designation, row_name, section_name(spec), material, mass_kg,
                            leaf.quantity, leaf.file, kind, cut_from, buy_name, source_name))
        if profile:
            length, source, needs_check = _profile_length(
                self.kompas, leaf.file, summary or {}, auto, name) if self.inspect_parts else (None, "bbox", True)
            key = profile_section_key(name, file=leaf.file, designation=designation)
            old_profiles = getattr(self, "_profiles", None)
            if old_profiles is None:
                old_profiles = self._profiles = {}
            pkey = file_key(leaf.file) if leaf.file else f"name:{name or ''}"
            old = old_profiles.get(pkey)
            if old is None:
                old_profiles[pkey] = ProfileRow(key, material, length, source, needs_check,
                                                leaf.quantity, leaf.file)
            else:
                old_profiles[pkey] = ProfileRow(old.section_key, old.material, old.length_mm,
                                                old.length_source, old.needs_check,
                                                old.quantity + leaf.quantity, old.file)


def collect_assembly(kompas, path, *, data_dir: str | Path | None = None,
                     marks: ProfileMarks | None = None, max_depth: int = MAX_DEPTH,
                     inspect_parts: bool = True) -> Bom:
    """Обойти сборку ``path`` и вернуть ведомость (только чтение).

    Повторы одной и той же подсборки учитываются через multiplicity: количество
    деталей внутри умножается на число вхождений подсборки. Циклы и превышение
    ``max_depth`` не роняют обход, а попадают в ``Bom.errors``.
    """
    if marks is None:
        marks = ProfileMarks(data_dir if data_dir is not None else default_data_dir())
    collector = _Collector(kompas, marks=marks, max_depth=max_depth, inspect_parts=inspect_parts)
    src = Path(path).expanduser()
    collector.top = str(src)
    collector.walk(src, 1, frozenset({file_key(src)}), 0)
    collector.finish()
    return Bom(str(src), list(collector.rows.values()),
               list(getattr(collector, "_profiles", {}).values()), collector.errors)


def _load_cutting():
    try:
        from . import cutting
    except ImportError:
        return None
    return cutting


def cutting_available() -> bool:
    """Есть ли модуль раскроя (его пишет отдельная задача M04)."""
    return _load_cutting() is not None


def cut_groups(profile_rows: Iterable[ProfileRow], settings_by_section: Mapping[str, Any] | None = None
               ) -> dict[str, Any]:
    """Раскроить профиль: одна единица количества = один ``Piece``.

    Группировка идёт по сечению и материалу. Ключ результата обычно ``section_key``;
    если у одного сечения разные материалы, к ключу добавляется материал.
    """
    cutting = _load_cutting()
    if cutting is None:
        raise RuntimeError("Модуль раскроя mkga_bom.cutting не установлен")
    settings_by_section = settings_by_section or {}
    grouped: dict[tuple[str, str], list[ProfileRow]] = {}
    for row in profile_rows:
        if row.quantity <= 0:
            continue
        grouped.setdefault((row.section_key, row.material or ""), []).append(row)

    materials: dict[str, set[str]] = {}
    for section, material in grouped:
        materials.setdefault(section, set()).add(material)

    plans: dict[str, Any] = {}
    for (section, material), rows in grouped.items():
        key = section if len(materials.get(section, ())) <= 1 else f"{section} / {material or 'без материала'}"
        settings = settings_by_section.get(key)
        if settings is None:
            settings = settings_by_section.get(section)
        if settings is None:
            settings = cutting.CutSettings()
        elif isinstance(settings, Mapping):
            settings = cutting.CutSettings(**dict(settings))
        pieces = []
        problems = []
        for row in rows:
            label = f"{section}: {Path(row.file).name if row.file else row.section_key}"
            length = _number(row.length_mm)
            if length is None:
                problems.append(f"{label}: длина не определена, кусок не передан в раскрой")
                continue
            for _ in range(int(row.quantity)):
                pieces.append(cutting.Piece(length, label))
        plan = cutting.plan_cuts(pieces, settings)
        for problem in problems:
            plan.errors.append(problem)
        plans[key] = plan
    return plans