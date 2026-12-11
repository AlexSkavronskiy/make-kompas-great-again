"""Запуск мода: контекст, вызов run(ctx) и открытие вкладки хаба (T10).

Для вкладки entry-модуль загружается один раз на путь к файлу: несколько вкладок
одного мода используют один и тот же код, но каждая получает свой ModContext.
Изменения кода мода видны после перезапуска процесса хаба.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
import threading
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Sequence

from .core.kompas import KompasVersionError
from .core.safe_io import BackupStore, Session
from .core.settings import Settings
from .core.versions import REFUSE, WARN, check_version
from .manifest import Manifest, load_manifest
from .tab_api import TabHandle, TabMod


@dataclass
class ModContext:
    """Всё, что мод получает при запуске.

    kompas() подключается к КОМПАСу лениво, поэтому моды, которым КОМПАС не
    нужен (и тесты на Linux), работают без него.
    """

    mod_dir: Path
    data_dir: Path
    log: Callable[[str], None] = print
    connect: Callable[[], Any] | None = None
    mod_id: str = ""
    backups: BackupStore | None = None
    # Версии КОМПАСа, на которых мод проверен (из манифеста). None: сверку не делать.
    tested_versions: Sequence[int] | None = None
    # Спросить пользователя «продолжить?» (для предупреждений о версии). None: отказ без вопроса.
    confirm: Callable[[str], bool] | None = None
    # Вкладка хаба (T10); у мода, запущенного отдельным окном, None.
    tab: TabHandle | None = None
    # Подключение по потокам: COM-объект принадлежит потоку, который его получил (в другом потоке
    # 0x8001010E), а окно ходит в КОМПАС из нескольких потоков сразу (действие и опрос выделения).
    _kompas_by_thread: dict = field(default_factory=dict, init=False, repr=False)
    _settings: Settings | None = field(default=None, init=False, repr=False)
    # Версия, уже сверенная и записанная в журнал: окно переподключается в каждом рабочем потоке
    # (опрос выделения раз в 1,5 с), и сообщение о версии не должно повторяться.
    _checked_version: Any = field(default=None, init=False, repr=False)

    @property
    def settings(self) -> Settings:
        """Настройки мода (JSON в папке данных мода). Читаются и пишутся безопасно."""
        if self._settings is None:
            self._settings = Settings(self.data_dir / "settings.json", log=self.log)
        return self._settings

    def store(self) -> BackupStore:
        """Хранилище журнала отката: создаётся при первом обращении, дальше возвращается то же самое.

        Нужно, когда сессию отката открывает не окно мода, а ядро (получение, слияние, `Repo.init`):

            sync.pull(ctx.store(), ...)
            repo.init(store=ctx.store())
        """
        if self.backups is None:
            self.backups = BackupStore()
        return self.backups

    def session(self, title: str, dry_run: bool = False) -> Session:
        """Сессия безопасной записи файлов с откатом (mkga.core.safe_io).

        Мод пишет и удаляет файлы пользователя ТОЛЬКО через неё:

            with ctx.session("Заменить обозначения") as s:
                s.write_text(path, text)

        dry_run=True ничего не меняет и даёт s.changes для показа пользователю.
        """
        return self.store().begin(self.mod_id or self.mod_dir.name, title, dry_run=dry_run)

    def kompas(self):
        """Подключение к КОМПАСу (при первом вызове в этом потоке) со сверкой версии с манифестом мода."""
        key = threading.get_ident()
        k = self._kompas_by_thread.get(key)
        if k is None:
            connect = self.connect
            if connect is None:
                from .core.kompas import connect as default_connect
                connect = default_connect
            k = connect()
            self._check_version(k)
            self._kompas_by_thread[key] = k
        return k

    def reset_kompas(self) -> None:
        """Забыть подключение текущего потока (следующий ctx.kompas() в нём подключится заново)."""
        self._kompas_by_thread.pop(threading.get_ident(), None)

    def _check_version(self, k) -> None:
        if self.tested_versions is None:
            return
        version = tuple(k.version)
        if version == self._checked_version:
            return
        verdict = check_version(version, self.tested_versions)
        self.log(verdict.message)  # версия попадает в журнал (один раз на версию)
        if verdict.level == REFUSE:
            raise KompasVersionError(verdict.message)
        if verdict.level == WARN and not (self.confirm and self.confirm(verdict.message)):
            raise KompasVersionError(verdict.message + " Подтверждения не получено, запуск отменён.")
        self._checked_version = version


def _make_context(
    mod_dir: Path,
    manifest: Manifest,
    *,
    data_dir: Path,
    connect: Callable[[], Any] | None = None,
    confirm: Callable[[str], bool] | None = None,
    log: Callable[[str], None] | None = None,
    backups: BackupStore | None = None,
    tab: TabHandle | None = None,
) -> ModContext:
    """Собрать контекст запуска: данные мода, версии КОМПАСа, подключение и вкладку."""
    ctx = ModContext(
        mod_dir=Path(mod_dir), data_dir=Path(data_dir), connect=connect, confirm=confirm,
        mod_id=manifest.id, backups=backups, tested_versions=manifest.kompas_versions,
        tab=tab, log=print if log is None else log,
    )
    ctx.data_dir.mkdir(parents=True, exist_ok=True)
    return ctx


def run_mod(
    mods_dir: str | Path, mod_id: str, ctx: ModContext | None = None, *,
    connect: Callable[[], Any] | None = None, confirm: Callable[[str], bool] | None = None,
) -> Any:
    """Запустить установленный мод `<mods_dir>/<mod_id>`.

    connect/confirm используются, только если ctx не передан (подмена подключения для
    фейкового КОМПАСа и вопрос пользователю о предупреждениях по версии).
    """
    mod_dir = Path(mods_dir) / mod_id
    if ctx is None:
        manifest = load_manifest(mod_dir)
        ctx = _make_context(mod_dir, manifest,
                            data_dir=mod_dir.parent.parent / "data" / mod_id,
                            connect=connect, confirm=confirm)
    return run_mod_dir(mod_dir, ctx)


def run_mod_dir(
    mod_dir: str | Path, ctx: ModContext | None = None, *,
    connect: Callable[[], Any] | None = None, confirm: Callable[[str], bool] | None = None,
) -> Any:
    """Запустить мод прямо из папки (для разработки, без установки).

    Если ctx не передан, данные мода уходят в папку данных по умолчанию
    (рядом с установленными модами), а не в репозиторий.
    """
    mod_dir = Path(mod_dir)
    manifest = load_manifest(mod_dir)
    if ctx is None:
        from .installer import default_mods_dir
        ctx = _make_context(mod_dir, manifest,
                            data_dir=default_mods_dir().parent / "data" / manifest.id,
                            connect=connect, confirm=confirm)
    if not ctx.mod_id:
        ctx.mod_id = manifest.id
    if ctx.tested_versions is None:
        ctx.tested_versions = manifest.kompas_versions
    ctx.data_dir.mkdir(parents=True, exist_ok=True)

    entry = mod_dir / manifest.entry
    module_name = f"mkga_mod_{manifest.id.replace('-', '_')}"
    spec = importlib.util.spec_from_file_location(module_name, entry)
    if spec is None or spec.loader is None:
        raise ImportError(f"не удалось загрузить {entry}")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(mod_dir))
    try:
        spec.loader.exec_module(module)
        run = getattr(module, "run", None)
        if not callable(run):
            raise AttributeError(f"{manifest.entry}: нет функции run(ctx)")
        return run(ctx)
    finally:
        try:
            sys.path.remove(str(mod_dir))
        except ValueError:
            pass
        sys.modules.pop(module_name, None)


class ModTabError(Exception):
    """Мод не удалось открыть вкладкой: понятный текст для вкладки и журнала."""


# Код entry-файла загружается один раз на путь: вкладки одного мода делят код,
# но получают разные ModContext. Ключ: абсолютный путь к entry-файлу.
_TAB_MODULES: dict[str, ModuleType] = {}
_TAB_MODULES_LOCK = threading.RLock()


def _log_exception(log: Callable[[str], None]) -> None:
    """Полный traceback в журнал; ошибка журнала не должна ронять вкладку."""
    try:
        log(traceback.format_exc())
    except Exception:  # noqa: BLE001
        pass


def _load_tab_module(mod_dir: Path, manifest: Manifest) -> ModuleType:
    """Загрузить entry-модуль для вкладки, кэшируя по пути (один раз на мод)."""
    entry = (mod_dir / manifest.entry).resolve()
    key = str(entry)
    with _TAB_MODULES_LOCK:
        module = _TAB_MODULES.get(key)
        if module is not None:
            return module
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
        module_name = f"mkga_tab_mod_{digest}"
        spec = importlib.util.spec_from_file_location(module_name, entry)
        if spec is None or spec.loader is None:
            raise ImportError(f"не удалось загрузить {entry}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        sys.path.insert(0, str(mod_dir))
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(module_name, None)
            raise
        finally:
            try:
                sys.path.remove(str(mod_dir))
            except ValueError:
                pass
        _TAB_MODULES[key] = module
        return module


class _WidgetTab:
    """Адаптер голого виджета из build_tab к контракту TabMod."""

    def __init__(self, widget: Any) -> None:
        self.widget = widget

    def state(self) -> dict:
        return {}

    def restore(self, state: dict) -> None:
        pass

    def close(self) -> bool:
        return True


def _is_widget(value: Any) -> bool:
    """Проверка Tk-виджета без создания окна (и без падения, если tkinter не установлен)."""
    if value is None:
        return False
    try:
        import tkinter as tk
    except ImportError:
        return hasattr(value, "tk") and hasattr(value, "winfo_exists")
    return isinstance(value, tk.Misc)


def _tab_mod(result: Any, manifest: Manifest) -> TabMod:
    """build_tab вернул TabMod или голый виджет: привести к TabMod."""
    if isinstance(result, TabMod):
        return result
    if _is_widget(result):
        return _WidgetTab(result)
    raise ModTabError(
        f"Мод «{manifest.name}»: build_tab(ctx, parent) должна вернуть TabMod или виджет Tk, "
        f"а вернула {type(result).__name__}."
    )


def open_in_tab(
    mod_dir: str | Path,
    parent: Any,
    *,
    tab: TabHandle,
    data_root: str | Path | None = None,
    fake_kompas: bool = False,
    log: Callable[[str], None] | None = None,
) -> TabMod | None:
    """Построить мод внутри рамки вкладки хаба (контракт: mkga/tab_api.py).

    None: мод должен открыться отдельным процессом, потому что в манифесте
    `"process": "separate"` или в entry-файле нет `build_tab`.

    Entry-модуль загружается один раз на путь (кэш `_TAB_MODULES`), поэтому
    несколько вкладок одного мода используют общий код и модульное состояние,
    но каждая получает свой ModContext, data_dir, подключение и `ctx.tab`.
    """
    mod_dir = Path(mod_dir)
    log_fn = log if log is not None else print
    try:
        manifest = load_manifest(mod_dir)
    except Exception as e:
        _log_exception(log_fn)
        raise ModTabError(f"Не удалось прочитать манифест мода в {mod_dir}: {e}") from e

    if getattr(manifest, "process", "tab") == "separate":
        return None
    try:
        module = _load_tab_module(mod_dir, manifest)
    except Exception as e:
        _log_exception(log_fn)
        raise ModTabError(f"Мод «{manifest.name}»: не удалось загрузить код: {e}") from e
    build_tab = getattr(module, "build_tab", None)
    if not callable(build_tab):
        return None

    if fake_kompas:
        from .core.fake import FakeDocument, make_fake_kompas

        def connect() -> Any:
            return make_fake_kompas(documents=[FakeDocument("Фейковый документ.m3d")])
    else:
        # Обычное подключение в потоке вызова: окна модов работают с КОМПАС в своих рабочих потоках
        # (`run_in_background`: `com_thread()` и `ctx.reset_kompas()`), как в отдельном процессе.
        # Посредник `com_thread.ComProxy` здесь не годится: ядро (`com_iface`, `model3d`) берёт у объектов
        # `_oleobj_`, которого у посредника нет (AttributeError на живом v25, 11.12.2026).
        from .core.kompas import connect as default_connect

        def connect() -> Any:
            return default_connect()

    root = Path(data_root) if data_root is not None else mod_dir.parent.parent / "data"
    try:
        ctx = _make_context(mod_dir, manifest, data_dir=root / manifest.id,
                            connect=connect, confirm=None, log=log_fn,
                            backups=BackupStore(), tab=tab)
        sys.path.insert(0, str(mod_dir))
        try:
            result = build_tab(ctx, parent)
        finally:
            try:
                sys.path.remove(str(mod_dir))
            except ValueError:
                pass
    except ModTabError:
        raise
    except Exception as e:
        _log_exception(log_fn)
        raise ModTabError(f"Мод «{manifest.name}» не смог открыться во вкладке: {e}") from e
    return _tab_mod(result, manifest)
