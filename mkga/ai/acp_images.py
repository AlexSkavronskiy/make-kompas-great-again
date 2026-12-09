"""Картинки из содержимого ACP (задача A20), без tkinter.

Агент ACP присылает результат инструмента в `tool_call` / `tool_call_update` полем `content`:
текст, картинки `image`, ссылки `resource_link` на файлы и встроенные ресурсы `resource` с `blob`.
Здесь они превращаются в единый вид для окна мода::

    {"mime": "image/png", "data": b"...", "name": "part.png"}

Файлы по `resource_link` читаются только из разрешённых папок MKGA (`allowed_image_dirs`):
служебная временная папка MCP и папка вложений диалогов. Путь разрешается через `resolve()`,
поэтому выход наружу и символическая ссылка из разрешённой папки наружу не проходят.
"""

from __future__ import annotations

import base64
import binascii
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

#: предел одной картинки (как у вложений A17)
MAX_IMAGE_BYTES = 20 * 1024 * 1024

#: форматы ссылок, которые принимает окно (JPEG без Pillow показывается заглушкой)
VIEW_MIMES = ("image/png", "image/jpeg", "image/gif")
_EXT_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif"}
_MIME_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}


def allowed_image_dirs() -> list[Path]:
    """Папки MKGA, из которых агенту разрешено показывать файлы-картинки.

    - ``<work_dir>/tmp`` (по умолчанию ``%LOCALAPPDATA%\\MKGA\\mcp\\tmp``, при ``MKGA_HOME`` это
      ``$MKGA_HOME/mcp/tmp``): временные папки инструментов MCP, включая ``image-*`` для картинок деталей;
    - ``<data_dir>/conversations`` (по умолчанию ``%APPDATA%\\MKGA\\data\\chat\\conversations``,
      при ``MKGA_HOME`` это ``$MKGA_HOME/data/chat/conversations``): копии вложений человека (A17).

    Папки не создаются: отсутствие папки просто означает, что ссылок из неё не будет.
    """
    from .paths import data_dir

    try:
        from ..mcp.tools import local_dir
        tmp = local_dir() / "tmp"
    except Exception:  # noqa: BLE001 - без MCP-слоя остаются только вложения
        tmp = None
    result = [tmp] if tmp is not None else []
    result.append(data_dir() / "conversations")
    return result


def _mime(value) -> str:
    text = str(value or "").split(";", 1)[0].strip().lower()
    if text == "image/jpg":
        return "image/jpeg"
    return text


def _sniff_mime(data: bytes) -> str:
    head = bytes(data[:16])
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _name_from_uri(uri: str) -> str:
    text = str(uri or "")
    if text.lower().startswith("file:"):
        text = url2pathname(urlparse(text).path)
    else:
        text = text.replace("\\", "/")
    return text.rstrip("/").rsplit("/", 1)[-1]


def _default_name(mime: str) -> str:
    return "картинка" + _MIME_EXT.get(mime, ".png")


