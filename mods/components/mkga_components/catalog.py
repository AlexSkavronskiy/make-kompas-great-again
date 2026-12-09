"""Каталог метизов: загрузка таблиц стандартов (встроенных и пользовательских), проверка и имена деталей.

Один стандарт это один JSON-файл `data/standards/<id>.json` (формат: docs/ADDING_PARTS.md в папке мода):

    {
      "id": "din-912",                  латиница, цифры, дефис; уникален
      "category": "screws",             папка в дереве (data/categories.json)
      "number": "DIN 912",              обозначение стандарта, идёт в имя детали
      "aliases": ["ISO 4762"],          аналоги (только для справки в окне)
      "kind_name": "Винт",              короткое имя: идёт в имя ФАЙЛА («Винт DIN 912 - M8 x 25»)
      "full_name": "Винт с ...",        полное имя: идёт в «Наименование» детали
      "section": "standard",            standard: «Стандартные изделия»; other: «Прочие изделия»
      "shape": "cap_screw",             форма (mkga_components/shapes.py)
      "lengths": [8, 10, 12, ...],      ряд длин (если у формы есть длина)
      "classes": ["8.8", "12.9"],       необязательно: классы прочности (выбор добавляет класс в имя)
      "source": "откуда размеры",       ОБЯЗАТЕЛЬНО
      "verified": false,                сверено ли с оригиналом стандарта человеком
      "sizes": {"M8": {"d": 8, "P": 1.25, "dk": 13, ..., "lmin": 12, "lmax": 120}, ...}
    }

Необязательные поля для деталей, которые заказывают «в размер» (например профиль, режется на нужную длину):

      "length_free": {"min": 10, "max": 6000, "default": 1000, "presets": [100, 500, 1000]}
          любая длина от min до max (мм); presets это подсказки в списке; ряд «lengths» тогда не нужен
      "variants": {"label": "Покрытие", "values": [{"name": "серебристый", "color": "#C8CBCF", "specularity": 0.1}, ...]}
          обязательный выбор из списка (первый по умолчанию); добавляется в имя, цвет красит деталь в КОМПАС
      "material": {"name": "AlMgSi 6060 T6", "density": 2.7}
          материал детали (плотность в г/см3); без него остаётся материал КОМПАС по умолчанию (сталь)
      "hide_default_variant": true
          первый вариант в имя детали не пишется (имя «Т-гайка M5 паз 6», а для остальных «... - никель»)
      "file_template": "{kind_name} {size} - {length}[ - {variant}]"
      "title_template": "{full_name} {size}, длина {length} мм[, {variant}]"
          свои шаблоны имён (поля: kind_name, number, full_name, size, length, variant); текст в [квадратных скобках]
          пропадает, если одно из полей внутри пустое

Размеры строки таблицы: все числа в мм; `lmin`/`lmax` ограничивают ряд длин для этого типоразмера.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping

from . import shapes

SECTION_NAMES = {"standard": "Стандартные изделия", "other": "Прочие изделия"}

# Шаг крупной метрической резьбы по ISO 261 (d, P): для своего диаметра, которого нет в таблице стандарта.
COARSE_PITCH = [(1, 0.25), (1.2, 0.25), (1.4, 0.3), (1.6, 0.35), (1.8, 0.35), (2, 0.4), (2.2, 0.45), (2.5, 0.45), (3, 0.5),
                (3.5, 0.6), (4, 0.7), (5, 0.8), (6, 1.0), (7, 1.0), (8, 1.25), (10, 1.5), (12, 1.75), (14, 2.0), (16, 2.0),
                (18, 2.5), (20, 2.5), (22, 2.5), (24, 3.0), (27, 3.0), (30, 3.5), (33, 3.5), (36, 4.0), (39, 4.0), (42, 4.5),
                (45, 4.5), (48, 5.0), (52, 5.0), (56, 5.5), (60, 5.5), (64, 6.0)]
# Формы, у которых есть диаметр, и ключ диаметра в таблице: для них можно задать свой диаметр (размеры условные).
CUSTOM_DIAMETER_KEY = {"cap_screw": "d", "csk_screw": "d", "button_screw": "d", "flange_button_screw": "d", "hex_bolt": "d",
                       "set_screw": "d", "cyl_slot_screw": "d", "csk_slot_screw": "d", "nut_hex": "d", "nut_nyloc": "d",
                       "nut_square": "d", "washer_flat": "d1", "washer_spring": "d1", "pin_dowel": "d"}
CUSTOM_DIAMETER_SPAN = (0.5, 2.0)     # свой диаметр: от 0,5 наименьшего до 2 наибольшего диаметра таблицы


def coarse_pitch(d: float) -> float:
    """Шаг крупной метрической резьбы для диаметра d (по ближайшему меньшему диаметру ряда ISO 261)."""
    pitch = COARSE_PITCH[0][1]
    for dd, pp in COARSE_PITCH:
        if dd <= d + 1e-9:
            pitch = pp
    return pitch
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
_BAD_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|]')


def fmt_number(x: float) -> str:
    """25 -> «25», 2.5 -> «2,5» (запятая по русскому оформлению)."""
    text = f"{x:.4f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def size_display(label: str) -> str:
    """«M2.5» -> «M2,5»."""
    return label.replace(".", ",")


def size_length_label(size: str, length: float) -> str:
    """«M8», 45 -> «M8 x 45»: размер заготовки в именах и примечании (C08)."""
    return f"{size_display(size)} x {fmt_number(length)}"


def safe_filename(text: str) -> str:
    """Имя файла: без символов, запрещённых в Windows, и без хвостовых точек и пробелов."""
    text = text.replace("/", "⁄")      # дробь G1/8 в имени файла: «⁄» (U+2044) выглядит как косая черта и разрешена в Windows
    return _BAD_FILENAME_CHARS.sub("_", text).strip(" .")


@dataclass(frozen=True)
class Variant:
    """Вариант исполнения (например покрытие профиля): имя в имени детали и цвет."""

    name: str
    color: tuple[int, int, int] | None = None
    specularity: float = 0.8
    shininess: float = 0.8
    material: tuple[str, float] | None = None     # (название, плотность г/см3): заменяет материал стандарта


_OPTIONAL_GROUP = re.compile(r"\[([^\[\]]*)\]")


def render_template(template: str, **fields: str) -> str:
    """Подставить поля в шаблон имени; группа в [квадратных скобках] пропадает, если в ней есть пустое поле."""
    def group(m: re.Match) -> str:
        names = re.findall(r"\{(\w+)\}", m.group(1))
        return m.group(1) if all(fields.get(n) for n in names) else ""

    text = _OPTIONAL_GROUP.sub(group, template)
    return re.sub(r"\{(\w+)\}", lambda m: fields.get(m.group(1), ""), text)


@dataclass(frozen=True)
class Names:
    file_stem: str   # «Винт DIN 912 - M8 x 25»
    title: str       # «Наименование»: полное имя
    cut_from: str = ""   # «M8 x 45», если длина делается обрезкой стандартной (C08)


@dataclass(frozen=True)
class Standard:
    id: str
    category: str
    number: str
    kind_name: str
    full_name: str
    section: str
    shape: str
    sizes: Mapping[str, Mapping[str, float]]
    lengths: tuple[float, ...] = ()
    classes: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    source: str = ""
    verified: bool = False
    notes: str = ""
    origin: str = "builtin"          # builtin | user
    path: Path | None = field(default=None, compare=False)
    # Исходные (number, kind_name, full_name), если пользователь переименовал стандарт у себя; иначе None.
    defaults: tuple[str, str, str] | None = field(default=None, compare=False)
    length_free: tuple[float, float] | None = None          # (min, max): любая длина в этих пределах
    length_default: float | None = None
    variants: tuple[Variant, ...] = ()
    variant_label: str = "Исполнение"
    file_template: str = ""
    title_template: str = ""
    material: tuple[str, float] | None = None
    hide_default_variant: bool = False        # первый вариант (например «цинк») в имя детали не пишется
    subcategory: str = ""                      # подгруппа внутри папки (data/categories.json), пусто: сразу в папке

    @property
    def is_renamed(self) -> bool:
        return self.defaults is not None

    @property
    def shape_obj(self) -> shapes.Shape:
        return shapes.SHAPES[self.shape]

    @property
    def has_length(self) -> bool:
        return self.shape_obj.has_length

    @property
    def section_name(self) -> str:
        return SECTION_NAMES[self.section]

    @property
    def size_labels(self) -> list[str]:
        return list(self.sizes)

    def dims(self, size: str) -> dict[str, float]:
        """Размеры типоразмера для формы (без служебных lmin/lmax)."""
        if size in self.sizes:
            return {k: v for k, v in self.sizes[size].items() if k not in ("lmin", "lmax")}
        label = self.accepts_size(size)
        if label is None:
            raise KeyError(f"типоразмера {size} нет в {self.number}")
        if label in self.sizes:
            return self.dims(label)
        return self.interpolated_dims(self.parse_diameter(label))

    # --- свои диаметры (размеры условные) --------------------------------------------------------------------
    @property
    def diameter_key(self) -> str | None:
        return CUSTOM_DIAMETER_KEY.get(self.shape)

    @property
    def supports_custom_diameter(self) -> bool:
        """Можно ли ввести свой диаметр: у формы есть диаметр, таблица не из резьб с мелким шагом (в метках нет «x»)."""
        return (self.diameter_key is not None and len(self.sizes) >= 2
                and not any("x" in k.lower() or "х" in k.lower() for k in self.sizes))

    def _label_prefix(self) -> str:
        m = re.match(r"^\D*", next(iter(self.sizes)))
        return m.group(0) if m else ""

    def parse_diameter(self, text: str) -> float | None:
        """«M7», «7», «Ø6,5» -> число; иначе None."""
        m = re.match(r"^\s*[^\d\s]*\s*(\d+(?:[.,]\d+)?)\s*$", str(text))
        return float(m.group(1).replace(",", ".")) if m else None

    def _row_diameters(self) -> list[tuple[float, str]]:
        key = self.diameter_key
        return sorted((float(row[key]), label) for label, row in self.sizes.items() if key in row)

    def accepts_size(self, text: str) -> str | None:
        """Приводит введённый размер к метке: из таблицы или, если можно, своей («M7»). None: размер недопустим."""
        raw = str(text).strip()
        if not raw:
            return None
        norm = raw.replace(",", ".")
        if norm in self.sizes:
            return norm
        if not self.supports_custom_diameter:
            return None
        d = self.parse_diameter(raw)
        diameters = self._row_diameters()
        if d is None or not diameters:
            return None
        for dd, label in diameters:
            if abs(dd - d) < 1e-9:
                return label
        lo, hi = diameters[0][0] * CUSTOM_DIAMETER_SPAN[0], diameters[-1][0] * CUSTOM_DIAMETER_SPAN[1]
        if not lo <= d <= hi:
            return None
        return f"{self._label_prefix()}{d:g}"

    def is_custom_size(self, size: str) -> bool:
        return size not in self.sizes

    def _row_for(self, size: str) -> Mapping[str, float]:
        """Строка таблицы для типоразмера; для своего диаметра строка ближайшего по диаметру (пределы длин)."""
        if size in self.sizes:
            return self.sizes[size]
        d = self.parse_diameter(size)
        diameters = self._row_diameters()
        if d is None or not diameters:
            raise KeyError(size)
        return self.sizes[min(diameters, key=lambda x: abs(x[0] - d))[1]]

    def interpolated_dims(self, d: float) -> dict[str, float]:
        """Размеры для своего диаметра: линейно между соседними типоразмерами (за краями по двум крайним), шаг по ISO 261."""
        key = self.diameter_key
        rows = self._row_diameters()
        if key is None or len(rows) < 2:
            raise KeyError("свой диаметр не поддерживается")
        lower = [r for r in rows if r[0] <= d]
        upper = [r for r in rows if r[0] >= d]
        if lower and upper:
            (d0, l0), (d1, l1) = lower[-1], upper[0]
            if d0 == d1:
                return self.dims(l0)
        elif upper:                                     # меньше наименьшего: по двум наименьшим
            (d0, l0), (d1, l1) = rows[0], rows[1]
        else:                                           # больше наибольшего: по двум наибольшим
            (d0, l0), (d1, l1) = rows[-2], rows[-1]
        r0, r1 = self.dims(l0), self.dims(l1)
        t = (d - d0) / (d1 - d0)
        out: dict[str, float] = {}
        for k in r0:
            if k not in r1:
                continue
            v = r0[k] + t * (r1[k] - r0[k])
            if v <= 0:                                  # экстраполяция ушла в минус: пропорционально ближайшему размеру
                near = r0 if abs(d - d0) <= abs(d - d1) else r1
                v = near[k] * d / (d0 if near is r0 else d1)
            out[k] = round(v, 3)
        out[key] = d
        if "P" in out:
            out["P"] = coarse_pitch(d)
        return out

    def lengths_for(self, size: str) -> list[float]:
        """Допустимые длины для типоразмера: ряд стандарта в пределах lmin..lmax строки."""
        if not self.has_length:
            return []
        row = self._row_for(size)
        lo, hi = row.get("lmin", float("-inf")), row.get("lmax", float("inf"))
        if self.length_free is not None:
            lo, hi = max(lo, self.length_free[0]), min(hi, self.length_free[1])
        return [l for l in self.lengths if lo <= l <= hi]

    def length_ok(self, size: str, length: float) -> bool:
        """Допустима ли длина: из ряда стандарта или (для деталей «в размер») любая в пределах length_free."""
        rng = self.length_range(size)
        if rng is not None:
            return rng[0] <= length <= rng[1]
        return length in self.lengths_for(size)

    def custom_length_cap(self) -> float:
        """Наибольшая длина, которую можно ввести вручную (в таблице стандарта её может не быть)."""
        return max(1000.0, 1.5 * max(self.lengths, default=0.0))

    def length_range(self, size: str) -> tuple[float, float] | None:
        """Пределы свободной длины для типоразмера (None: длины только из ряда)."""
        if self.length_free is None:
            return None
        row = self._row_for(size)
        return (max(row.get("lmin", float("-inf")), self.length_free[0]),
                min(row.get("lmax", float("inf")), self.length_free[1]))

    @property
    def variant_names(self) -> list[str]:
        return [v.name for v in self.variants]

    def variant(self, name: str | None) -> Variant | None:
        for v in self.variants:
            if v.name == name:
                return v
        return None

    def blank_length(self, size: str, length: float | None) -> float | None:
        """Длина стандартной заготовки, из которой режется своя длина (C08).

        Берётся наименьшая длина ряда ``L0 >= L``. Для стандартной длины, детали «в размер»
        (`length_free`) и своего диаметра заготовки нет: возвращается None. Если в ряду нет
        длины не меньше L, заготовки тоже нет (её не из чего сделать).
        """
        if length is None or not self.has_length or self.length_free is not None:
            return None
        if not isinstance(length, (int, float)) or isinstance(length, bool) or length <= 0:
            return None
        if self.is_custom_size(size):
            return None
        lengths = self.lengths_for(size)
        if not lengths or length in lengths:
            return None
        return next((value for value in lengths if value >= length), None)

    # Псевдонимы: длина заготовки числом и подпись «M8 x 45» (поле шаблона {cut_from}).
    def cut_from_length(self, size: str, length: float | None) -> float | None:
        return self.blank_length(size, length)

    def cut_from(self, size: str, length: float | None) -> str:
        """«M8 x 45», если своя длина делается обрезкой стандартной; иначе пустая строка."""
        blank = self.blank_length(size, length)
        return "" if blank is None else size_length_label(size, blank)

    def cut_note(self, size: str, length: float | None) -> str:
        """Строка для свойства «Примечание»: «Из M8 x 45, укоротить до 41»."""
        cut_from = self.cut_from(size, length)
        if not cut_from or length is None:
            return ""
        return f"Из {cut_from}, укоротить до {fmt_number(length)}"

    def cut_hint(self, size: str, length: float | None) -> str:
        """Подсказка под длиной в окне: «Нестандартная длина: делается из M8 x 45, обрезать до 41 мм»."""
        cut_from = self.cut_from(size, length)
        if not cut_from or length is None:
            return ""
        return f"Нестандартная длина: делается из {cut_from}, обрезать до {fmt_number(length)} мм"

    def names(self, size: str, length: float | None = None, strength: str | None = None,
              variant: str | None = None) -> Names:
        cut_from = self.cut_from(size, length)
        if self.file_template or self.title_template:
            if self.hide_default_variant and variant and self.variants and variant == self.variants[0].name:
                variant = None
            size_text = size_display(size)
            fields = dict(kind_name=self.kind_name, number=self.number, full_name=self.full_name,
                          size=size_text, size_a=size_text.split(" ", 1)[0],
                          size_b=size_text.split(" ", 1)[1] if " " in size_text else "",
                          length=fmt_number(length) if length is not None else "", variant=variant or strength or "",
                          cut_from=cut_from)
            file_t = self.file_template or "{kind_name} {number} - {size}[ x {length}][ - {variant}]"
            title_t = self.title_template or ("{full_name} {number} - {size}[ x {length}][ - {variant}]"
                                              "[ (из {cut_from})]")
            return Names(safe_filename(render_template(file_t, **fields)), render_template(title_t, **fields),
                         cut_from)
        if variant:
            strength = variant
        tail = f" - {size_display(size)}"
        if length is not None:
            tail += f" x {fmt_number(length)}"
        if strength:
            tail += f" - {strength}"
        title = f"{self.full_name} {self.number}{tail}"
        if cut_from:
            title += f" (из {cut_from})"
        return Names(safe_filename(f"{self.kind_name} {self.number}{tail}"), title, cut_from)

    def volume(self, size: str, length: float | None = None) -> float:
        return self.shape_obj.volume(self.dims(size), length)


@dataclass
class Catalog:
    standards: dict[str, Standard] = field(default_factory=dict)
    categories: list[tuple[str, str]] = field(default_factory=list)   # (id, название) в порядке показа
    subcategories: dict[str, list[tuple[str, str]]] = field(default_factory=dict)   # папка -> [(id, название)] в порядке показа
    problems: list[str] = field(default_factory=list)                 # что не загрузилось и почему
    name_overrides: dict[str, dict[str, str]] = field(default_factory=dict)   # свои имена стандартов (id -> поля)

    def subgroups(self, category: str, standards: list[Standard]) -> list[tuple[str, str, list[Standard]]]:
        """Разбить стандарты папки по подгруппам: [(id, название, стандарты)] в порядке показа; стандарты без подгруппы
        возвращаются под id \"\" в конце (показываются прямо в папке). Неизвестная подгруппа показывается под своим id."""
        order = list(self.subcategories.get(category, []))
        known = {sid for sid, _ in order}
        for s in standards:
            if s.subcategory and s.subcategory not in known:
                order.append((s.subcategory, s.subcategory))
                known.add(s.subcategory)
        out = [(sid, name, [s for s in standards if s.subcategory == sid]) for sid, name in order]
        out = [item for item in out if item[2]]
        rest = [s for s in standards if not s.subcategory]
        if rest:
            out.append(("", "", rest))
        return out

    def in_category(self, category: str) -> list[Standard]:
        return sorted((s for s in self.standards.values() if s.category == category), key=lambda s: s.number)

    def search(self, text: str) -> list[Standard]:
        """Поиск по обозначению, аналогам и названию (без учёта регистра)."""
        q = text.strip().lower()
        if not q:
            return list(self.standards.values())
        return [s for s in self.standards.values()
                if q in " ".join((s.number, s.full_name, s.kind_name, *s.aliases)).lower()]


