"""Наборы крепежа (M03, шаг 2): набор деталей по порядку, общий диаметр, высоты опорных граней и посадочные места.

Набор это список деталей в порядке расстановки: первая ложится на плоскость, каждая следующая — на предыдущую.
Например «шайба DIN 125, гровер DIN 127, винт DIN 912». Логика без КОМПАС: размеры и имена берутся из каталога.
"""

from __future__ import annotations

from dataclasses import dataclass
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

    def to_dict(self) -> dict:
        out: dict = {"standard": self.standard, "size": self.size}
        if self.length is not None:
            out["length"] = self.length
        return out

    @classmethod
    def from_dict(cls, data: Mapping) -> "FastenerItem":
        length = data.get("length")
        return cls(str(data["standard"]), str(data["size"]), float(length) if length is not None else None)


@dataclass(frozen=True)
class FastenerSet:
    """Именованный набор крепежа: детали в порядке расстановки."""

    name: str
    items: tuple[FastenerItem, ...] = ()

    def to_dict(self) -> dict:
        return {"name": self.name, "items": [i.to_dict() for i in self.items]}

    @classmethod
    def from_dict(cls, data: Mapping) -> "FastenerSet":
        items = tuple(FastenerItem.from_dict(i) for i in data.get("items", ()))
        return cls(str(data["name"]), items)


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


def bearing_height(standard: Standard, dims: Mapping[str, float], length: float | None) -> float:
    """Расстояние от верха детали (плоскость XOZ, y = 0) до её опорной грани, по форме стандарта."""
    shape = standard.shape
    if shape in _UNSUPPORTED:
        raise SetError(f"{standard.number}: {_UNSUPPORTED[shape]}")
    key = _BEARING_KEY.get(shape)
    if key is None or key not in dims:
        raise SetError(f"у формы «{shape}» стандарта {standard.number} не известно, какая грань опорная "
                       f"(добавьте форму в sets._BEARING_KEY)")
    return float(dims[key])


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
        items.append(FastenerItem(item.standard, size, length))
    return FastenerSet(fastener_set.name, tuple(items))


def resolve(standards: Mapping[str, Standard], fastener_set: FastenerSet
            ) -> list[tuple[Standard, str, dict[str, float], float | None]]:
    """Для каждой детали набора: (стандарт, типоразмер, размеры, длина) с проверкой."""
    out = []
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


def supported(standard: Standard) -> bool:
    """Можно ли ставить деталь этого стандарта в набор: у формы есть опорная грань (см. _BEARING_KEY)."""
    return standard.shape in _BEARING_KEY


def stack_text(standards: Mapping[str, Standard], fastener_set: FastenerSet, top_down: bool = False) -> str:
    """Стек набора одной строкой с высотами опорных граней, например
    «Шайба DIN 125 A M6 (1,6 мм) → Гровер DIN 127 B M6 (1,6 мм) → Винт DIN 912 M6x20 (головка 6 мм)».

    top_down=True: сверху вниз, как стопка выглядит в жизни («Винт … ↓ Гровер … ↓ Шайба …»)."""
    parts = []
    for std, size, dims, length in resolve(standards, fastener_set):
        h = bearing_height(std, dims, length)
        what = f"головка {fmt_number(h)} мм" if std.has_length else f"{fmt_number(h)} мм"
        parts.append(f"{std.names(size, length).file_stem} ({what})")
    if top_down:
        return " ↓ ".join(reversed(parts))
    return " → ".join(parts)


def seats(items: Sequence[tuple[Standard, Mapping[str, float], float | None]]) -> list[float]:
    """Накопленные посадочные места (`seat_mm` для `fasten.place_in_hole`): верх i-й детали над плоскостью.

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
    if shape in ("cap_screw", "button_screw", "flange_button_screw"):
        return float(dims.get("dk", dims.get("dc", 2 * dims.get("d", 5))))
    return float(dims.get("s", 2 * dims.get("d", 5)))


def stack_outline(standards: Mapping[str, Standard], fastener_set: FastenerSet) -> list[dict]:
    """Схема стопки снизу вверх для рисунка в окне: у каждой детали ширина, высота над опорой, низ над
    плоскостью (мм) и у винтов диаметр и длина стержня. Только размеры таблиц, без КОМПАС."""
    out = []
    bottom = 0.0
    for std, size, dims, length in resolve(standards, fastener_set):
        h = bearing_height(std, dims, length)
        part = {"label": std.names(size, length).file_stem, "width": _outer_width(std.shape, dims),
                "height": h, "bottom": bottom, "kind": std.shape}
        if std.has_length and length is not None:
            part["shank_d"] = float(dims.get("d", part["width"] / 2))
            part["shank_len"] = float(length)
        out.append(part)
        bottom += h
    return out
