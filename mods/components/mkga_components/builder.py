"""Создание детали из стандарта: имя, построение, спецификация, сверка объёма, сохранение, открытие.

Единая точка для окна и для тестов. Файлы пользователя меняются только через сессию отката
(`ctx.session`): новая деталь это «создан файл», существующая замена это «изменён файл» со снимком.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from mkga.core.model3d import SPEC_OTHER, SPEC_STANDARD, Part

from .catalog import Standard, fmt_number, safe_filename, size_display
from .shapes import ShapeError, shorten_thread_dims, thread_after_cut


class BuildError(RuntimeError):
    """Деталь создать не удалось (текст понятен пользователю)."""


class _NoZeroThread:
    """Обёртка детали для построения: нулевая резьба (после обрезки не осталось) в КОМПАС не передаётся.

    Нужна для форм из отдельных модулей, которые не знают про C08; остальные вызовы делегируются детали.
    """

    def __init__(self, part):
        self._part = part

    def __getattr__(self, name):
        return getattr(self._part, name)

    def __enter__(self):
        return self._part.__enter__()

    def __exit__(self, *exc):
        return self._part.__exit__(*exc)

    def thread(self, radius, length=None, **kwargs):
        if length is not None and length <= 0:
            return None
        return self._part.thread(radius, length, **kwargs)


@dataclass(frozen=True)
class Request:
    standard: Standard
    size: str
    length: float | None
    folder: Path
    strength: str | None = None
    variant: str | None = None   # вариант исполнения (например покрытие профиля)
    open_after: bool = True
    allow_custom: bool = False    # разрешены размеры не из таблицы стандарта (свой диаметр или длина), с предупреждением
    overwrite: bool = False      # разрешено ли заменить существующий файл (со снимком для отката)
    file_stem: str | None = None  # своё имя файла (без .m3d) вместо рассчитанного по стандарту
    title: str | None = None      # своё «Наименование» вместо рассчитанного
    overrides: Mapping[str, float] | None = None   # свои значения отдельных размеров формы поверх таблицы (C05)
    mark_nonstandard: bool = True  # с overrides: пометка «(нестандартный размер)» в рассчитанных имени файла и «Наименовании»

    @property
    def cut_from_length(self) -> float | None:
        """Стандартная заготовка, из которой режется своя длина (None: длины по таблице или её не из чего сделать)."""
        size = self.standard.accepts_size(self.size) or self.size
        return self.standard.blank_length(size, self.length)

    @property
    def cut_from(self) -> str:
        """Заготовка для поля шаблона и MCP: «M8 x 45», пусто, если обрезки нет."""
        size = self.standard.accepts_size(self.size) or self.size
        return self.standard.cut_from(size, self.length)

    @property
    def note(self) -> str:
        """Строка для будущего свойства «Примечание»: «Из M8 x 45, укоротить до 41»."""
        size = self.standard.accepts_size(self.size) or self.size
        return self.standard.cut_note(size, self.length)


@dataclass(frozen=True)
class Plan:
    """Что будет сделано: имена, путь, существует ли файл."""

    file_stem: str
    title: str
    path: Path
    exists: bool
    section: str
    size: str = ""                       # метка типоразмера (из таблицы или своя)
    nonstandard: tuple[str, ...] = ()    # чем размер отличается от стандарта (пусто: всё по таблице)
    dims: Mapping[str, float] = field(default_factory=dict)   # размеры формы для построения (таблица и свои правки)
    cut_from: str = ""                    # «M8 x 45», если деталь режется из стандартной заготовки (C08)
    cut_from_length: float | None = None  # длина заготовки L0 (None: обрезки нет)
    note: str = ""                        # «Из M8 x 45, укоротить до 41» для свойства «Примечание»


@dataclass(frozen=True)
class Result:
    path: Path
    title: str
    volume_mm3: float
    expected_mm3: float
    opened: bool
    cut_from: str = ""                    # «M8 x 45», если деталь режется из стандартной заготовки
    cut_from_length: float | None = None  # длина заготовки L0
    note: str = ""                        # строка для свойства «Примечание»


NONSTANDARD_MARK = " (нестандартный размер)"
RESERVED_KEYS = ("lmin", "lmax")


def editable_keys(std: Standard, size: str) -> list[str]:
    """Размеры формы, которые можно поправить вручную: числовые размеры строки, у которых есть расшифровка на чертеже."""
    from .drawing import LEGENDS
    dims = std.dims(size)
    keys: list[str] = []
    for _letter, _meaning, key in LEGENDS.get(std.shape, []):
        value = dims.get(key)
        if key and key not in keys and key not in RESERVED_KEYS and isinstance(value, (int, float))                 and not isinstance(value, bool):
            keys.append(key)
    return keys


def apply_overrides(std: Standard, size: str, overrides: Mapping[str, float] | None) -> tuple[dict[str, float], list[str]]:
    """Размеры типоразмера с правками поверх таблицы и список изменений («dk = 14 мм (по таблице 13)»).

    Правки, совпадающие с таблицей, не считаются изменением. Ключ не из `editable_keys` или не число > 0 это BuildError.
    """
    dims = std.dims(size)
    changes: list[str] = []
    if not overrides:
        return dims, changes
    allowed = editable_keys(std, size)
    for key, value in overrides.items():
        if key not in allowed:
            raise BuildError(f"размер {key} нельзя изменить у {std.number}"
                             + (f" (можно: {', '.join(allowed)})" if allowed else ""))
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise BuildError(f"размер {key}: нужно число больше нуля, получено {value!r}")
        if math.isclose(float(value), float(dims[key]), rel_tol=0.0, abs_tol=1e-9):
            continue
        changes.append(f"{key} = {fmt_number(value)} мм (по таблице {fmt_number(dims[key])})")
        dims[key] = float(value)
    return dims, changes


def plan(req: Request) -> Plan:
    """Проверить запрос и рассчитать имена и путь (без КОМПАСа и без записи)."""
    std = req.standard
    size = std.accepts_size(req.size)
    if size is None:
        raise BuildError(f"в {std.number} нет типоразмера {req.size}")
    nonstandard: list[str] = []
    if std.is_custom_size(size):
        if not req.allow_custom:
            raise BuildError(f"в {std.number} нет типоразмера {size}")
        nonstandard.append(f"диаметр {size_display(size)} есть не в таблице {std.number}: остальные размеры (головка, ключ, "
                           f"высота) рассчитаны по соседним типоразмерам, это условные значения")
    length = req.length
    if std.has_length:
        if length is None:
            raise BuildError("выберите длину")
        if not std.length_ok(size, length):
            rng = std.length_range(size)
            if rng is None and req.allow_custom and 0 < length <= std.custom_length_cap():
                nonstandard.append(f"длины {fmt_number(length)} мм нет в ряду {std.number} для {size_display(size)}")
                lengths = std.lengths_for(size)
                if std.blank_length(size, length) is None and lengths and length > lengths[-1]:
                    longest = size_display(size) + " x " + fmt_number(lengths[-1])
                    nonstandard.append(f"из стандартного винта не сделать, длиннее {longest}")
            else:
                hint = (f"допустимо от {rng[0]:g} до {rng[1]:g} мм" if rng else
                        f"её нет в ряду стандарта (своя длина до {std.custom_length_cap():g} мм)")
                raise BuildError(f"длина {length:g} мм недопустима для {size_display(size)} по {std.number}: {hint}")
    else:
        length = None
    if req.strength and req.strength not in std.classes:
        raise BuildError(f"класс прочности {req.strength} не предусмотрен для {std.number}")
    dims, changes = apply_overrides(std, size, req.overrides)
    if changes:
        nonstandard.append(f"свои размеры не из таблицы {std.number}: {'; '.join(changes)}")
    try:
        std.shape_obj.check(dims, length)
    except ShapeError as e:
        raise BuildError(str(e)) from e
    if not req.folder.is_dir():
        raise BuildError(f"папки нет: {req.folder}")
    variant = req.variant
    if std.variants:
        variant = variant or std.variant_names[0]             # по умолчанию первый вариант
        if variant not in std.variant_names:
            raise BuildError(f"{std.variant_label.lower()}: выберите из списка ({', '.join(std.variant_names)})")
    elif variant:
        raise BuildError(f"у {std.number} нет вариантов исполнения")
    cut_from_length = std.blank_length(size, length)
    cut_from = std.cut_from(size, length)
    if cut_from_length is not None:
        left = thread_after_cut(dims, length, cut_from_length)
        if left == 0.0:
            nonstandard.append("после обрезки резьбы не останется")
    names = std.names(size, length, req.strength, variant)
    file_stem, title = names.file_stem, names.title
    cut_shown = bool(cut_from) and cut_from in title
    if changes and req.mark_nonstandard and not cut_shown:
        file_stem, title = safe_filename(file_stem + NONSTANDARD_MARK), title + NONSTANDARD_MARK
    if req.file_stem is not None:
        file_stem = safe_filename(req.file_stem.removesuffix(".m3d"))
        if not file_stem:
            raise BuildError("имя файла пустое")
    if req.title is not None:
        title = req.title.strip()
        if not title:
            raise BuildError("«Наименование» пустое")
    path = req.folder / f"{file_stem}.m3d"
    return Plan(file_stem, title, path, path.exists(), std.section_name, size, tuple(nonstandard), dims,
                cut_from, cut_from_length, std.cut_note(size, length))


def create_part(ctx, req: Request) -> Result:
    """Построить деталь в КОМПАС, сверить объём с расчётом и сохранить через сессию отката."""
    p = plan(req)
    if p.exists and not req.overwrite:
        raise BuildError(f"файл уже есть: {p.path.name}. Подтвердите замену (старый вариант сохранится в истории).")
    std = req.standard
    length = req.length if std.has_length else None
    dims = (shorten_thread_dims(dict(p.dims), length, p.cut_from_length)
            if p.cut_from_length is not None else dict(p.dims))
    shape = std.shape_obj
    expected = shape.volume(dims, length)
    kompas = ctx.kompas()
    with Part.new(kompas) as part:
        shape.build(_NoZeroThread(part) if p.cut_from_length is not None else part, dims, length)
        variant = std.variant(req.variant or (std.variant_names[0] if std.variants else None))
        material = variant.material if variant is not None and variant.material is not None else std.material
        if material is not None:
            part.set_properties(material=material[0], density=material[1])
        if variant is not None and variant.color is not None:
            part.set_color(variant.color, specularity=variant.specularity, shininess=variant.shininess)
        part.set_title(p.title)
        if p.note:
            try:
                part.set_note(p.note)
            except Exception as e:  # noqa: BLE001 - «Примечание» не главное: имя уже несёт «(из ...)»
                log = getattr(ctx, "log", None)
                if callable(log):
                    log(f"«Примечание» не записано ({e}); заготовка указана в «Наименовании».")
        if std.section == "standard":
            part.set_object_type("Стандартное изделие")
            part.set_spec_section(SPEC_STANDARD)      # раздел 25: так деталь попадает в «Стандартные изделия» сборки
        else:
            part.set_spec_section(SPEC_OTHER)         # раздел 30: «Прочие изделия»
        got = part.verify_volume(expected, shape.volume_tol)
        if shape.verify is not None:
            shape.verify(part, dims, length)
        with ctx.session(f"Создать деталь «{p.file_stem}»") as session:
            part.save_as(session, p.path)
    opened = False
    if req.open_after:
        kompas.open_document(p.path, visible=True)
        opened = True
    return Result(p.path, p.title, got, expected, opened, p.cut_from, p.cut_from_length, p.note)
