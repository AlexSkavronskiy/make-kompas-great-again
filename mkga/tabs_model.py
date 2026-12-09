"""Состояние вкладок хаба без интерфейса: окна, вкладки модов и служебных страниц, восстановление после перезапуска.

Домашняя вкладка живёт в главном окне, всегда первая и не закрывается. Вкладки одного мода могут быть
в разных окнах; номер экземпляра («Каталог (2)») считается по всем окнам. Служебная страница
(каталог, история, журнал, настройки) открывается одна на окно.

Модуль не импортирует Tk: модель проверяется обычными тестами. Слушатели (`subscribe`) получают имя
события и данные после каждого изменения; окно хаба позже подключит к ним перерисовку полосы вкладок.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Sequence

TABS_VERSION = 1
HOME_TITLE = "Главная"
RESTORE_NOTE = "Работа прервалась при закрытии хаба"


class TabKind(str, Enum):
    """Вид вкладки: домашняя, мод или служебная страница."""

    HOME = "home"
    MOD = "mod"
    SERVICE = "service"

    def __str__(self) -> str:
        return self.value


HOME = TabKind.HOME
MOD = TabKind.MOD
SERVICE = TabKind.SERVICE

#: Служебные страницы, которые открываются вкладками (одна на окно).
SERVICES = ("catalog", "history", "log", "settings")
SERVICE_PAGES = SERVICES


@dataclass
class Tab:
    """Одна вкладка. state: необязательное состояние мода для восстановления (JSON-совместимый словарь)."""

    id: str
    kind: TabKind
    target: str                 # id мода или имя служебной страницы, "" для домашней
    title: str
    instance: int = 1           # номер среди открытых вкладок того же мода во всех окнах, с 1
    dirty: bool = False         # в моде есть несохранённая работа
    state: dict = field(default_factory=dict)


@dataclass
class HubWindow:
    """Окно хаба со своими вкладками. В главном окне (main) домашняя вкладка всегда первая."""

    id: str
    tabs: list[Tab]
    active: str                 # id активной вкладки
    main: bool = False


def _new_id() -> str:
    return uuid.uuid4().hex


def _kind_value(kind: TabKind | str) -> str:
    return kind.value if isinstance(kind, TabKind) else str(kind)


def display_title(tab: Tab) -> str:
    """Заголовок вкладки для полосы: «Каталог (2)» у второго экземпляра мода."""
    return f"{tab.title} ({tab.instance})" if tab.instance > 1 else tab.title


def restore_note(tab: Tab) -> str:
    """Текст для вкладки, незавершённая работа которой прервалась при закрытии хаба.

    Какую вкладку пометить, решает вызывающий: модель не знает, какая работа мода была не завершена.
    """
    return RESTORE_NOTE


def default_path() -> Path:
    """Файл восстановления вкладок: <данные MKGA>/hub-tabs.json.

    Как и папка модов (`installer.default_mods_dir`): `MKGA_HOME`, иначе `%APPDATA%\\MKGA` на Windows
    и `$XDG_DATA_HOME/MKGA` (или `~/.local/share/MKGA`) на остальных системах.
    """
    override = os.environ.get("MKGA_HOME")
    if override:
        return Path(override) / "hub-tabs.json"
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "MKGA" / "hub-tabs.json"


class TabsModel:
    """Окна и вкладки хаба. Изменения рассылаются слушателям после применения."""

    def __init__(self, windows: Iterable[HubWindow] | None = None):
        self.windows: list[HubWindow] = list(windows) if windows is not None else []
        self._listeners: list[Callable[[str, object], None]] = []
        self._ensure_main_window()

    # --- создание и поиск ------------------------------------------------------------------
    @staticmethod
    def _new_tab(kind: TabKind, target: str, title: str, instance: int = 1) -> Tab:
        return Tab(id=_new_id(), kind=kind, target=target, title=title, instance=instance)

    @staticmethod
    def _new_window(main: bool = False) -> HubWindow:
        return HubWindow(id=_new_id(), tabs=[], active="", main=main)

    def _ensure_main_window(self) -> None:
        """Инварианты: одно главное окно, в нём одна домашняя вкладка на первом месте; окна без вкладок не нужны."""
        mains = [w for w in self.windows if w.main]
        main = mains[0] if mains else None
        for extra in mains[1:]:
            extra.main = False
        if main is None:
            main = self._new_window(main=True)
            self.windows.insert(0, main)
        # домашние вкладки вне главного окна не имеют смысла
        for window in self.windows:
            if window is not main:
                window.tabs = [t for t in window.tabs if t.kind != HOME]
            for tab in window.tabs:
                if tab.kind != MOD:
                    tab.instance = 1
        self.windows = [w for w in self.windows if w is main or w.tabs]
        homes = [t for t in main.tabs if t.kind == HOME]
        if homes:
            home = homes[0]
            main.tabs = [home] + [t for t in main.tabs if t.kind != HOME]
        else:
            home = self._new_tab(HOME, "", HOME_TITLE)
            main.tabs.insert(0, home)
        for window in self.windows:
            ids = {t.id for t in window.tabs}
            if window.active not in ids:
                window.active = window.tabs[0].id if window.tabs else ""

    @property
    def main_window(self) -> HubWindow:
        for window in self.windows:
            if window.main:
                return window
        # после ручного изменения windows восстанавливаем инвариант
        self._ensure_main_window()
        return next(w for w in self.windows if w.main)

    def window(self, window_id: str) -> HubWindow:
        for window in self.windows:
            if window.id == window_id:
                return window
        raise KeyError(window_id)

    def _find(self, tab_id: str) -> tuple[HubWindow, Tab, int] | None:
        for window in self.windows:
            for index, tab in enumerate(window.tabs):
                if tab.id == tab_id:
                    return window, tab, index
        return None

    def _next_instance(self, mod_id: str) -> int:
        """Самый маленький свободный номер среди открытых вкладок мода во всех окнах."""
        used = {t.instance for w in self.windows for t in w.tabs
                if t.kind == MOD and t.target == mod_id}
        number = 1
        while number in used:
            number += 1
        return number

    def _target_window(self, window_id: str | None) -> HubWindow:
        return self.main_window if window_id is None else self.window(window_id)

    # --- вкладки -----------------------------------------------------------------------------
    def open_mod(self, mod_id: str, title: str, window_id: str | None = None) -> Tab:
        """Открыть новую вкладку мода (всегда новую, даже если такой мод уже открыт)."""
        window = self._target_window(window_id)
        tab = self._new_tab(MOD, mod_id, title, self._next_instance(mod_id))
        window.tabs.append(tab)
        window.active = tab.id
        self._emit("open", tab)
        return tab

    def open_service(self, name: str, title: str, window_id: str | None = None) -> Tab:
        """Открыть служебную страницу; повторный вызов в том же окне активирует уже открытую."""
        window = self._target_window(window_id)
        for tab in window.tabs:
            if tab.kind == SERVICE and tab.target == name:
                if window.active != tab.id:
                    window.active = tab.id
                    self._emit("activate", tab)
                return tab
        tab = self._new_tab(SERVICE, name, title)
        window.tabs.append(tab)
        window.active = tab.id
        self._emit("open", tab)
        return tab

    def close(self, tab_id: str) -> bool:
        """Закрыть вкладку. Домашнюю закрыть нельзя; после последней вкладки неглавного окна окно удаляется."""
        found = self._find(tab_id)
        if found is None:
            return False
        window, tab, index = found
        if tab.kind == HOME:
            return False
        window.tabs.pop(index)
        if not window.tabs:
            if window.main:
                home = self._new_tab(HOME, "", HOME_TITLE)
                window.tabs.append(home)
                window.active = home.id
            else:
                self.windows.remove(window)
                window.active = ""
        elif window.active == tab.id:
            window.active = window.tabs[min(index, len(window.tabs) - 1)].id
        self._emit("close", tab)
        return True

    def activate(self, tab_id: str) -> Tab | None:
        found = self._find(tab_id)
        if found is None:
            return None
        window, tab, _ = found
        if window.active != tab.id:
            window.active = tab.id
            self._emit("activate", tab)
        return tab

    def next_tab(self, window_id: str, step: int = 1) -> Tab | None:
        """Следующая вкладка по кругу (Ctrl+Tab / Ctrl+Shift+Tab)."""
        window = self.window(window_id)
        if not window.tabs:
            return None
        ids = [t.id for t in window.tabs]
        index = ids.index(window.active) if window.active in ids else -1
        tab = window.tabs[(index + step) % len(window.tabs)]
        if window.active != tab.id:
            window.active = tab.id
            self._emit("activate", tab)
        return tab

    def move(self, tab_id: str, to_window_id: str | None = None, index: int | None = None) -> HubWindow:
        """Перенести вкладку в другое окно; `to_window_id=None` отрывает её в новое окно.

        Домашняя вкладка не переносится. В главном окне место 0 всегда остаётся за домашней.
        """
        found = self._find(tab_id)
        if found is None:
            raise KeyError(tab_id)
        source, tab, old_index = found
        if tab.kind == HOME:
            return source
        if to_window_id is None:
            target = self._new_window(main=False)
            self.windows.append(target)
        else:
            target = self.window(to_window_id)
        if source is target:
            source.tabs.pop(old_index)
        else:
            source.tabs.pop(old_index)
            if source.tabs:
                if source.active == tab.id:
                    source.active = source.tabs[min(old_index, len(source.tabs) - 1)].id
            elif source.main:
                # внешняя порча состояния: домашняя должна остаться в главном окне
                home = self._new_tab(HOME, "", HOME_TITLE)
                source.tabs.append(home)
                source.active = home.id
            else:
                self.windows.remove(source)
        first = 1 if target.main else 0
        position = len(target.tabs) if index is None else max(first, min(index, len(target.tabs)))
        target.tabs.insert(position, tab)
        target.active = tab.id
        self._emit("move", target)
        return target

    def duplicate(self, tab_id: str) -> Tab:
        """Дублировать вкладку мода: то же состояние, следующий свободный номер экземпляра."""
        found = self._find(tab_id)
        if found is None:
            raise KeyError(tab_id)
        window, tab, index = found
        if tab.kind != MOD:
            raise ValueError("дублировать можно только вкладку мода")
        try:
            state = copy.deepcopy(tab.state)
        except Exception:
            state = dict(tab.state)
        duplicate = Tab(id=_new_id(), kind=MOD, target=tab.target, title=tab.title,
                        instance=self._next_instance(tab.target), dirty=tab.dirty, state=state)
        window.tabs.insert(index + 1, duplicate)
        window.active = duplicate.id
        self._emit("duplicate", duplicate)
        return duplicate

    def close_others(self, tab_id: str) -> bool:
        """Закрыть в этом окне все вкладки, кроме указанной (и домашней в главном окне)."""
        found = self._find(tab_id)
        if found is None:
            return False
        window, keep, _ = found
        keep_ids = {keep.id}
        if window.main:
            keep_ids.update(t.id for t in window.tabs if t.kind == HOME)
        tabs = [t for t in window.tabs if t.id in keep_ids]
        if window.main:
            tabs.sort(key=lambda t: 0 if t.kind == HOME else 1)  # стабильно: домашняя первая
        changed = len(tabs) != len(window.tabs)
        window.tabs = tabs
        if window.active != keep.id:
            window.active = keep.id
            changed = True
        if changed:
            self._emit("close_others", keep)
        return changed

    def reorder(self, window_id: str, tab_ids: Sequence[str]) -> HubWindow:
        """Поставить вкладки окна в заданном порядке. Неизвестные id игнорируются, пропущенные остаются в конце."""
        window = self.window(window_id)
        by_id = {t.id: t for t in window.tabs}
        ordered: list[Tab] = []
        seen: set[str] = set()
        for item in tab_ids:
            tab_id = item.id if isinstance(item, Tab) else item
            if tab_id in seen or tab_id not in by_id:
                continue
            ordered.append(by_id[tab_id])
            seen.add(tab_id)
        ordered.extend(t for t in window.tabs if t.id not in seen)
        if window.main:
            homes = [t for t in ordered if t.kind == HOME]
            ordered = homes[:1] + [t for t in ordered if t.kind != HOME]
        changed = [t.id for t in ordered] != [t.id for t in window.tabs]
        window.tabs = ordered
        if window.active not in {t.id for t in ordered}:
            window.active = ordered[0].id if ordered else ""
        if changed:
            self._emit("reorder", window)
        return window

    # --- представление -----------------------------------------------------------------------
    def display_title(self, tab: Tab) -> str:
        return display_title(tab)

    def restore_note(self, tab: Tab) -> str:
        return restore_note(tab)

    # --- события -----------------------------------------------------------------------------
    def subscribe(self, callback: Callable[[str, object], None]) -> Callable[[], None]:
        """Подписать слушателя; возвращает функцию отписки.

        События: open (Tab), activate (Tab), close (Tab), move (HubWindow), duplicate (Tab),
        close_others (Tab, которую оставили), reorder (HubWindow). Событие приходит только при изменении.
        """
        self._listeners.append(callback)

        def unsubscribe() -> None:
            try:
                self._listeners.remove(callback)
            except ValueError:
                pass

        return unsubscribe

    def _emit(self, event: str, payload: object) -> None:
        for callback in list(self._listeners):
            callback(event, payload)

    # --- сохранение --------------------------------------------------------------------------
    def to_dict(self) -> dict:
        """JSON-совместимый снимок: версия формата, окна в текущем порядке, вкладки и их состояние."""
        return {
            "version": TABS_VERSION,
            "windows": [
                {
                    "id": window.id,
                    "tabs": [
                        {
                            "id": tab.id,
                            "kind": _kind_value(tab.kind),
                            "target": tab.target,
                            "title": tab.title,
                            "instance": tab.instance,
                            "dirty": tab.dirty,
                            "state": copy.deepcopy(tab.state),
                        }
                        for tab in window.tabs
                    ],
                    "active": window.active,
                    "main": window.main,
                }
                for window in self.windows
            ],
        }

    @classmethod
    def from_dict(cls, data: dict, installed: set[str] | None = None) -> "TabsModel":
        """Восстановить модель из `to_dict`; мусор пропускается, моды вне `installed` отбрасываются.

        Порядок окон сохраняется. Если главного окна нет или оно повреждено, создаётся новое с домашней вкладкой.
        """
        if not isinstance(data, dict) or not isinstance(data.get("windows"), list):
            return cls()
        installed = None if installed is None else set(installed)
        windows: list[HubWindow] = []
        seen_windows: set[str] = set()
        seen_tabs: set[str] = set()
        for raw in data["windows"]:
            if not isinstance(raw, dict):
                continue
            window_id = raw.get("id")
            if not isinstance(window_id, str) or not window_id or window_id in seen_windows:
                continue
            raw_tabs = raw.get("tabs")
            if not isinstance(raw_tabs, list):
                continue
            tabs: list[Tab] = []
            for raw_tab in raw_tabs:
                tab = cls._tab_from_dict(raw_tab, installed, seen_tabs)
                if tab is not None:
                    tabs.append(tab)
                    seen_tabs.add(tab.id)
            active = raw.get("active")
            windows.append(HubWindow(
                id=window_id,
                tabs=tabs,
                active=active if isinstance(active, str) else "",
                main=raw.get("main") is True,
            ))
            seen_windows.add(window_id)
        return cls(windows)

    @staticmethod
    def _tab_from_dict(raw: object, installed: set[str] | None, seen: set[str]) -> Tab | None:
        if not isinstance(raw, dict):
            return None
        tab_id = raw.get("id")
        if not isinstance(tab_id, str) or not tab_id or tab_id in seen:
            return None
        kind = raw.get("kind")
        kind = kind.value if isinstance(kind, TabKind) else kind
        if kind not in (HOME.value, MOD.value, SERVICE.value):
            return None
        target = raw.get("target", "")
        title = raw.get("title", "")
        if not isinstance(target, str) or not isinstance(title, str):
            return None
        if kind == HOME.value:
            target = ""
            title = title or HOME_TITLE
        elif kind == MOD.value:
            if not target or (installed is not None and target not in installed):
                return None
        elif target not in SERVICES:
            return None
        instance = raw.get("instance", 1)
        if isinstance(instance, bool) or not isinstance(instance, int) or instance < 1:
            instance = 1
        if kind != MOD.value:
            instance = 1               # номер экземпляра имеет смысл только для вкладок модов
        dirty = raw.get("dirty", False)
        if not isinstance(dirty, bool):
            dirty = False
        state = raw.get("state", {})
        if state is None:
            state = {}
        if not isinstance(state, dict):
            return None
        return Tab(id=tab_id, kind=TabKind(kind), target=target, title=title,
                   instance=instance, dirty=dirty, state=copy.deepcopy(state))

    def save(self, path: str | Path | None = None) -> Path:
        """Атомарно сохранить вкладки в JSON (временный файл рядом, затем os.replace)."""
        path = Path(path) if path is not None else default_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.to_dict(), ensure_ascii=False, indent=2).encode("utf-8")
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return path

    @classmethod
    def load(cls, path: str | Path | None = None, installed: set[str] | None = None) -> "TabsModel":
        """Прочитать вкладки; отсутствующий или повреждённый файл даёт обычное начальное состояние."""
        path = Path(path) if path is not None else default_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        return cls.from_dict(data, installed=installed)

    # --- удобные обёртки, чтобы оба имени были доступны и у класса ----------------------------
    @staticmethod
    def default_path() -> Path:
        return default_path()

    @staticmethod
    def restore_note(tab: Tab) -> str:
        return restore_note(tab)

    @staticmethod
    def display_title(tab: Tab) -> str:
        return display_title(tab)