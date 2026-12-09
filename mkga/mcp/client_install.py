"""Подключение и отключение MKGA в приложениях ИИ одной кнопкой: Claude Desktop, Claude Code, Codex,
Antigravity.

Человек работает в приложении провайдера по своей подписке, а приложение запускает MCP-сервер MKGA
(`mkga-cli.exe mcp`) и получает его инструменты. Здесь только запись настройки «сервер mkga» в файл
приложения:

- Claude Desktop: `%APPDATA%\\Claude\\claude_desktop_config.json`, ключ `mcpServers.mkga`;
- Claude Code (терминал, VS Code и вкладка Code в Claude Desktop): `~/.claude.json`, ключ `mcpServers.mkga`
  (область «user», как `claude mcp add --scope user`);
- Codex: `~/.codex/config.toml` (или `%CODEX_HOME%`), таблица `[mcp_servers.mkga]`;
- Antigravity (CLI и IDE): `~/.gemini/config/mcp_config.json`, ключ `mcpServers.mkga` (старые сборки IDE
  читают `~/.gemini/antigravity/mcp_config.json`, их MKGA не меняет).

Это файлы пользователя: запись только через сессию отката (`BackupStore().begin`), откат `mkga undo <id>`.
Остальные серверы, ключи и настройки в файлах не трогаются. Повреждённый файл не перезаписывается.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..core.safe_io import BackupStore, Session
from .client_config import (SERVER_NAME, ClientConfigError, _codex, _json,
                            claude_desktop_config_path, client_entry)

__all__ = ["Client", "CLIENTS", "ClientConfigError", "ClientState", "connect", "disconnect", "state"]


def _home() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home()) if os.name == "nt" else Path.home()


def claude_code_config_path() -> Path:
    """Настройки Claude Code уровня пользователя (общие для терминала, VS Code и вкладки Code)."""
    return _home() / ".claude.json"


def codex_config_path() -> Path:
    base = os.environ.get("CODEX_HOME")
    return Path(base) / "config.toml" if base else _home() / ".codex" / "config.toml"


def antigravity_config_path() -> Path:
    """Общие настройки MCP Antigravity (CLI и IDE): `~/.gemini/config/mcp_config.json`."""
    return _home() / ".gemini" / "config" / "mcp_config.json"


# ------------------------------------------------------------- JSON (Claude, Antigravity)


def _read_json(path: Path) -> tuple[str | None, dict]:
    if not path.is_file():
        return None, {}
    raw = path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError as exc:
        raise ClientConfigError(f"{path}: файл настроек повреждён ({exc}). MKGA его не перезаписывает.") from exc
    if not isinstance(data, dict):
        raise ClientConfigError(f"{path}: ожидается объект JSON")
    servers = data.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise ClientConfigError(f"{path}: поле 'mcpServers' должно быть объектом")
    return raw, data


def _json_entry(client_id: str, read_only: bool) -> dict:
    entry = client_entry(read_only)
    if client_id == "claude-code":
        return {"type": "stdio", **entry}
    return entry


def _json_has(path: Path) -> bool:
    _raw, data = _read_json(path)
    return SERVER_NAME in data.get("mcpServers", {})


def _json_text(path: Path, entry: dict | None) -> tuple[str | None, str]:
    """Старый текст и новый (entry=None удаляет сервер mkga)."""
    raw, data = _read_json(path)
    servers = data.setdefault("mcpServers", {})
    if entry is None:
        servers.pop(SERVER_NAME, None)
    else:
        servers[SERVER_NAME] = entry
    return raw, _json(data) + "\n"


# --------------------------------------------------------------------------- TOML (Codex)

_TABLE = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")


def _toml_check(path: Path, text: str) -> None:
    try:
        import tomllib
    except ImportError:  # pragma: no cover - Python < 3.11
        return
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ClientConfigError(f"{path}: файл настроек повреждён ({exc}). MKGA его не перезаписывает.") from exc


def _toml_split(text: str) -> tuple[list[str], list[str], list[str]]:
    """Строки до таблицы mkga (и её подтаблиц), сама таблица, строки после."""
    lines = text.splitlines()
    own = (f"mcp_servers.{SERVER_NAME}", f'mcp_servers."{SERVER_NAME}"')
    start = end = None
    for index, line in enumerate(lines):
        match = _TABLE.match(line)
        if not match:
            continue
        name = match.group(1).replace(" ", "")
        mine = any(name == key or name.startswith(key + ".") for key in own)
        if mine and start is None:
            start = index
        elif start is not None and end is None and not mine:
            end = index
    if start is None:
        return lines, [], []
    end = len(lines) if end is None else end
    return lines[:start], lines[start:end], lines[end:]


def _toml_has(path: Path) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8-sig")
    _toml_check(path, text)
    return bool(_toml_split(text)[1])


def _toml_text(path: Path, read_only: bool | None) -> tuple[str | None, str]:
    """Старый текст и новый (read_only=None удаляет таблицу mkga)."""
    raw = path.read_text(encoding="utf-8-sig") if path.is_file() else None
    text = raw or ""
    _toml_check(path, text)
    before, _mine, after = _toml_split(text)
    while before and not before[-1].strip():
        before.pop()
    parts: list[str] = []
    if before:
        parts.append("\n".join(before))
    if read_only is not None:
        parts.append(_codex(client_entry(read_only)))
    if after:
        parts.append("\n".join(after).strip("\n"))
    new = "\n\n".join(part for part in parts if part.strip())
    new = new + "\n" if new else ""
    _toml_check(path, new)
    return raw, new


# --------------------------------------------------------------------------- клиенты


@dataclass(frozen=True)
class Client:
    id: str
    title: str
    note: str                         # что сделать после подключения
    path: Callable[[], Path]
    detect: Callable[[], bool]        # приложение установлено (по папке настроек или программе)
    windows: tuple[str, ...] = ()     # имена exe окон для «Рядом с КОМПАС»


def _local_appdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or _home() / "AppData" / "Local")


def _detect_claude_desktop() -> bool:
    return claude_desktop_config_path().parent.is_dir() or (_local_appdata() / "AnthropicClaude").is_dir()


def _detect_claude_code() -> bool:
    return claude_code_config_path().is_file() or bool(shutil.which("claude"))


def _detect_codex() -> bool:
    return codex_config_path().parent.is_dir() or bool(shutil.which("codex"))


def _detect_antigravity() -> bool:
    return (_home() / ".gemini").is_dir() or bool(shutil.which("agy"))


CLIENTS: tuple[Client, ...] = (
    Client("claude-desktop", "Claude Desktop",
           "Перезапустите Claude Desktop (закройте и в трее тоже). Инструменты MKGA появятся в чате.",
           claude_desktop_config_path, _detect_claude_desktop, ("claude.exe",)),
    Client("claude-code", "Claude Code",
           "Работает в терминале, в VS Code и на вкладке Code в Claude Desktop. Начните новый сеанс Claude Code.",
           claude_code_config_path, _detect_claude_code, ("code.exe", "windowsterminal.exe")),
    Client("codex", "Codex",
           "Начните новый сеанс Codex (терминал или расширение VS Code).",
           codex_config_path, _detect_codex, ("code.exe", "windowsterminal.exe", "codex.exe")),
    Client("antigravity", "Antigravity",
           "Перезапустите Antigravity или нажмите Refresh в Manage MCP Servers.",
           antigravity_config_path, _detect_antigravity),
)


def client(client_id: str) -> Client:
    for item in CLIENTS:
        if item.id == client_id:
            return item
    raise KeyError(client_id)


@dataclass
class ClientState:
    client: Client
    installed: bool
    connected: bool
    error: str = ""


def state(client_id: str) -> ClientState:
    """Установлено ли приложение и прописан ли в нём MKGA. Ничего не пишет."""
    item = client(client_id)
    try:
        path = item.path()
        connected = _toml_has(path) if item.id == "codex" else _json_has(path)
        return ClientState(item, item.detect() or path.is_file(), connected)
    except (ClientConfigError, OSError) as exc:
        return ClientState(item, True, False, str(exc))


def _new_text(item: Client, read_only: bool | None) -> tuple[str | None, str]:
    path = item.path()
    if item.id == "codex":
        return _toml_text(path, read_only)
    entry = None if read_only is None else _json_entry(item.id, read_only)
    return _json_text(path, entry)


def _write(item: Client, read_only: bool | None, title: str, store: Any, dry_run: bool) -> Session:
    path = item.path()
    if read_only is None and not state(item.id).connected:
        store = store if store is not None else BackupStore()
        with store.begin("mcp", title, dry_run=dry_run) as session:
            pass                      # нечего убирать: файл не трогаем
        return session
    raw, text = _new_text(item, read_only)
    store = store if store is not None else BackupStore()
    with store.begin("mcp", title, dry_run=dry_run) as session:
        if raw != text:
            session.write_text(path, text)
    return session


def connect(client_id: str, read_only: bool = False, store: Any = None, dry_run: bool = False) -> Session:
    """Прописать MKGA в приложение. Повторный вызов обновляет запись (например, новый путь к exe)."""
    item = client(client_id)
    return _write(item, read_only, f"Подключить MKGA к {item.title}", store, dry_run)


def disconnect(client_id: str, store: Any = None, dry_run: bool = False) -> Session:
    """Убрать MKGA из приложения (остальное в файле не трогается)."""
    item = client(client_id)
    return _write(item, None, f"Отключить MKGA от {item.title}", store, dry_run)


def server_ready() -> str:
    """Пусто, если команда сервера будет работать; иначе текст проблемы (например, нет mkga-cli.exe)."""
    from .client_config import server_command
    command = server_command()
    if getattr(sys, "frozen", False) and not Path(command[0]).is_file():
        return f"Не найден {command[0]}: MKGA собран без mkga-cli.exe, приложение не сможет запустить сервер."
    return ""

