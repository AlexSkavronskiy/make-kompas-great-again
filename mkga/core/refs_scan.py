"""Поиск сборок, которые используют файл (деталь или подсборку), без КОМПАСа (задача M01, п. 2).

Мод «Переименование» перед сменой имени файла показывает, в каких сборках придётся править ссылку. Здесь только
чтение: `.a3d` открывается как ZIP, пути компонентов берутся из записи `Sources` функцией
`mkga.vcs.refs.read_assembly_refs` (формат проверен на настоящей сборке v25). Запись `.a3d` запрещена:
в `Sources` лежат служебные суммы деталей, формат не документирован (`docs/GITCAD_AUDIT.md`).

Прямая ссылка: сборка ссылается на файл сама. Косвенная: сборка ссылается на подсборку, а та (возможно, через
следующие подсборки) на файл. Обход графа защищён от циклов. Пути сравниваются как в Windows, без учёта
регистра: нормализация `mkga.vcs.refs._key` плюс приведение регистра; относительные ссылки разрешаются
`resolve_ref`, поэтому ссылки с Windows-путём (`D:\\...`) можно проверять и в Linux-тестах.
"""

from __future__ import annotations

import ntpath
from collections import deque
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from mkga.vcs.refs import (
    ASSEMBLY_SUFFIX,
    DEFAULT_EXCLUDE,
    _is_windows_absolute,
    _key,
    project_assemblies,
    read_assembly_refs,
    resolve_ref,
)


@dataclass(frozen=True)
class RefHit:
    """Сборка `assembly` использует искомый файл.

    `raw` для прямой ссылки это путь как он записан в сборке; для косвенной это ссылка сборки на
    подсборку, с которой начинается цепочка. `chain` идёт от этой сборки до искомого файла включительно.
    """

    assembly: Path
    raw: str
    direct: bool
    chain: tuple[Path, ...]


@dataclass
class ScanResult:
    """Итог поиска: найденные сборки, нечитаемые сборки и сколько сборок найдено."""

    target: Path
    hits: list[RefHit] = field(default_factory=list)       # прямые первыми, затем по пути сборки
    errors: list[tuple[Path, str]] = field(default_factory=list)  # нечитаемые сборки: путь и причина по-русски
    scanned: int = 0                                      # найдено сборок, включая нечитаемые


def _path_key(path: Path | str) -> str:
    """Ключ сравнения путей: как `_key` в refs.py, но без учёта регистра на любой системе.

    Windows-путь (`D:\\папка\\файл`, UNC) сравнивается через `ntpath`: на Linux такой путь нельзя разрешить
    в локальный, но текстово он должен совпадать с таким же искомым путём.
    """
    text = str(path)
    if _is_windows_absolute(text):
        return "win:" + ntpath.normcase(ntpath.normpath(text)).lower()
    return "fs:" + _key(text).lower()


def _assembly_files(folder: Path, recursive: bool) -> list[Path]:
    """Сборки папки: рекурсивно как `project_assemblies` (без `.git`, `.mkga` и файлов `~$*`/`*.bak`).

    Дополнительно пропускаются папки `backups`: там лежат служебные копии MKGA, а не сборки проекта.
    """
    if recursive:
        found = project_assemblies(folder, list(DEFAULT_EXCLUDE))
        return [path for path in found if not _in_backup_dir(path, folder)]
    out: list[Path] = []
    try:
        names = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return out
    for path in names:
        if not path.is_file() or not path.name.lower().endswith(ASSEMBLY_SUFFIX):
            continue
        if any(fnmatchcase(path.name, pattern) for pattern in DEFAULT_EXCLUDE):
            continue
        out.append(path)
    return out


def _in_backup_dir(path: Path, folder: Path) -> bool:
    """Лежит ли сборка в служебной папке `backups` (регистр как в Windows)."""
    try:
        parts = path.relative_to(folder).parts
    except ValueError:
        return False
    return any(part.lower() == "backups" for part in parts[:-1])


