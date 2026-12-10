"""Расстановка набора крепежа в открытую сборку (M03, шаг 3): создание деталей и постановка в отверстия.

Каждая деталь создаётся `builder.create_part` в папку `folder` (существующий файл того же типоразмера
используется повторно, иначе деталь строится один раз), затем ставится `fasten.place_in_hole` в то же
отверстие с накопленным посадочным местом. Документ сборки этот модуль не сохраняет; файлы деталей пишутся
через `session` (сессию отката) внутри `builder.create_part`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Mapping, Sequence

from mkga.core import com_iface, fasten

from . import sets
from .builder import Request, create_part, plan
from .catalog import Standard


class PlaceError(RuntimeError):
    """Набор расставить не удалось (текст понятен человеку)."""


class _BuildContext:
    """Минимальный контекст для `builder.create_part`: ей нужны только `kompas()` и `session()`."""

    def __init__(self, kompas, session: Callable[..., object]):
        self._kompas = kompas
        self._session = session

    def kompas(self):
        return self._kompas

    def session(self, title: str, dry_run: bool = False):
        return self._session(title, dry_run=dry_run)


def _folder(folder) -> Path:
    folder = Path(folder)
    if not folder.is_dir():
        raise PlaceError(f"папки нет: {folder}")
    return folder


def place_set(kompas, session, standards: Mapping[str, Standard], doc, folder, fastener_set,
              hole_raw, plane_raw):
    """Создать детали набора и поставить их в одно отверстие; возвращает вставленные компоненты (по порядку).

    `kompas` это подключённый КОМПАС (`ctx.kompas()`), `session` — фабрика сессий отката (`ctx.session`),
    `doc` — открытая сборка, `folder` — папка для файлов деталей, `hole_raw`/`plane_raw` — грани КОМПАС из
    `selection.selected_raw(doc)`.
    """
    folder = _folder(folder)
    resolved = sets.resolve(standards, fastener_set)
    cumulative = sets.seats([(std, dims, length) for std, _size, dims, length in resolved])
    build_ctx = _BuildContext(kompas, session)
    components = []
    for (std, size, _dims, length), seat in zip(resolved, cumulative):
        req = Request(std, size, length, folder, open_after=False)
        p = plan(req)                     # имя файла и проверка размеров без записи
        if not p.path.exists():           # существующую деталь того же типоразмера используем повторно
            create_part(build_ctx, req)
        raw = fasten.place_in_hole(kompas, doc, p.path, hole_raw, plane_raw, seat_mm=seat, mates=True)
        components.append(raw)
    return components


def place_many(kompas, session, standards: Mapping[str, Standard], doc, folder, fastener_set,
               holes, plane):
    """Один набор в каждое отверстие на одной плоскости; возвращает все вставленные компоненты."""
    components = []
    for hole in holes:
        components.extend(place_set(kompas, session, standards, doc, folder, fastener_set, hole, plane))
    return components


def undo_last(doc, components: Sequence) -> None:
    """Удалить компоненты, вставленные последним вызовом `place_set`/`place_many` (в обратном порядке).

    Удаление `IFeature7.Delete` (живой v25, 11.12.2026): у IPart7 своего Delete нет, а обращение `raw.Delete` при
    позднем связывании уже удаляет компонент и отдаёт bool, поэтому только через `com_iface.call`. Сопряжения
    удалённых компонентов КОМПАС убирает сам.
    """
    for raw in reversed(list(components)):
        if not com_iface.call(raw, "IFeature7", "Delete"):
            raise PlaceError("КОМПАС не удалил компонент")
