"""Наборы крепежа (M03, шаг 2): набор деталей по порядку, общий диаметр, высоты опорных граней и посадочные места.

Набор это список деталей снизу вверх по оси отверстия, например «т-гайка, шайба, винт». Одна деталь
(`FastenerSet.seat`, по умолчанию нижняя) ложится на выбранную плоскость, детали выше неё стоят над плоскостью,
ниже — под ней (т-гайка под стенкой профиля). У детали может быть зазор до следующей детали выше
(`FastenerItem.gap`, например толщина стенки 5 мм между т-гайкой и шайбой). В наборе не больше одного винта или
болта. Логика без КОМПАС: размеры и имена берутся из каталога.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Mapping, Sequence

from .catalog import Standard, fmt_number


class SetError(ValueError):
    """Ошибка набора (текст понятен человеку)."""


@dataclass(frozen=True)
class FastenerItem:
    """Одна деталь набора: стандарт каталога, типоразмер и (для винтов) длина."""

    standard: str          # id стандарта каталога («din-912»)
    size: str              # типоразмер («M8»)
    length: float | None = None   # длина винта/болта; у шайб и гаек её нет
    gap: float = 0.0       # зазор до следующей детали выше, мм (например стенка профиля между т-гайкой и шайбой)

    def to_dict(self) -> dict:
        out: dict = {"standard": self.standard, "size": self.size}
        if self.length is not None:
            out["length"] = self.length
        if self.gap:
            out["gap"] = self.gap
        return out

    @classmethod
    def from_dict(cls, data: Mapping) -> "FastenerItem":
        length = data.get("length")
        return cls(str(data["standard"]), str(data["size"]), float(length) if length is not None else None,
                   float(data.get("gap", 0.0) or 0.0))


@dataclass(frozen=True)
class FastenerSet:
    """Именованный набор крепежа: детали в порядке расстановки."""

    name: str
    items: tuple[FastenerItem, ...] = ()
    seat: int = 0          # номер детали (снизу, с 0), которая ложится на выбранную плоскость

    def to_dict(self) -> dict:
        out: dict = {"name": self.name, "items": [i.to_dict() for i in self.items]}
        if self.seat:
            out["seat"] = self.seat
        return out

    @classmethod
    def from_dict(cls, data: Mapping) -> "FastenerSet":
        items = tuple(FastenerItem.from_dict(i) for i in data.get("items", ()))
        return cls(str(data["name"]), items, int(data.get("seat", 0) or 0))


#: Ключ размера опорной высоты по форме. Высоты читаются из shapes.py: у винтов это высота головки «k»,
#: у шайб толщина («h» у плоской, «s» у пружинной), у гаек полная высота («m» у обычной, «h» у самоконтрящейся).
_BEARING_KEY = {
    "cap_screw": "k",             # DIN 912, DIN 7984
    "button_screw": "k",          # ISO 7380-1
    "flange_button_screw": "k",   # ISO 7380-2
    "hex_bolt": "k",              # DIN 933
    "washer_flat": "h",           # DIN 125 A, DIN 9021
    "washer_spring": "s",         # DIN 127 B
    "nut_hex": "m",               # DIN 934
    "nut_nyloc": "h",             # DIN 985
}

#: Формы, которые в этой версии ставить нельзя (с понятной причиной).
_UNSUPPORTED = {
    "csk_screw": "потайной винт садится заподлицо и требует конического потая; в этой версии он не ставится",
    "csk_slot_screw": "потайной винт садится заподлицо и требует конического потая; в этой версии он не ставится",
}


#: Формы, у которых тело стоит НЕ от y = 0 вниз (см. shapes.py): (низ, верх) по оси OY детали в долях размера.
#: Гайки DIN 934 и т-гайки выдавливаются симметрично от XOZ («middle»), самоконтрящаяся гайка поднимается
#: буртиком до h - m/2, у т-гайки «молоток» тело от y = 0 до h - hb, а шейка hb уходит выше в паз профиля.
def _extent_special(shape: str, dims: Mapping[str, float]) -> tuple[float, float] | None:
    if shape == "nut_hex":
        return -dims["m"] / 2.0, dims["m"] / 2.0
    if shape == "nut_nyloc":
        return -dims["m"] / 2.0, dims["h"] - dims["m"] / 2.0
    if shape in ("t_nut", "romb_nut", "plate_nut2"):
        return -dims["h"] / 2.0, dims["h"] / 2.0
    if shape == "hammer_nut":
        return 0.0, dims["h"] - dims.get("hb", 0.0)
    return None


#: Т-гайки: ставятся под стенкой профиля (опорная сторона вверх, к стенке).
_EXTRA_SHAPES = {"t_nut": "h", "romb_nut": "h", "plate_nut2": "h", "hammer_nut": "h"}


def extent(standard: Standard, dims: Mapping[str, float], length: float | None) -> tuple[float, float]:
    """(низ, верх) опорной части детали по оси OY её файла, мм: в стопке деталь занимает этот отрезок.

    У винта это головка (-k, 0), стержень уходит ниже и в стопке места не занимает."""
    shape = standard.shape
    if shape in _UNSUPPORTED:
        raise SetError(f"{standard.number}: {_UNSUPPORTED[shape]}")
    key = _BEARING_KEY.get(shape) or _EXTRA_SHAPES.get(shape)
    if key is None or key not in dims:
        raise SetError(f"у формы «{shape}» стандарта {standard.number} не известно, какая грань опорная "
                       f"(добавьте форму в sets._BEARING_KEY)")
    special = _extent_special(shape, dims)
    if special is not None:
        return float(special[0]), float(special[1])
    return -float(dims[key]), 0.0


def bearing_height(standard: Standard, dims: Mapping[str, float], length: float | None) -> float:
    """Высота детали в стопке (между её нижней и верхней опорными гранями), по форме стандарта."""
    low, high = extent(standard, dims, length)
    return high - low


def is_screw(standard: Standard) -> bool:
    """Винт или болт (у детали есть длина): в наборе такой может быть только один."""
    return bool(standard.has_length)


def with_diameter(standards: Mapping[str, Standard], fastener_set: FastenerSet, diameter: str) -> FastenerSet:
    """Тот же набор, но все детали переведены на общий диаметр (например «M8»).

    У винтов длина сохраняется, если есть в новом типоразмере, иначе берётся ближайшая из ряда.
    Если у стандарта нет такого диаметра — понятная ошибка.
    """
    items = []
    for item in fastener_set.items:
        std = standards.get(item.standard)
        if std is None:
            raise SetError(f"в наборе есть стандарт «{item.standard}», которого нет в каталоге")
        size = std.accepts_size(diameter)
        if size is None:                       # «M5 паз 6»: тот же паз, другой диаметр, иначе любой паз
            rest = re.sub(r"^M[\d.,]+", "", item.size)
            size = std.accepts_size(diameter + rest) or next(
                (z for z in std.size_labels if re.match(rf"^{re.escape(diameter)}(\s|$)", z)), None)
        if size is None:
            raise SetError(f"в {std.number} нет диаметра {diameter}")
        length = item.length
        if std.has_length and length is not None:
            if not std.length_ok(size, length):
                lengths = std.lengths_for(size)
                if not lengths:
                    raise SetError(f"для {std.number} {size} нет ни одной допустимой длины")
                length = min(lengths, key=lambda x: abs(x - length))
        elif not std.has_length:
            length = None
        items.append(replace(item, size=size, length=length))
    return FastenerSet(fastener_set.name, tuple(items), fastener_set.seat)


def resolve(standards: Mapping[str, Standard], fastener_set: FastenerSet
            ) -> list[tuple[Standard, str, dict[str, float], float | None]]:
    """Для каждой детали набора: (стандарт, типоразмер, размеры, длина) с проверкой."""
    out = []
    check(standards, fastener_set)
    for item in fastener_set.items:
        std = standards.get(item.standard)
        if std is None:
            raise SetError(f"в наборе есть стандарт «{item.standard}», которого нет в каталоге")
        size = std.accepts_size(item.size)
        if size is None:
            raise SetError(f"в {std.number} нет типоразмера {item.size}")
        length = item.length
        if std.has_length:
            if length is None:
                raise SetError(f"для {std.number} {size} нужна длина винта")
            if not std.length_ok(size, length):
                raise SetError(f"длина {length:g} мм недопустима для {std.number} {size}")
        else:
            length = None
        out.append((std, size, std.dims(size), length))
    return out


def check(standards: Mapping[str, Standard], fastener_set: FastenerSet) -> None:
    """Правила набора без размеров: один винт или болт, верная деталь на плоскости, зазоры не меньше нуля."""
    items = fastener_set.items
    if items and not 0 <= fastener_set.seat < len(items):
        raise SetError("не выбрана деталь, которая ложится на плоскость")
    screws = [i for i in items if (std := standards.get(i.standard)) is not None and is_screw(std)]
    if len(screws) > 1:
        raise SetError("в наборе может быть только один винт или болт")
    for item in items:
        if not 0.0 <= item.gap <= 1000.0:
            raise SetError(f"зазор {item.gap:g} мм вне допустимого (от 0 до 1000 мм)")


def supported(standard: Standard) -> bool:
    """Можно ли ставить деталь этого стандарта в набор: у формы известна опорная часть (см. _BEARING_KEY)."""
    return standard.shape in _BEARING_KEY or standard.shape in _EXTRA_SHAPES


def positions(standards: Mapping[str, Standard], fastener_set: FastenerSet) -> list[tuple[float, float]]:
    """Низ и верх опорной части каждой детали над выбранной плоскостью, мм (снизу вверх; ниже плоскости < 0).

    Деталь `seat` стоит низом на плоскости; выше неё детали встают друг на друга (с зазором `gap` нижней),
    ниже — висят под ней: верх детали на `gap` ниже низа следующей."""
    resolved = resolve(standards, fastener_set)
    heights = [bearing_height(std, dims, length) for std, _size, dims, length in resolved]
    k = fastener_set.seat
    bottoms = [0.0] * len(resolved)
    for i in range(k + 1, len(resolved)):
        bottoms[i] = bottoms[i - 1] + heights[i - 1] + fastener_set.items[i - 1].gap
    for i in range(k - 1, -1, -1):
        bottoms[i] = bottoms[i + 1] - fastener_set.items[i].gap - heights[i]
    return [(b, b + h) for b, h in zip(bottoms, heights)]


def offsets(standards: Mapping[str, Standard], fastener_set: FastenerSet) -> list[float]:
    """Положение начала координат каждой детали над плоскостью (`seat_mm` для `fasten.place_in_hole`)."""
    out = []
    for (std, _size, dims, length), (bottom, _top) in zip(resolve(standards, fastener_set),
                                                           positions(standards, fastener_set)):
        out.append(bottom - extent(std, dims, length)[0])
    return out


def screw_warning(standards: Mapping[str, Standard], fastener_set: FastenerSet) -> str:
    """Подсказка, если винт не доходит до нижней детали набора (гайки под плоскостью) или пусто."""
    resolved = resolve(standards, fastener_set)
    pos = positions(standards, fastener_set)
    for i, (std, _size, _dims, length) in enumerate(resolved):
        if is_screw(std) and length:
            end = pos[i][0] - float(length)           # конец стержня
            lowest = min(b for b, _t in pos[:i]) if i else pos[i][0]
            if i and end > lowest + 1e-9:
                return (f"Винт короткий: его конец на {fmt_number(round(end - lowest, 2))} мм выше низа "
                        f"нижней детали; возьмите длиннее.")
    return ""


def stack_lines(standards: Mapping[str, Standard], fastener_set: FastenerSet) -> list[str]:
    """Строки состава снизу вверх: детали с высотами, пометка «на плоскости» и строки зазоров между деталями."""
    parts = []
    last = len(fastener_set.items) - 1
    for n, (std, size, dims, length) in enumerate(resolve(standards, fastener_set)):
        h = bearing_height(std, dims, length)
        what = f"головка {fmt_number(h)} мм" if std.has_length else f"{fmt_number(h)} мм"
        if n == fastener_set.seat and last > 0:
            what += ", на плоскости"
        parts.append(f"{std.names(size, length).file_stem} ({what})")
        gap = fastener_set.items[n].gap
        if gap and n < last:
            parts.append(f"зазор {fmt_number(gap)} мм")
    return parts


def stack_text(standards: Mapping[str, Standard], fastener_set: FastenerSet, top_down: bool = False) -> str:
    """Стек набора одной строкой с высотами опорных граней, например
    «Шайба DIN 125 A M6 (1,6 мм) → Гровер DIN 127 B M6 (1,6 мм) → Винт DIN 912 M6x20 (головка 6 мм)».

    top_down=True: сверху вниз, как стопка выглядит в жизни («Винт … ↓ Гровер … ↓ Шайба …»)."""
    parts = stack_lines(standards, fastener_set)
    if top_down:
        return " ↓ ".join(reversed(parts))
    return " → ".join(parts)


def seats(items: Sequence[tuple[Standard, Mapping[str, float], float | None]]) -> list[float]:
    """Верх i-й детали над плоскостью для простой стопки без зазоров (первая деталь на плоскости).
    Для расстановки служит `offsets` (учитывает зазоры, деталь на плоскости и формы, симметричные XOZ).

    Верх детали стоит над плоскостью на сумму высот всех предыдущих деталей и её собственной: шайба толщиной h
    ложится на плоскость (верх на h), винт на неё (верх на h + k, опорная грань головки на h).

    `items` это (стандарт, размеры, длина) на каждую деталь в порядке расстановки.
    """
    out: list[float] = []
    total = 0.0
    for std, dims, length in items:
        total += bearing_height(std, dims, length)
        out.append(total)
    return out


SETS_KEY = "fastener_sets"


def default_sets() -> list[FastenerSet]:
    """Наборы, которые предлагаются при первом запуске (M6, винт DIN 912 длиной 20 мм)."""
    return [
        FastenerSet("Винт DIN 912 + шайба DIN 125", (
            FastenerItem("din-125-a", "M6"),
            FastenerItem("din-912", "M6", 20.0),
        )),
        FastenerSet("Винт DIN 912 + гровер DIN 127 + шайба DIN 125", (
            FastenerItem("din-125-a", "M6"),
            FastenerItem("din-127-b", "M6"),
            FastenerItem("din-912", "M6", 20.0),
        )),
        FastenerSet("Гайка DIN 934 + шайба DIN 125", (
            FastenerItem("din-125-a", "M6"),
            FastenerItem("din-934", "M6"),
        )),
    ]


def load_sets(settings) -> list[FastenerSet]:
    """Наборы из настроек мода (`ctx.settings`); если их нет или они повреждены — наборы по умолчанию."""
    raw = settings.get(SETS_KEY)
    if not raw:
        return default_sets()
    try:
        parsed = [FastenerSet.from_dict(d) for d in raw]
    except (KeyError, TypeError, ValueError, AttributeError):
        return default_sets()
    return parsed or default_sets()


def save_sets(settings, sets: Sequence[FastenerSet]) -> None:
    """Сохранить наборы в настройки мода (JSON в папке данных, переживает обновление мода)."""
    settings.set(SETS_KEY, [s.to_dict() for s in sets])


#: Наружный диаметр (ширина на схеме) по форме: шайба по d2, пружинная по d1 + 2b, винт по головке,
#: болт и гайка по размеру под ключ (на схеме сбоку виден размер «по граням»).
def _outer_width(shape: str, dims: Mapping[str, float]) -> float:
    if shape == "washer_flat":
        return float(dims.get("d2", 2 * dims.get("d1", 5)))
    if shape == "washer_spring":
        return float(dims.get("d1", 5) + 2 * dims.get("b", 1))
    if shape in _EXTRA_SHAPES:                                  # т-гайки: длина бруска
        return float(dims.get("l", 2 * dims.get("d", 5)))
    if shape in ("cap_screw", "button_screw", "flange_button_screw"):
        return float(dims.get("dk", dims.get("dc", 2 * dims.get("d", 5))))
    return float(dims.get("s", 2 * dims.get("d", 5)))


def stack_outline(standards: Mapping[str, Standard], fastener_set: FastenerSet) -> list[dict]:
    """Схема стопки снизу вверх для рисунка в окне: у каждой детали ширина, высота над опорой, низ над
    плоскостью (мм) и у винтов диаметр и длина стержня. Только размеры таблиц, без КОМПАС."""
    out = []
    pos = positions(standards, fastener_set)
    for n, ((std, size, dims, length), (bottom, _top)) in enumerate(zip(resolve(standards, fastener_set), pos)):
        part = {"label": std.names(size, length).file_stem, "width": _outer_width(std.shape, dims),
                "height": bearing_height(std, dims, length), "bottom": bottom, "kind": std.shape,
                "seat": n == fastener_set.seat, "gap": fastener_set.items[n].gap}
        if std.has_length and length is not None:
            part["shank_d"] = float(dims.get("d", part["width"] / 2))
            part["shank_len"] = float(length)
        out.append(part)
    return out
