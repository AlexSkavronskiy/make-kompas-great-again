"""Созданная ИИ модель: данные карточки результата, ссылки на файлы и открытие (A23, без Tk).

Инструменты `recipe_create`, `part_create_from_standard` и `assembly_create` возвращают путь
созданного документа в поле `path` (и список `files`). Здесь эти данные превращаются в
`CreatedModel`, а в тексте ответа агента находятся пути к документам КОМПАС. Открытие выполняется
только через `Kompas.open_document`, показ в Проводнике это отдельный процесс без shell.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse
from urllib.request import url2pathname

from ..mcp.tools import DATA_MARKER

__all__ = [
    "CreatedModel",
    "find_created",
    "find_paths",
    "open_in_kompas",
    "show_in_folder",
    "CREATE_TOOLS",
    "DOCUMENT_SUFFIXES",
]

CREATE_TOOLS = ("recipe_create", "part_create_from_standard", "assembly_create")
DOCUMENT_SUFFIXES = (".m3d", ".a3d", ".cdw", ".frw", ".spw")

_EXT_RE = re.compile(r"\.(?:m3d|a3d|cdw|frw|spw)(?![\w-])(?!\.[\w-])", re.IGNORECASE)
_DRIVE_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]")
_UNC_RE = re.compile(r"\\\\")
_URI_RE = re.compile(r"file://", re.IGNORECASE)
_TILDE_RE = re.compile(r"(?<![\w])~[\\/]")
_URI_SPAN_RE = re.compile(r"(?<![A-Za-z0-9+.-])([A-Za-z][A-Za-z0-9+.-]+)://[^\s<>\"'`]*")


@dataclass(frozen=True)
class CreatedModel:
    """Что показать в карточке: имя, файл модели и картинка (если инструмент её вернул)."""

    name: str
    path: Path
    image: bytes | None = None

    @property
    def image_bytes(self) -> bytes | None:
        """Синоним `image` для вызывающего кода."""
        return self.image


# --- разбор результата инструмента -----------------------------------------------------------------

def _tool_kind(tool_name: Any) -> str:
    """Имя инструмента без возможного префикса MCP (`mcp__mkga__recipe_create`)."""
    name = str(tool_name or "").strip()
    if name in CREATE_TOOLS:
        return name
    tail = name.rsplit("__", 1)[-1].rsplit(".", 1)[-1].rsplit(":", 1)[-1]
    return tail if tail in CREATE_TOOLS else ""


def _decode_image(value: Any) -> bytes | None:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value) or None
    if not isinstance(value, str) or not value.strip():
        return None
    if value.startswith("data:"):
        _prefix, _sep, value = value.partition(",")
    try:
        return base64.b64decode(value) or None
    except (ValueError, TypeError):
        return None


def _json_after_marker(text: str) -> dict | None:
    if DATA_MARKER not in text:
        return None
    try:
        data = json.loads(text.split(DATA_MARKER, 1)[1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _from_blocks(blocks: Any) -> tuple[dict | None, bytes | None]:
    """Блоки MCP/сообщения: текст с DATA_MARKER и картинка."""
    data: dict | None = None
    fallback: dict | None = None
    image: bytes | None = None
    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            text = str(block.get("text") or "")
            marked = _json_after_marker(text)
            if marked is not None:
                if data is None:
                    data = marked
            elif data is None and fallback is None and text.lstrip().startswith("{"):
                try:
                    parsed = json.loads(text)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict):
                    fallback = parsed
        elif kind == "image":
            image = image or _decode_image(block.get("data") or block.get("bytes"))
    return (data if data is not None else fallback), image


def _result_parts(result_data: Any) -> tuple[dict | None, bytes | None]:
    """Достать данные и картинку из dict результата, ToolResult, сообщения или списка блоков."""
    if result_data is None:
        return None, None
    if hasattr(result_data, "content"):
        return _from_blocks(getattr(result_data, "content"))
    if isinstance(result_data, tuple) and len(result_data) == 2 and isinstance(result_data[0], dict):
        return result_data[0], _decode_image(result_data[1])
    if isinstance(result_data, (list, tuple)):
        return _from_blocks(result_data)
    if not isinstance(result_data, dict):
        if isinstance(result_data, str):
            data = _json_after_marker(result_data)
            if data is None:
                try:
                    parsed = json.loads(result_data)
                except ValueError:
                    parsed = None
                data = parsed if isinstance(parsed, dict) else None
            return data, None
        return None, None
    if isinstance(result_data.get("content"), list):
        return _from_blocks(result_data["content"])
    if isinstance(result_data.get("data"), dict):
        data = result_data["data"]
        image = _decode_image(result_data.get("image") or result_data.get("image_bytes")
                              or result_data.get("image_png_base64"))
        return data, image
    image = _decode_image(result_data.get("image") or result_data.get("image_bytes")
                          or result_data.get("image_png_base64"))
    return result_data, image


def _created_path(kind: str, data: dict) -> Path | None:
    raw = data.get("path")
    if isinstance(raw, (str, os.PathLike)) and raw:
        candidate = Path(raw)
        if candidate.suffix.lower() in DOCUMENT_SUFFIXES:
            return candidate
        raw = None
    if not raw:
        raw_files = data.get("files")
        raw_files = raw_files if isinstance(raw_files, (list, tuple)) else []
        files = [str(item) for item in raw_files if isinstance(item, (str, os.PathLike))]
        preferred = ".a3d" if kind == "assembly_create" else ".m3d"
        chosen = next((item for item in files if item.lower().endswith(preferred)), None)
        if chosen is None:
            chosen = next((item for item in files
                           if item.lower().endswith(DOCUMENT_SUFFIXES)), None)
        raw = chosen
    if not isinstance(raw, (str, os.PathLike)) or not str(raw).strip():
        return None
    path = Path(raw)
    return path if path.suffix.lower() in DOCUMENT_SUFFIXES else None


def find_created(tool_name: str, result_data: Any) -> CreatedModel | None:
    """Созданная модель из результата инструмента, если инструмент её действительно создал.

    Принимает как данные результата (dict после DATA_MARKER), так и сам ToolResult/сообщение с блоками:
    из него берутся и путь, и картинка. Для предпросмотров, ошибок и чужих инструментов возвращает None.
    """
    kind = _tool_kind(tool_name)
    if not kind:
        return None
    if getattr(result_data, "is_error", False):
        return None
    if isinstance(result_data, dict) and result_data.get("is_error"):
        return None
    data, image = _result_parts(result_data)
    if not isinstance(data, dict):
        return None
    path = _created_path(kind, data)
    if path is None:
        return None
    name = data.get("name") or data.get("title")
    if not name:
        summary = data.get("summary")
        if isinstance(summary, dict):
            props = summary.get("props")
            if isinstance(props, dict):
                name = props.get("title")
            name = name or summary.get("name")
    name = str(name).strip() if name else ""
    return CreatedModel(name=name or path.stem, path=path, image=image)


# --- пути в тексте ---------------------------------------------------------------------------------

def _normalize_dirs(allowed_dirs: Iterable[str | os.PathLike] | None) -> list[Path]:
    if allowed_dirs is None:
        return []
    if isinstance(allowed_dirs, (str, os.PathLike)):
        allowed_dirs = [allowed_dirs]
    result = []
    for folder in allowed_dirs:
        try:
            result.append(Path(folder).expanduser().resolve())
        except (OSError, RuntimeError, TypeError, ValueError):
            continue
    return result


def _inside_allowed(path: Path, allowed: list[Path]) -> Path | None:
    """Существующий файл внутри одной из разрешённых папок (симлинк наружу не проходит)."""
    if not allowed:
        return None
    try:
        resolved = path.expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    if not resolved.is_file():
        return None
    for folder in allowed:
        try:
            resolved.relative_to(folder)
        except ValueError:
            continue
        return path
    return None


def _uri_path(raw: str) -> Path | None:
    """`file:` URI -> локальный путь (UNC и Windows-диск учитываются)."""
    try:
        parsed = urlparse(raw)
    except ValueError:
        return None
    if parsed.scheme.lower() != "file":
        return None
    try:
        path = url2pathname(parsed.path)
    except (OSError, ValueError):
        return None
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        path = f"//{parsed.netloc}{path}"
    elif os.name == "nt" and re.match(r"^[\\/][A-Za-z]:[\\/]", path):
        path = path[1:]
    if not path:
        return None
    try:
        return Path(path)
    except (OSError, RuntimeError, ValueError):
        return None


def _candidate_paths(raw: str) -> list[Path]:
    if raw.lower().startswith("file://"):
        path = _uri_path(raw)
        return [path] if path is not None else []
    try:
        path = Path(raw).expanduser() if raw.startswith("~") else Path(raw)
    except (OSError, RuntimeError, ValueError):
        return []
    # Windows-путь на POSIX (и наоборот) не должен считаться относительным именем файла.
    if not path.is_absolute():
        return []
    return [path]


def find_paths(text: str, allowed_dirs: Iterable[str | os.PathLike] | None) -> list[tuple[int, int, Path]]:
    """Найти в тексте существующие пути к документам КОМПАС внутри `allowed_dirs`.

    Возвращает `(start, end, path)` по символам текста: путь Windows, POSIX или `file:` URI.
    Несуществующие файлы, файлы вне разрешённых папок и другие расширения не возвращаются.
    """
    if not isinstance(text, str) or not text:
        return []
    allowed = _normalize_dirs(allowed_dirs)
    if not allowed:
        return []

    uri_spans = [(m.start(), m.end(), m.group(1).lower()) for m in _URI_SPAN_RE.finditer(text)]
    remote_spans = [(start, end) for start, end, scheme in uri_spans if scheme != "file"]
    found: dict[tuple[int, int], Path] = {}
    for match in _EXT_RE.finditer(text):
        end = match.end()
        uri = next((span for span in uri_spans if span[0] <= match.start() < span[1]), None)
        if uri is not None:
            if uri[2] != "file":
                continue  # http(s) и другие ссылки это не локальный путь
            starts = {uri[0]}
        else:
            line_start = max(text.rfind("\n", 0, match.start()), text.rfind("\r", 0, match.start())) + 1
            before = text[line_start:match.start()]
            drive_starts = {line_start + m.start() for m in _DRIVE_RE.finditer(before)}
            unc_starts = {line_start + m.start() for m in _UNC_RE.finditer(before)}
            starts = set(drive_starts) | set(unc_starts)
            starts.update(line_start + m.start() for m in _URI_RE.finditer(before))
            starts.update(line_start + m.start() for m in _TILDE_RE.finditer(before))
            starts.update(line_start + m.start() for m in re.finditer("/", before))
            for prefix_start in drive_starts | unc_starts:
                # `C:/tmp/a.m3d` на POSIX это не путь `/tmp/a.m3d`: часть после диска не ищем отдельно.
                if not _EXT_RE.search(text[prefix_start:match.start()]):
                    starts = {s for s in starts
                              if not (s > prefix_start and text[s:s + 1] == "/")}
            starts = {s for s in starts
                      if not any(left <= s < right for left, right in remote_spans)}
        for start in starts:
            raw = text[start:end]
            for candidate in _candidate_paths(raw):
                resolved = _inside_allowed(candidate, allowed)
                if resolved is not None:
                    found[(start, end)] = resolved
                    break

    # Один URI содержит ещё и POSIX-путь: оставляем самый длинный вариант, без пересечений.
    ordered = sorted(found.items(), key=lambda item: (-(item[0][1] - item[0][0]), item[0][0]))
    chosen: list[tuple[int, int, Path]] = []
    for (start, end), path in ordered:
        if any(start < other_end and other_start < end for other_start, other_end, _ in chosen):
            continue
        chosen.append((start, end, path))
    chosen.sort(key=lambda item: item[0])
    return chosen


# --- действия --------------------------------------------------------------------------------------

def open_in_kompas(kompas: Any, path: str | os.PathLike) -> str:
    """Открыть документ в запущенном КОМПАС и вернуть сообщение для человека.

    Уже открытый файл КОМПАС возвращает как тот же документ (второй вкладки не появляется), поэтому
    отдельно его закрывать или проверять не нужно.
    """
    target = Path(path)
    try:
        kompas.open_document(target, visible=True)
    except Exception as e:  # noqa: BLE001 - сообщение показывается в карточке/журнале
        return f"Не удалось открыть в КОМПАС: {e}"
    return f"Документ открыт в КОМПАС: {target}"


def show_in_folder(path: str | os.PathLike) -> bool:
    """Показать файл в Проводнике (Windows). На других ОС ничего не делает и возвращает False."""
    if sys.platform != "win32":
        return False
    try:
        subprocess.Popen(["explorer", f"/select,{Path(path)}"], shell=False)
    except OSError:
        return False
    return True
