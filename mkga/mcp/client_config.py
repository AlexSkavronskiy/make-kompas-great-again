"""Подключение ИИ-клиентов к MCP-серверу MKGA (задача A04, шаг 6; нормативно docs/AI_AND_VERSIONS.md 6.1-6.3).

Сервер запускается клиентом по stdio, поэтому клиенту нужна готовая команда:
собранная версия это `mkga-cli.exe` рядом с `MKGA.exe` (`MKGA.exe` собран без консоли и без рабочих
stdin/stdout), из исходников `python -m mkga mcp` с рабочим каталогом в корне репозитория.

    from mkga.mcp import client_config
    client_config.snippets(read_only=True)["claude-desktop"]   # готовый JSON для вставки
    client_config.install_claude_desktop(read_only=True)       # запись в claude_desktop_config.json
    python -m mkga mcp-config [--client ...] [--read-only] [--install] [--dry-run]

Файл настроек Claude Desktop это файл пользователя: он пишется ТОЛЬКО через сессию отката
(`BackupStore().begin(...)`), поэтому изменение можно вернуть командой `mkga undo <id>`.
Повреждённый файл настроек не перезаписывается никогда: лучше понятная ошибка, чем потеря настроек.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from ..core.safe_io import BackupStore, SafeIOError, Session

COMMAND = "mcp-config"
SERVER_NAME = "mkga"
CLIENTS = ("claude-code", "claude-desktop", "vscode", "codex", "cursor", "all")
#: Окно подтверждения записи ждёт человека до 180 с (п. 6.3), поэтому таймаут инструмента в Codex больше.
TOOL_TIMEOUT_SEC = 300
FINAL_NOTE = ("Claude Desktop/клиент нужно перезапустить; КОМПАС должен быть запущен; "
              "запись файлов подтверждается в окне MKGA")
HEADINGS = {
    "claude-code": "Claude Code: выполните в терминале",
    "claude-desktop": "Claude Desktop: добавьте в файл",
    "vscode": "VS Code: добавьте в файл .vscode/mcp.json (папка проекта)",
    "codex": "Codex: добавьте в файл ~/.codex/config.toml",
    "cursor": "Cursor: добавьте в файл .cursor/mcp.json (папка проекта)",
}


class ClientConfigError(ValueError):
    """Файл настроек клиента прочитать нельзя: перезапись запрещена (настройки пользователя целы)."""


# --- команда сервера ---------------------------------------------------------------------------------

def _exe_directory(executable: str) -> str:
    """Папка исполняемого файла с разделителем в конце (понимает `\\` и `/` на любой ОС)."""
    cut = max(executable.rfind("\\"), executable.rfind("/"))
    return executable[:cut + 1] if cut >= 0 else ""


def server_command() -> list[str]:
    """Готовая команда запуска MCP-сервера для клиента.

    Собранная версия: `mkga-cli.exe` рядом с текущим exe (`MKGA.exe` без консоли, stdio у него нет).
    Из исходников: `python -m mkga mcp`.
    """
    if getattr(sys, "frozen", False):
        return [_exe_directory(sys.executable) + "mkga-cli.exe", "mcp"]
    return [sys.executable, "-m", "mkga", "mcp"]


def server_cwd() -> str | None:
    """Рабочий каталог сервера для клиентов, которые его поддерживают.

    Из исходников это корень репозитория (родитель пакета `mkga`): тогда PYTHONPATH не нужен.
    Собранной версии рабочий каталог не нужен: рядом с exe лежит всё, что требуется.
    """
    if getattr(sys, "frozen", False):
        return None
    return str(Path(__file__).resolve().parents[2])


def client_entry(read_only: bool = False) -> dict[str, Any]:
    """Запись вида `{"command": ..., "args": [...]}` (+ `cwd` из исходников) для конфигураций клиентов."""
    command = server_command()
    args = command[1:] + (["--read-only"] if read_only else [])
    entry: dict[str, Any] = {"command": command[0], "args": args}
    repo = server_cwd()
    if repo:            # из исходников: `cwd` понимают не все клиенты, PYTHONPATH понимают все
        entry["env"] = {"PYTHONPATH": repo}
    return entry


# --- готовые тексты для вставки ------------------------------------------------------------------------

def _cmd_quote(arg: str) -> str:
    """Аргумент для командной строки Windows (cmd и PowerShell): путь с пробелом в кавычках."""
    return f'"{arg}"' if " " in arg or "\t" in arg else arg


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _toml_string(value: str) -> str:
    """Строка TOML в кавычках: экранирование JSON для таких путей совпадает с TOML basic string."""
    return json.dumps(value, ensure_ascii=False)


def _codex(entry: dict[str, Any]) -> str:
    lines = [
        f"[mcp_servers.{SERVER_NAME}]",
        f"command = {_toml_string(entry['command'])}",
        f"args = {json.dumps(entry['args'], ensure_ascii=False)}",
        f"tool_timeout_sec = {TOOL_TIMEOUT_SEC}",
    ]
    if "env" in entry:
        pairs = ", ".join(f"{k} = {_toml_string(v)}" for k, v in entry["env"].items())
        lines.append(f"env = {{ {pairs} }}")
    return "\n".join(lines)


def snippets(read_only: bool = False) -> dict[str, str]:
    """Готовые к вставке настройки клиентов. `read_only` добавляет серверу `--read-only`."""
    entry = client_entry(read_only)
    command = " ".join(_cmd_quote(part) for part in [entry["command"], *entry["args"]])
    return {
        # Имя сервера идёт ПЕРВЫМ: `-e` принимает несколько значений и иначе забрал бы имя себе.
        "claude-code": f"claude mcp add {SERVER_NAME} --scope user "
                       + "".join(f"-e {_cmd_quote(f'{k}={v}')} " for k, v in entry.get("env", {}).items())
                       + f"-- {command}",
        "claude-desktop": _json({"mcpServers": {SERVER_NAME: entry}}),
        "vscode": _json({"servers": {SERVER_NAME: {"type": "stdio", **entry}}}),
        "codex": _codex(entry),
        "cursor": _json({"mcpServers": {SERVER_NAME: entry}}),
    }


# --- Claude Desktop ----------------------------------------------------------------------------------

def claude_desktop_config_path() -> Path:
    """Где Claude Desktop хранит список MCP-серверов.

    Windows: версия из Microsoft Store (MSIX) держит данные в `%LOCALAPPDATA%\\Claude-Data\\claude_<id пакета>`
    (обычный `%APPDATA%\\Claude` внутри пакета перенаправлен и пуст), обычный установщик: `%APPDATA%\\Claude`.
    """
    if os.name == "nt":
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        store = sorted((local / "Claude-Data").glob("claude_*/claude_desktop_config.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        if store:
            return store[0]
        dirs = sorted(p for p in (local / "Claude-Data").glob("claude_*") if p.is_dir())
        if dirs:
            return dirs[0] / "claude_desktop_config.json"
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "Claude" / "claude_desktop_config.json"


def _load_config(path: Path) -> tuple[str | None, dict]:
    """Прочитать файл настроек. Нет файла: пустой словарь; битый JSON: ClientConfigError (не перезаписываем)."""
    if not path.is_file():
        return None, {}
    raw = path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError as e:
        raise ClientConfigError(
            f"{path}: файл настроек повреждён ({e}). MKGA его не перезаписывает: исправьте файл "
            "или удалите его и повторите") from e
    if not isinstance(data, dict):
        raise ClientConfigError(f"{path}: ожидается объект JSON с настройками Claude Desktop")
    servers = data.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise ClientConfigError(f"{path}: поле 'mcpServers' должно быть объектом")
    return raw, data


def install_claude_desktop(read_only: bool = False, store: Any = None,
                           dry_run: bool = False) -> Session:
    """Прописать MKGA в конфигурацию Claude Desktop, не трогая остальные серверы и ключи.

    Запись идёт через сессию отката (файл пользователя), поэтому её можно вернуть: `mkga undo <id>`.
    `dry_run=True` ничего не пишет: `session.changes` показывает, что было бы изменено.
    Возвращает сессию: `session.info.id`, `session.changes`.
    """
    path = claude_desktop_config_path()
    raw, data = _load_config(path)
    entry = client_entry(read_only)
    data.setdefault("mcpServers", {})[SERVER_NAME] = entry
    text = _json(data) + "\n"
    store = store if store is not None else BackupStore()
    with store.begin("mcp", "Подключить MKGA к Claude Desktop", dry_run=dry_run) as session:
        if raw != text:
            session.write_text(path, text)
    return session


# --- команда ----------------------------------------------------------------------------------------

def _install_command(read_only: bool, dry_run: bool) -> int:
    path = claude_desktop_config_path()
    print(f"Claude Desktop: {path}")
    try:
        session = install_claude_desktop(read_only=read_only, dry_run=dry_run)
    except (ClientConfigError, SafeIOError) as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    if not session.changes:
        print("Уже настроено: файл не изменён.")
        return 0
    verbs = {"create": "создать", "modify": "изменить", "delete": "удалить"}
    for change in session.changes:
        print(f"  {verbs.get(change.kind, change.kind)}: {change.path}")
    if dry_run:
        print("Предпросмотр: ничего не записано, повторите без --dry-run.")
    else:
        print(f"Сессия {session.info.id}. Откат: python -m mkga undo {session.info.id}")
    print(FINAL_NOTE)
    return 0


def run(args) -> int:
    read_only = bool(getattr(args, "read_only", False))
    install = bool(getattr(args, "install", False))
    client = getattr(args, "client", "all")
    if install and client != "claude-desktop":
        print("Ошибка: --install работает только вместе с --client claude-desktop", file=sys.stderr)
        return 1
    if install:
        return _install_command(read_only, bool(getattr(args, "dry_run", False)))
    names = list(CLIENTS[:-1]) if client == "all" else [client]
    texts = snippets(read_only)
    for name in names:
        heading = HEADINGS[name]
        if name == "claude-desktop":
            heading = f"{heading} {claude_desktop_config_path()}"
        print(heading)
        print(texts[name])
        print()
    cwd = server_cwd()
    if cwd:
        print(f"Запуск из исходников: пакет mkga берётся из {cwd} (переменная PYTHONPATH в настройке).")
    if read_only:
        print("Режим «только чтение»: инструменты с записью не показываются.")
    print(FINAL_NOTE)
    return 0


def register(subparsers) -> argparse.ArgumentParser:
    """Добавить команду `mcp-config` в argparse (вызывается из `mkga.__main__.build_parser`)."""
    parser = subparsers.add_parser(
        COMMAND, help="подключить ИИ-клиент (Claude Desktop/Code, VS Code, Codex, Cursor) к mcp-серверу MKGA")
    parser.add_argument("--client", choices=CLIENTS, default="all",
                        help="для какого клиента напечатать настройки (по умолчанию all)")
    parser.add_argument("--read-only", action="store_true",
                        help="добавить серверу --read-only: ИИ ничего не создаёт и не пишет")
    parser.add_argument("--install", action="store_true",
                        help="записать настройку в Claude Desktop (только с --client claude-desktop)")
    parser.add_argument("--dry-run", action="store_true",
                        help="с --install: показать, что изменится, ничего не записывая")
    parser.set_defaults(func=run)
    return parser