# --- проверка и загрузка --------------------------------------------------------------------------------
def validate(data: object) -> list[str]:
    """Список ошибок описания стандарта (пустой список: всё хорошо)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["файл должен содержать объект JSON {...}"]
    for key in ("id", "category", "number", "kind_name", "full_name", "section", "shape", "source", "sizes"):
        if key not in data:
            errors.append(f"нет поля «{key}»")
    if errors:
        return errors
    if not isinstance(data["id"], str) or not _ID_RE.match(data["id"]):
        errors.append("«id»: латиница в нижнем регистре, цифры и дефис, 2–40 символов")
    if data["section"] not in SECTION_NAMES:
        errors.append("«section»: standard или other")
    shape = shapes.SHAPES.get(data["shape"])
    if shape is None:
        errors.append(f"«shape»: нет формы «{data['shape']}», доступны: {', '.join(shapes.SHAPES)}")
    if not str(data["source"]).strip():
        errors.append("«source»: укажите, откуда взяты размеры")
    sizes = data["sizes"]
    if not isinstance(sizes, dict) or not sizes:
        errors.append("«sizes»: нужна непустая таблица типоразмеров")
        return errors
    lengths = data.get("lengths", [])
    free = data.get("length_free")
    free_range: tuple[float, float] | None = None
    if free is not None:
        ok_free = (isinstance(free, dict)
                   and all(isinstance(free.get(k), (int, float)) and not isinstance(free.get(k), bool) for k in ("min", "max"))
                   and 0 < free["min"] < free["max"])
        if not ok_free:
            errors.append("«length_free»: нужны числа min и max, 0 < min < max")
        else:
            free_range = (float(free["min"]), float(free["max"]))
            presets = free.get("presets", [])
            if (not isinstance(presets, list) or list(presets) != sorted(set(presets))
                    or not all(isinstance(x, (int, float)) and free["min"] <= x <= free["max"] for x in presets)):
                errors.append("«length_free.presets»: длины по возрастанию без повторов, в пределах min..max")
    if "variants" in data:
        errors += _validate_variants(data["variants"])
    mat = data.get("material")
    if mat is not None and not (isinstance(mat, dict) and isinstance(mat.get("name"), str) and mat["name"].strip()
                                and isinstance(mat.get("density"), (int, float)) and 0.1 <= mat["density"] <= 25):
        errors.append("«material»: нужен объект {\"name\": ..., \"density\": г/см3}")
    for key in ("file_template", "title_template"):
        if key in data and not isinstance(data[key], str):
            errors.append(f"«{key}»: должна быть строка")
    if "subcategory" in data and not isinstance(data["subcategory"], str):
        errors.append("«subcategory»: должна быть строка (id подгруппы из categories.json)")
    if shape is not None and shape.has_length and free_range is None:
        if not lengths or not all(isinstance(x, (int, float)) and x > 0 for x in lengths):
            errors.append("«lengths»: нужен ряд положительных длин")
        elif list(lengths) != sorted(set(lengths)):
            errors.append("«lengths»: длины по возрастанию без повторов")
    for label, row in sizes.items():
        if not isinstance(row, dict):
            errors.append(f"«{label}»: строка таблицы должна быть объектом")
            continue
        bad = [k for k, v in row.items() if isinstance(v, bool) or not isinstance(v, (int, float))]
        if bad:
            errors.append(f"«{label}»: значения должны быть числами ({', '.join(bad)})")
            continue
        if shape is None:
            continue
        probe = None
        if shape.has_length and free_range is not None:
            lo, hi = max(row.get("lmin", 0), free_range[0]), min(row.get("lmax", 1e9), free_range[1])
            if lo > hi:
                errors.append(f"«{label}»: пределы lmin..lmax не пересекаются с length_free")
                continue
            probe = lo
        elif shape.has_length:
            ok = [l for l in lengths if row.get("lmin", 0) <= l <= row.get("lmax", 1e9)]
            if not ok:
                errors.append(f"«{label}»: в пределах lmin..lmax нет ни одной длины из «lengths»")
                continue
            probe = ok[0]
        dims = {k: v for k, v in row.items() if k not in ("lmin", "lmax")}
        try:
            shape.check(dims, probe)
        except shapes.ShapeError as e:
            errors.append(f"«{label}»: {e}")
    return errors


_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _validate_variants(v: object) -> list[str]:
    if not isinstance(v, dict) or not isinstance(v.get("values"), list) or not v["values"]:
        return ["«variants»: нужен объект {\"label\": ..., \"values\": [{\"name\": ...}, ...]}"]
    errors = []
    names = []
    for i, item in enumerate(v["values"], 1):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            errors.append(f"«variants.values[{i}]»: нужно непустое имя")
            continue
        names.append(item["name"])
        if "color" in item and not (isinstance(item["color"], str) and _COLOR_RE.match(item["color"])):
            errors.append(f"«variants.values[{i}].color»: цвет вида #RRGGBB")
        for k in ("specularity", "shininess"):
            if k in item and not (isinstance(item[k], (int, float)) and 0 <= item[k] <= 1):
                errors.append(f"«variants.values[{i}].{k}»: число от 0 до 1")
        mat = item.get("material")
        if mat is not None and not (isinstance(mat, dict) and isinstance(mat.get("name"), str) and mat["name"].strip()
                                    and isinstance(mat.get("density"), (int, float)) and 0.1 <= mat["density"] <= 25):
            errors.append(f"«variants.values[{i}].material»: нужен объект {{\"name\": ..., \"density\": г/см3}}")
    if len(set(names)) != len(names):
        errors.append("«variants»: имена вариантов не должны повторяться")
    return errors


def _parse_variants(v: dict | None) -> tuple[str, tuple[Variant, ...]]:
    if not v:
        return "Исполнение", ()
    out = []
    for item in v["values"]:
        color = None
        if item.get("color"):
            h = item["color"].lstrip("#")
            color = (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
        mat = item.get("material")
        out.append(Variant(item["name"], color, float(item.get("specularity", 0.8)), float(item.get("shininess", 0.8)),
                           (mat["name"], float(mat["density"])) if mat else None))
    return str(v.get("label", "Исполнение")), tuple(out)


def _from_data(data: dict, origin: str, path: Path | None) -> Standard:
    free = data.get("length_free")
    label, variants = _parse_variants(data.get("variants"))
    return Standard(
        id=data["id"], category=data["category"], number=data["number"], kind_name=data["kind_name"],
        full_name=data["full_name"], section=data["section"], shape=data["shape"],
        sizes={k: dict(v) for k, v in data["sizes"].items()},
        lengths=tuple(data.get("lengths") or (free.get("presets", ()) if free else ())), classes=tuple(data.get("classes", ())),
        aliases=tuple(data.get("aliases", ())), source=data["source"], verified=bool(data.get("verified", False)),
        notes=data.get("notes", ""), origin=origin, path=path,
        length_free=(float(free["min"]), float(free["max"])) if free else None,
        length_default=float(free["default"]) if free and "default" in free else None,
        variants=variants, variant_label=label, file_template=data.get("file_template", ""),
        title_template=data.get("title_template", ""),
        material=(str(data["material"]["name"]), float(data["material"]["density"])) if data.get("material") else None,
        hide_default_variant=bool(data.get("hide_default_variant", False)), subcategory=str(data.get("subcategory", "")))


def load_standard_file(path: Path, origin: str = "builtin") -> Standard:
    """Прочитать и проверить один файл. Ошибки: ValueError с понятным текстом."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as e:
        raise ValueError(f"{path.name}: не удалось прочитать ({e})") from e
    errors = validate(data)
    if errors:
        raise ValueError(f"{path.name}: " + "; ".join(errors))
    return _from_data(data, origin, path)


