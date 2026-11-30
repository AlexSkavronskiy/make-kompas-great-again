"""Мод «Каталог комплектующих» для инструментов ИИ (A04, п. 6.1): каталог и модули мода.

Инструменты MCP и чат хаба берут каталог ОТСЮДА, а не импортируют мод напрямую: мод «components» может быть
установлен (`%APPDATA%\\MKGA\\mods\\components`), прийти в поставке (`bundled/` рядом с exe, архив из
`bundled/index.json`) или лежать в исходниках репозитория (`mods/components`). Порядок поиска такой же, как
у запуска мода: сначала установленный, потом из поставки, потом из исходников.

Каталог загружается тем же кодом мода, что и в окне (`load_catalog(builtin, user_dir, names_file)` из
`main.py` мода), поэтому свои стандарты и свои имена пользователя видны инструментам ИИ.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

from ..bundled import bundled_by_id, load_bundled
from ..installer import InstallError, default_mods_dir, install_zip
from ..manifest import MANIFEST_NAME
from .tools import local_dir

MOD_ID = "components"
PACKAGE = "mkga_components"
MOD_NAME = "Каталог комплектующих"

#: Загруженные каталоги: ключ «папка мода|папка данных». Импорт пакета мода кэширует сам Python.
_cache: dict[str, SimpleNamespace] = {}


class ComponentsUnavailable(RuntimeError):
    """Мод «Каталог комплектующих» не найден или не загрузился (текст понятен пользователю)."""


def _is_mod(directory: Path) -> bool:
    """Похожа ли папка на установленный мод (есть манифест и пакет `mkga_components`)."""
    return (directory / MANIFEST_NAME).is_file() and (directory / PACKAGE).is_dir()


def _repo_mod_dir() -> Path:
    """Мод в исходниках: `<репозиторий>/mods/components` рядом с пакетом `mkga`."""
    return Path(__file__).resolve().parents[2] / "mods" / MOD_ID


def _bundled_mod_dir() -> Path | None:
    """Мод из поставки: архив распаковывается в служебную папку MKGA один раз (папка по хешу архива)."""
    mods, _problems = load_bundled()
    archive = bundled_by_id(mods).get(MOD_ID)
    if archive is None:
        return None
    target = local_dir() / "bundled" / archive.sha256[:16]
    mod_dir = target / MOD_ID
    if not _is_mod(mod_dir):
        try:
            install_zip(archive.path, target, expected_id=archive.id, expected_sha256=archive.sha256)
        except (InstallError, OSError) as e:
            # Битый архив поставки: понятная ошибка вместо падения на распаковке.
            raise ComponentsUnavailable(f"мод «{MOD_NAME}» из поставки не распаковался: {e}") from e
    return mod_dir


def _find_mod_dir() -> Path:
    """Папка мода по порядку: установленный, из поставки, из исходников репозитория."""
    installed = default_mods_dir() / MOD_ID
    if _is_mod(installed):
        return installed
    from_bundle = _bundled_mod_dir()
    if from_bundle is not None and _is_mod(from_bundle):
        return from_bundle
    repo = _repo_mod_dir()
    if _is_mod(repo):
        return repo
    raise ComponentsUnavailable(
        f"мод «{MOD_NAME}» ({MOD_ID}) не найден. Установите его в MKGA (окно хаба, кнопка «Установить»). "
        f"Искали: {installed}, мод в поставке (bundled) и исходники репозитория ({repo}).")


def _import_mod(mod_dir: Path):
    """Импортировать пакет мода из его папки (как `mkga/runner.py` для модов) и вернуть нужные модули."""
    if str(mod_dir) not in sys.path:
        sys.path.insert(0, str(mod_dir))
    try:
        return (importlib.import_module(f"{PACKAGE}.catalog"),
                importlib.import_module(f"{PACKAGE}.builder"))
    except ImportError as e:
        raise ComponentsUnavailable(f"мод «{MOD_NAME}» в {mod_dir} не загрузился: {e}") from e


def load_components() -> SimpleNamespace:
    """Каталог мода «components» и его модули: `catalog`, `catalog_module`, `builder_module`, `mod_dir`.

    Свои стандарты и свои имена пользователя читаются из папки данных мода рядом с установленными модами.
    Результат запоминается, повторный вызов ничего не перечитывает.
    """
    mod_dir = _find_mod_dir()
    data_dir = default_mods_dir().parent / "data" / MOD_ID
    key = f"{mod_dir}|{data_dir}"
    cached = _cache.get(key)
    if cached is not None:
        return cached
    catalog_module, builder_module = _import_mod(mod_dir)
    try:
        catalog = catalog_module.load_catalog(mod_dir / "data", data_dir / "standards",
                                              data_dir / "names.json")
    except (OSError, ValueError) as e:
        raise ComponentsUnavailable(f"каталог мода «{MOD_NAME}» не загрузился: {e}") from e
    if not getattr(catalog, "standards", None):
        problems = "; ".join(getattr(catalog, "problems", [])[:3])
        raise ComponentsUnavailable(
            f"каталог мода «{MOD_NAME}» пуст: в {mod_dir / 'data' / 'standards'} нет ни одного стандарта"
            + (f" ({problems})" if problems else ""))
    result = SimpleNamespace(catalog=catalog, catalog_module=catalog_module,
                             builder_module=builder_module, mod_dir=mod_dir)
    _cache[key] = result
    return result