def _decoded(value, limit: int) -> bytes | None:
    """base64 (обычная строка, data: URL или уже байты) -> байты; None, если это не картинка по размеру."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        return data if 0 < len(data) <= limit else None
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.startswith("data:"):
        header, sep, payload = text.partition(",")
        if not sep or ";base64" not in header.lower():
            return None
        text = payload
    compact = "".join(text.split())
    # base64 увеличивает данные примерно на 4/3: лишнее не декодируем
    if not compact or len(compact) > (limit * 4 // 3) + 8:
        return None
    try:
        data = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        return None
    return data if 0 < len(data) <= limit else None


def _local_path(uri) -> Path | None:
    """file: URI или обычный путь -> Path; сетевые URI не принимаем."""
    if isinstance(uri, Path):
        return uri
    if not isinstance(uri, str) or not uri.strip():
        return None
    text = uri.strip()
    if text.lower().startswith("file:"):
        parsed = urlparse(text)
        if parsed.scheme != "file" or parsed.query or parsed.fragment:
            return None
        path = url2pathname(parsed.path)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            path = f"//{parsed.netloc}{path}"
        return Path(path)
    parsed = urlparse(text)
    # схема из одной буквы это диск Windows (C:\...), а не сетевой адрес
    if parsed.scheme and len(parsed.scheme) > 1:
        return None
    return Path(text)


def _safe_file(path: Path, allowed_dirs) -> Path | None:
    """Существующий файл внутри одной из разрешённых папок (после resolve), иначе None."""
    roots = []
    for folder in allowed_dirs or []:
        try:
            roots.append(Path(folder).resolve())
        except (OSError, RuntimeError, TypeError):
            continue
    if not roots:
        return None
    try:
        resolved = Path(path).resolve()
    except (OSError, RuntimeError, TypeError):
        return None
    for root in roots:
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        try:
            if resolved.is_file():
                return resolved
        except OSError:
            pass
        return None
    return None


def _direct_image(block: dict, limit: int) -> dict | None:
    data = _decoded(block.get("data"), limit)
    if data is None:
        return None
    mime = _mime(block.get("mimeType") or block.get("mime"))
    if not mime.startswith("image/"):
        mime = _sniff_mime(data)
    if not mime.startswith("image/"):
        return None
    name = str(block.get("name") or block.get("title") or "").strip()
    if not name:
        name = _name_from_uri(str(block.get("uri") or "")) or _default_name(mime)
    return {"mime": mime, "data": data, "name": name}


def _resource_link(block: dict, allowed_dirs, limit: int) -> dict | None:
    path = _local_path(block.get("uri"))
    if path is None or path.suffix.lower() not in _EXT_MIME:
        return None
    mime = _mime(block.get("mimeType") or block.get("mime"))
    if mime and mime not in VIEW_MIMES:
        return None
    if not mime:
        mime = _EXT_MIME[path.suffix.lower()]
    found = None
    if path.is_absolute() or path.drive:
        found = _safe_file(path, allowed_dirs)
    else:
        # относительный путь пробуем от каждой разрешённой папки, затем от рабочей папки процесса
        for folder in allowed_dirs or []:
            found = _safe_file(Path(folder) / path, allowed_dirs)
            if found is not None:
                break
        if found is None:
            found = _safe_file(path, allowed_dirs)
    if found is None:
        return None
    try:
        if found.stat().st_size > limit:
            return None
        data = found.read_bytes()
    except OSError:
        return None
    if not 0 < len(data) <= limit:
        return None
    name = str(block.get("name") or "").strip() or found.name
    return {"mime": mime, "data": data, "name": name}


def _embedded_resource(block: dict, limit: int) -> dict | None:
    resource = block.get("resource")
    if not isinstance(resource, dict):
        return None
    blob = resource.get("blob")
    if blob is None:
        return None
    data = _decoded(blob, limit)
    if data is None:
        return None
    uri = str(resource.get("uri") or "")
    mime = _mime(resource.get("mimeType") or resource.get("mime"))
    if not mime.startswith("image/"):
        mime = _EXT_MIME.get(Path(_name_from_uri(uri)).suffix.lower(), "") or _sniff_mime(data)
    if not mime.startswith("image/"):
        return None
    name = str(resource.get("name") or block.get("name") or "").strip()
    if not name:
        name = _name_from_uri(uri) or _default_name(mime)
    return {"mime": mime, "data": data, "name": name}


def _items(content) -> list[dict]:
    """Плоский список блоков: `{type: "content", content: {...}}` разворачиваем, остальное оставляем."""
    if isinstance(content, dict):
        content = [content]
    if not isinstance(content, (list, tuple)):
        return []
    result: list[dict] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "content":
            inner = item.get("content")
            if isinstance(inner, (list, tuple, dict)):
                result.extend(_items(inner))
            continue
        result.append(item)
    return result


def extract_images(content: list, allowed_dirs: list[Path]) -> list[dict]:
    """Картинки из массива `content` ACP (`tool_call` / `tool_call_update`).

    Понимает обёртку ``{"type": "content", "content": {...}}`` и сами блоки:

    - ``{"type": "image", "data": <base64>, "mimeType": ...}``;
    - ``{"type": "resource_link", "uri": <file: URI или путь>, "mimeType": ..., "name": ...}``:
      только локальный PNG/JPEG/GIF внутри ``allowed_dirs``;
    - ``{"type": "resource", "resource": {"uri": ..., "mimeType": ..., "blob": <base64>}}``.

    Возвращает список ``{"mime": str, "data": bytes, "name": str}`` в порядке следования.
    Битые, пустые, слишком большие (больше ``MAX_IMAGE_BYTES``) и недоступные блоки пропускаются.
    """
    images: list[dict] = []
    for block in _items(content):
        kind = block.get("type")
        found = None
        if kind == "image":
            found = _direct_image(block, MAX_IMAGE_BYTES)
        elif kind == "resource_link":
            found = _resource_link(block, allowed_dirs, MAX_IMAGE_BYTES)
        elif kind == "resource":
            found = _embedded_resource(block, MAX_IMAGE_BYTES)
        if found is not None:
            images.append(found)
    return images


__all__ = ["MAX_IMAGE_BYTES", "VIEW_MIMES", "allowed_image_dirs", "extract_images"]