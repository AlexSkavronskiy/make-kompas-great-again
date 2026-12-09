"""Домашняя страница хаба без интерфейса: плитки модов, закрепление, недавние и строка обновлений.

Состояние домашней страницы это обычный словарь, который можно положить в JSON::

    {"pinned": ["components", "versions"], "recent": {"components": 1733740000.0}}

Порядок плиток: закреплённые в порядке списка `pinned`, затем недавние по времени открытия (новые первыми),
остальные по имени. Поиск идёт по id, названию и описанию без учёта регистра, в том числе русского.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Iterable, Mapping


@dataclass(frozen=True)
class HomeTile:
    """Плитка установленного мода на домашней странице."""

    mod_id: str
    name: str
    description: str
    icon: str = ""                 # значение поля icon манифеста (путь к PNG внутри папки мода)
    pinned: bool = False
    last_opened: float | None = None

    @property
    def icon_spec(self) -> str:
        """Псевдоним `icon`: спецификация значка для слоя интерфейса."""
        return self.icon

    @property
    def id(self) -> str:
        """Псевдоним `mod_id` для вызывающего кода, где id привычнее."""
        return self.mod_id


def _one_line(text: object) -> str:
    """Описание в одну строку: переносы и повторные пробелы схлопываются."""
    return " ".join(str(text or "").split())


def _field(item: object, *names: str, default: object = "") -> object:
    if isinstance(item, Mapping):
        for name in names:
            if name in item:
                return item[name]
        return default
    for name in names:
        if hasattr(item, name):
            return getattr(item, name)
    return default


def _mod_parts(mod: object, fallback_id: str = "") -> tuple[str, str, str, str]:
    """(id, имя, описание, значок) из Manifest, ModRow, словаря или просто id."""
    if isinstance(mod, str):
        return mod, mod, "", ""
    mod_id = str(_field(mod, "id", "mod_id", default=fallback_id) or fallback_id)
    manifest = _field(mod, "manifest", default=None)
    name = str(_field(mod, "name", default="") or (getattr(manifest, "name", "") if manifest else "") or mod_id)
    description = _field(mod, "description", default="")
    if not description and manifest is not None:
        description = getattr(manifest, "description", "")
    icon = _field(mod, "icon", default="")
    if not icon and manifest is not None:
        icon = getattr(manifest, "icon", "")
    return mod_id, name, _one_line(description), str(icon or "")


def _query_words(query: str) -> list[str]:
    return str(query or "").casefold().split()


def _matches(mod_id: str, name: str, description: str, words: list[str]) -> bool:
    if not words:
        return True
    haystack = " ".join((mod_id, name, description)).casefold()
    return all(word in haystack for word in words)


def _as_time(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def build_tiles(
    installed_mods: Iterable[object],
    pinned: list[str],
    recent: dict[str, float],
    query: str = "",
) -> list[HomeTile]:
    """Плитки установленных модов в порядке домашней страницы.

    `installed_mods` это манифесты (`installer.list_installed`), строки `hub_model.ModRow` или словари
    с полями id/name/description/icon. Неизвестные id в `pinned` и `recent` пропускаются.
    """
    if isinstance(installed_mods, Mapping):
        source = []
        for mod_id, mod in installed_mods.items():
            if _field(mod, "id", "mod_id", default=""):
                source.append(mod)
            elif isinstance(mod, Mapping):
                source.append({**dict(mod), "id": mod_id})
            else:
                source.append(_WithFallbackId(mod, str(mod_id)))
    else:
        source = list(installed_mods or [])

    mods: dict[str, tuple[str, str, str]] = {}
    for item in source:
        mod_id, name, description, icon = _mod_parts(item)
        if mod_id and mod_id not in mods:
            mods[mod_id] = (name, description, icon)
    words = _query_words(query)
    pin_order = [str(mod_id) for mod_id in (pinned or [])]
    recent = recent if isinstance(recent, Mapping) else {}

    def tile(mod_id: str) -> HomeTile:
        name, description, icon = mods[mod_id]
        return HomeTile(mod_id=mod_id, name=name, description=description, icon=icon,
                        pinned=mod_id in pin_order, last_opened=_as_time(recent.get(mod_id)))

    result: list[HomeTile] = []
    used: set[str] = set()
    for mod_id in pin_order:                       # закреплённые: в порядке списка, без повторов
        if mod_id in used or mod_id not in mods:
            continue
        name, description, _icon = mods[mod_id]
        if _matches(mod_id, name, description, words):
            result.append(tile(mod_id))
            used.add(mod_id)
    recent_rows = []
    for mod_id in recent:                          # порядок в recent сохраняется для одинакового времени
        if mod_id in used or mod_id not in mods:
            continue
        stamp = _as_time(recent.get(mod_id))
        if stamp is not None:
            recent_rows.append((stamp, mod_id))
    recent_rows.sort(key=lambda row: -row[0])
    for _stamp, mod_id in recent_rows:             # недавние: новые первыми
        name, description, _icon = mods[mod_id]
        if _matches(mod_id, name, description, words):
            result.append(tile(mod_id))
            used.add(mod_id)
    rest = [mod_id for mod_id in mods if mod_id not in used]
    rest.sort(key=lambda mod_id: (mods[mod_id][0].casefold(), mod_id))
    for mod_id in rest:                            # остальные: по названию
        name, description, _icon = mods[mod_id]
        if _matches(mod_id, name, description, words):
            result.append(tile(mod_id))
    return result


class _WithFallbackId:
    """Обёртка для значения словаря installed_mods, у которого нет своего id."""

    def __init__(self, mod: object, mod_id: str):
        self._mod = mod
        self.id = mod_id

    def __getattr__(self, name: str) -> object:
        return getattr(self._mod, name)


def _state_lists(state: dict) -> tuple[list[str], dict]:
    pinned = state.get("pinned")
    if not isinstance(pinned, list):
        pinned = []
        state["pinned"] = pinned
    recent = state.get("recent")
    if not isinstance(recent, dict):
        recent = {}
        state["recent"] = recent
    return pinned, recent


def pin(state: dict, mod_id: str) -> dict:
    """Закрепить мод (без повторов, в конец списка). Возвращает тот же словарь состояния."""
    pinned, _recent = _state_lists(state)
    if mod_id not in pinned:
        pinned.append(mod_id)
    return state


def unpin(state: dict, mod_id: str) -> dict:
    """Открепить мод. Возвращает тот же словарь состояния."""
    pinned, _recent = _state_lists(state)
    pinned[:] = [item for item in pinned if item != mod_id]
    return state


def touch_recent(state: dict, mod_id: str, when: float | None = None, *, timestamp: float | None = None) -> dict:
    """Отметить открытие мода. Время по умолчанию текущее, для тестов его можно передать."""
    _pinned, recent = _state_lists(state)
    moment = timestamp if timestamp is not None else when
    recent[mod_id] = time.time() if moment is None else moment
    return state


def _version_text(value: object) -> str:
    text = str(value or "").strip()
    if len(text) > 1 and text[0] in "vV" and text[1].isdigit():
        text = text[1:]
    return text


def _looks_like_version(value: object) -> bool:
    """Строка начинается с версии: «0.16.1» или «v0.16.1»."""
    text = str(value or "").strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    return bool(text[:1].isdigit())


def _update_part(item: object) -> tuple[str, str] | None:
    """(имя, версия) из записи обновления: строки, пары, словаря, ModRow или Manifest."""
    if item is None:
        return None
    if isinstance(item, str):
        return (item.strip(), "") if item.strip() else None
    if isinstance(item, Mapping):
        if "name" in item:
            name = str(item.get("name") or "")
            version = item.get("version", item.get("latest_tag", item.get("tag", "")))
            return (name, _version_text(version)) if name else None
        if len(item) == 1:
            name, version = next(iter(item.items()))
            return str(name), _version_text(version)
        return None
    if isinstance(item, (tuple, list)):
        if len(item) >= 2:
            return str(item[-2]), _version_text(item[-1])
        if len(item) == 1:
            return _update_part(item[0])
        return None
    name = str(_field(item, "name", default="") or "")
    version = _field(item, "latest_tag", "version", "tag", default="")
    if not name:
        name = str(_field(item, "mod_id", "id", default="") or "")
    if not name:
        return None
    return name, _version_text(version)


def updates_line(hub_update: object, mod_updates: object) -> str | None:
    """Строка «Есть обновления: хаб 0.3.3, Каталог 0.16.1» или None, если обновлять нечего.

    `hub_update`: версия хаба (строка, `updater.Release`, словарь с version/tag) или None.
    `mod_updates`: записи обновлений модов. Это могут быть пары (имя, версия), словари, строки
    `ModRow` (берутся name и latest_tag) или уже готовые строки «Имя версия».
    """
    parts: list[str] = []
    if hub_update:
        if isinstance(hub_update, str):
            version = _version_text(hub_update)
        elif isinstance(hub_update, Mapping):
            version = _version_text(hub_update.get("version", hub_update.get("tag", "")))
        else:
            version = _version_text(_field(hub_update, "version", "tag", default=""))
        if version:
            parts.append(f"хаб {version}")
    if mod_updates:
        if isinstance(mod_updates, Mapping):
            if "name" in mod_updates:
                items: Iterable[object] = [mod_updates]
            else:
                items = list(mod_updates.items())
        elif isinstance(mod_updates, (str, bytes)) or not isinstance(mod_updates, Iterable):
            items = [mod_updates]
        elif (isinstance(mod_updates, (tuple, list)) and len(mod_updates) == 2
              and isinstance(mod_updates[0], str)
              and _looks_like_version(mod_updates[1])):
            items = [mod_updates]                  # одна пара («Каталог», «0.16.1»), а не список записей
        else:
            items = mod_updates
        for item in items:
            part = _update_part(item)
            if part is None:
                continue
            name, version = part
            if not name:
                continue
            parts.append(f"{name} {version}" if version else name)
    if not parts:
        return None
    return "Есть обновления: " + ", ".join(parts)