NAME_KEYS = ("number", "kind_name", "full_name")


def parse_name_overrides(text: str) -> dict[str, dict[str, str]]:
    """Свои имена из текста файла names.json: {id: {number, kind_name, full_name}}; лишнее и пустое отбрасывается."""
    try:
        raw = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as e:
        raise ValueError(f"names.json: не удалось прочитать ({e})") from e
    if not isinstance(raw, dict):
        raise ValueError("names.json: ожидался объект {id стандарта: {...}}")
    result: dict[str, dict[str, str]] = {}
    for std_id, fields in raw.items():
        if not isinstance(fields, dict):
            continue
        clean = {k: v.strip() for k, v in fields.items() if k in NAME_KEYS and isinstance(v, str) and v.strip()}
        if clean:
            result[str(std_id)] = clean
    return result


def serialize_name_overrides(overrides: Mapping[str, Mapping[str, str]]) -> str:
    return json.dumps({k: dict(v) for k, v in sorted(overrides.items()) if v}, ensure_ascii=False, indent=2) + "\n"


def read_name_overrides(path: Path | None) -> dict[str, dict[str, str]]:
    if path is None or not Path(path).is_file():
        return {}
    return parse_name_overrides(Path(path).read_text(encoding="utf-8-sig"))


def apply_name_overrides(catalog: Catalog, overrides: Mapping[str, Mapping[str, str]]) -> None:
    """Подставить свои имена в стандарты каталога (исходные значения запоминаются для сброса)."""
    for std_id, fields in overrides.items():
        std = catalog.standards.get(std_id)
        if std is None:
            continue
        changes = {k: v for k, v in fields.items() if k in NAME_KEYS and v and v != getattr(std, k)}
        if changes:
            catalog.standards[std_id] = replace(std, defaults=(std.number, std.kind_name, std.full_name), **changes)
    catalog.name_overrides = {k: dict(v) for k, v in overrides.items() if k in catalog.standards}