def build_ref_graph(folder: str | Path, *, recursive: bool = True) -> tuple[
        dict[Path, list[tuple[str, Path]]], list[tuple[Path, str]]]:
    """Граф ссылок: сборка → список `(как записано, путь компонента)`.

    Читаются только сборки внутри `folder` (рекурсивно или только верхний уровень). Компонент, путь которого
    на этой системе не разрешить (Windows-диск на Linux), остаётся в графе путём из текста ссылки.
    Нечитаемая сборка не роняет обход: она попадает в список ошибок `(путь, причина по-русски)`.
    """
    root = Path(folder)
    graph: dict[Path, list[tuple[str, Path]]] = {}
    errors: list[tuple[Path, str]] = []
    for assembly in _assembly_files(root, recursive):
        try:
            items: list[tuple[str, Path]] = []
            for raw in read_assembly_refs(assembly):
                local, text = resolve_ref(assembly, raw)
                items.append((raw, local if local is not None else Path(text)))
        except Exception as e:                       # одна плохая сборка не должна ронять весь поиск
            errors.append((assembly, f"не удалось прочитать сборку: {e}"))
            continue
        graph[assembly] = items
    errors.sort(key=lambda item: str(item[0]).lower())
    return graph, errors


def _indirect_hit(start: Path, refs: list[tuple[str, Path]], graph: dict[Path, list[tuple[str, Path]]],
                  by_key: dict[str, Path], target_keys: set[str], target: Path) -> RefHit | None:
    """Ближайшая цепочка `start → подсборка → … → target` (без циклов), если она есть."""
    seen = {_path_key(start)}
    queue: deque[tuple[Path, tuple[Path, ...], str]] = deque()
    for raw, ref in refs:
        key = _path_key(ref)
        if key in by_key and key not in seen:
            seen.add(key)
            queue.append((by_key[key], (start, by_key[key]), raw))
    while queue:
        current, chain, first_raw = queue.popleft()
        for raw, ref in graph.get(current, ()):
            key = _path_key(ref)
            if key in target_keys:
                return RefHit(start, first_raw, False, (*chain, target))
            if key in by_key and key not in seen:
                seen.add(key)
                queue.append((by_key[key], (*chain, by_key[key]), first_raw))
    return None


def find_users(target: str | Path, folder: str | Path, *, recursive: bool = True,
               indirect: bool = True) -> ScanResult:
    """Найти в `folder` сборки, которые ссылаются на `target` прямо или через подсборки.

    `recursive=False` смотрит только сборки верхнего уровня папки; `indirect=False` ищет только прямые
    ссылки. Одна нечитаемая сборка не роняет поиск: она попадает в `errors`. Файлы не изменяются.
    """
    target_path = Path(target)
    target_keys = {_path_key(target_path)}
    # Относительный путь удобнее понимать от папки поиска (как ссылку внутри проекта); путь от текущего
    # каталога тоже остаётся в силе. Windows-путь на Linux относительным не считаем.
    if not target_path.is_absolute() and not _is_windows_absolute(str(target_path)):
        target_keys.add(_path_key(Path(folder) / target_path))
    graph, errors = build_ref_graph(folder, recursive=recursive)
    by_key = {_path_key(assembly): assembly for assembly in graph}
    hits: list[RefHit] = []
    for assembly, refs in graph.items():
        direct_raw = next((raw for raw, ref in refs if _path_key(ref) in target_keys), None)
        if direct_raw is not None:
            hits.append(RefHit(assembly, direct_raw, True, (assembly, target_path)))
            continue
        if not indirect or _path_key(assembly) in target_keys:
            continue                     # саму сборку-цель через цикл не считаем своим пользователем
        hit = _indirect_hit(assembly, refs, graph, by_key, target_keys, target_path)
        if hit is not None:
            hits.append(hit)
    hits.sort(key=lambda hit: (not hit.direct, str(hit.assembly).lower()))
    return ScanResult(target=target_path, hits=hits, errors=errors, scanned=len(graph) + len(errors))


__all__ = ["RefHit", "ScanResult", "build_ref_graph", "find_users"]