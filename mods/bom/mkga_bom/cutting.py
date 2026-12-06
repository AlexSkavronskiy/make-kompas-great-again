"""1D раскрой хлыстов: чистая математика, без интерфейса и без КОМПАСа (задача M04, п. 3).

Куски одного сечения и материала раскладываются по хлыстам. Сначала используются складские
остатки (лучший подходящий: кусок, от длинных к коротким, кладётся в самый короткий остаток,
куда он входит), затем новые хлысты по First Fit Decreasing. После этого проход улучшения
пытается освободить наименее заполненный хлыст, перекладывая его куски в остатки других
хлыстов; повторяется, пока хлысты удаётся убирать.

Инвариант каждого хлыста (с точностью 1e-6):

    trim + сумма длин кусков + kerf_total + remainder == length

Пропил идёт после каждого куска, кроме последнего, если после него остаётся меньше ширины
пропила: тогда остаток становится нулём, а в ``kerf_total`` уходит только доступная длина.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable


@dataclass(frozen=True)
class Piece:
    """Кусок профиля: длина в мм (> 0) и обозначение детали для сообщений."""

    length: float          # мм, > 0
    label: str = ""        # например обозначение детали


@dataclass(frozen=True)
class CutSettings:
    """Параметры раскроя на одно сечение и материал."""

    bar_length: float = 6000.0   # длина нового хлыста, мм
    kerf: float = 3.0            # ширина пропила, мм, >= 0
    trim: float = 0.0            # торцовка в начале каждого хлыста, мм, >= 0
    stock: tuple[float, ...] = ()  # остатки со склада, мм; используются первыми


@dataclass
class Bar:
    """Хлыст с раскроем: куски в порядке резки."""

    length: float               # длина хлыста
    from_stock: bool            # True: остаток со склада
    pieces: list[Piece] = field(default_factory=list)  # в порядке резки
    kerf_total: float = 0.0     # пропил на этом хлысте
    trim: float = 0.0           # торцовка (settings.trim, у пустого хлыста 0)
    remainder: float = 0.0      # остаток, >= 0


@dataclass
class CutPlan:
    """Результат раскроя: только использованные хлысты, ошибки и неразмещённые куски."""

    bars: list[Bar] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unplaced: list[Piece] = field(default_factory=list)

    @property
    def new_bars(self) -> int:
        """Сколько новых хлыстов нужно купить."""
        return sum(1 for bar in self.bars if not bar.from_stock)

    @property
    def used_stock(self) -> list[float]:
        """Длины использованных остатков со склада (в порядке хлыстов плана)."""
        return [bar.length for bar in self.bars if bar.from_stock]


def _fmt(value: float) -> str:
    """Число для сообщения: 6000 вместо 6000.0, дробные как есть."""
    return str(int(value)) if float(value).is_integer() else str(value)


def _refill(bar: Bar, pieces: list[Piece], kerf: float) -> None:
    """Пересчитать пропил и остаток бара по его кускам; инвариант сохраняется по построению."""
    remaining = bar.length - bar.trim
    kerf_total = 0.0
    for piece in pieces:
        remaining -= piece.length
        if remaining < kerf:
            # кусок закончился у конца хлыста: последний пропил съедает остаток
            kerf_total += remaining
            remaining = 0.0
        else:
            kerf_total += kerf
            remaining -= kerf
    bar.pieces = list(pieces)
    bar.kerf_total = kerf_total
    bar.remainder = remaining


def _free(bar: Bar, trim: float) -> float:
    """Свободная длина бара под следующий кусок (для пустого учитывается торцовка)."""
    return bar.remainder if bar.pieces else bar.length - trim


def _can_add(bar: Bar, piece: Piece, settings: CutSettings) -> bool:
    return piece.length <= _free(bar, settings.trim)


def _put(bar: Bar, piece: Piece, settings: CutSettings) -> None:
    """Положить кусок в бар (новый бар получает торцовку при первом куске)."""
    if not bar.pieces:
        bar.trim = settings.trim
    _refill(bar, bar.pieces + [piece], settings.kerf)


def _set_pieces(bar: Bar, pieces: list[Piece], settings: CutSettings) -> None:
    """Заменить раскрой бара целиком (улучшение); пустой бар снова без торцовки."""
    bar.trim = settings.trim if pieces else 0.0
    _refill(bar, pieces, settings.kerf)


def _fill(bar: Bar) -> float:
    """Заполненность бара: сумма длин кусков (чем меньше, тем легче его освободить)."""
    return sum(piece.length for piece in bar.pieces)


def _try_empty(source: Bar, others: list[Bar], settings: CutSettings
               ) -> list[tuple[Bar, list[Piece]]] | None:
    """Попробовать переложить все куски source в остатки others; вернуть расклады или None."""
    copies = [Bar(length=bar.length, from_stock=bar.from_stock, pieces=list(bar.pieces),
                  kerf_total=bar.kerf_total, trim=bar.trim, remainder=bar.remainder)
              for bar in others]
    for piece in sorted(source.pieces, key=lambda item: -item.length):
        best = None
        best_free = 0.0
        for bar in copies:
            free = _free(bar, settings.trim)
            if piece.length <= free and (best is None or free < best_free):
                best, best_free = bar, free
        if best is None:
            return None
        _put(best, piece, settings)
    return [(bar, copy.pieces) for bar, copy in zip(others, copies)]


def _improve(bars: list[Bar], settings: CutSettings) -> None:
    """Убирать новый хлыст с наименьшей заполненностью, пока его куски помещаются в другие.

    Остатки со склада не освобождаются: их расход это и есть цель (иначе их куски ушли бы в новые хлысты).
    """
    while len(bars) > 1:
        candidates = [i for i, bar in enumerate(bars) if not bar.from_stock]
        if not candidates:
            return
        index = min(candidates, key=lambda i: (_fill(bars[i]), i))
        source = bars[index]
        others = [bar for i, bar in enumerate(bars) if i != index]
        moved = _try_empty(source, others, settings)
        if moved is None:
            return
        for bar, pieces in moved:
            _set_pieces(bar, pieces, settings)
        del bars[index]


def plan_cuts(pieces: Iterable[Piece], settings: CutSettings = CutSettings()) -> CutPlan:
    """Раскроить куски по хлыстам; не размещённые куски и ошибки не теряются."""
    if not (settings.bar_length > 0):
        raise ValueError("Длина хлыста должна быть больше нуля")
    if not (settings.kerf >= 0):
        raise ValueError("Пропил не может быть отрицательным")
    if not (settings.trim >= 0):
        raise ValueError("Припуск на торцовку не может быть отрицательным")
    for length in settings.stock:
        if not (length >= 0):
            raise ValueError("Длина остатка со склада не может быть отрицательной")

    plan = CutPlan()
    valid: list[Piece] = []
    for piece in pieces:
        if not (piece.length > 0):
            raise ValueError(f"Длина куска {_fmt(piece.length)} мм должна быть больше нуля")
        if settings.trim + piece.length > settings.bar_length:
            plan.errors.append(
                f"Кусок {piece.label} {_fmt(piece.length)} мм длиннее хлыста "
                f"{_fmt(settings.bar_length)} мм (с учётом торцовки)"
            )
            plan.unplaced.append(piece)
        else:
            valid.append(piece)

    # устойчивая сортировка: равные длины сохраняют порядок ввода
    ordered = sorted(valid, key=lambda piece: -piece.length)

    stock_bars = [
        Bar(length=float(length), from_stock=True, pieces=[], kerf_total=0.0,
            trim=0.0, remainder=float(length))
        for length in settings.stock if length > 0
    ]
    pending: list[Piece] = []
    for piece in ordered:
        best = None
        best_free = 0.0
        for bar in stock_bars:
            free = _free(bar, settings.trim)
            if piece.length <= free and (best is None or free < best_free):
                best, best_free = bar, free
        if best is None:
            pending.append(piece)
        else:
            _put(best, piece, settings)

    new_bars: list[Bar] = []
    for piece in pending:
        for bar in new_bars:
            if _can_add(bar, piece, settings):
                _put(bar, piece, settings)
                break
        else:
            bar = Bar(length=float(settings.bar_length), from_stock=False)
            _put(bar, piece, settings)
            new_bars.append(bar)

    plan.bars = [bar for bar in stock_bars if bar.pieces] + new_bars
    _improve(plan.bars, settings)
    return plan