def load_catalog(builtin_dir: Path, user_dir: Path | None = None, names_file: Path | None = None) -> Catalog:
    """Загрузить встроенные стандарты и (если есть) пользовательские. Плохой файл не ломает каталог.

    Пользовательский стандарт с тем же id заменяет встроенный (так можно поправить таблицу у себя).
    """
    catalog = Catalog()
    cats_file = builtin_dir / "categories.json"
    try:
        for item in json.loads(cats_file.read_text(encoding="utf-8-sig")):
            catalog.categories.append((item["id"], item["name"]))
            catalog.subcategories[item["id"]] = [(sub["id"], sub["name"]) for sub in item.get("subcategories", [])]
    except (OSError, ValueError, KeyError, TypeError) as e:
        catalog.problems.append(f"categories.json: {e}")
    sources = [(builtin_dir / "standards", "builtin")]
    if user_dir is not None:
        sources.append((user_dir, "user"))
    for folder, origin in sources:
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            try:
                std = load_standard_file(path, origin)
            except ValueError as e:
                catalog.problems.append(str(e))
                continue
            if std.id in catalog.standards and origin == "user":
                catalog.problems.append(f"{path.name}: заменяет встроенный стандарт «{std.id}»")
            catalog.standards[std.id] = std
    known = {cid for cid, _ in catalog.categories}
    for std in catalog.standards.values():
        if std.category not in known:     # неизвестная папка: показываем отдельно, а не теряем стандарт
            catalog.categories.append((std.category, std.category))
            known.add(std.category)
    try:
        apply_name_overrides(catalog, read_name_overrides(names_file))
    except (OSError, ValueError) as e:
        catalog.problems.append(f"свои имена не применены: {e}")
    return catalog
