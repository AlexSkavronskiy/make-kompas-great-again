"""Удаление MKGA с компьютера: сначала всё, что MKGA прописал в чужие программы, потом сама папка программы.

Что MKGA меняет вне своих папок (и что отсюда убирается):
  1. пункт в меню КОМПАС (`KOMPAS.kit.config`, `mkga/kompas_menu.py`): только при закрытом КОМПАС;
  2. записи MCP-сервера MKGA в настройках ИИ-клиентов (Claude Desktop, Claude Code, Codex, Antigravity,
     `mkga/mcp/client_install.py`): остальные настройки клиента не трогаются.
Обе правки идут через сессию отката (`safe_io`), как и при подключении.

Свои папки MKGA:
  - папка программы (с `MKGA.exe`), её нельзя удалить из самого `MKGA.exe`: хаб пишет маленький скрипт PowerShell и
    закрывается, скрипт ждёт выхода программ из этой папки (MCP-серверы останавливает сам) и отправляет папку В КОРЗИНУ;
  - данные пользователя по желанию: `%APPDATA%\\MKGA` (моды, настройки, свои детали) и `%LOCALAPPDATA%\\MKGA`
    (история отката, журналы, обновления), тоже в корзину; ключи ИИ и входы GitHub/GitLab из Диспетчера учётных данных
    Windows удаляются сразу (там корзины нет, поэтому только по явному выбору).
Детали и сборки КОМПАС пользователя не удаляются никогда.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import kompas_menu as km


class UninstallError(RuntimeError):
    """Удаление не начато (текст понятен пользователю)."""


@dataclass
class Plan:
    """Что найдено на компьютере (ничего не меняет)."""
    menu: dict[str, int] = field(default_factory=dict)          # версия КОМПАС -> пунктов MKGA
    clients: list[str] = field(default_factory=list)            # id ИИ-клиентов, где прописан MKGA
    client_titles: list[str] = field(default_factory=list)
    app_dir: Path | None = None                                 # папка программы (только собранная версия)
    data_dirs: list[Path] = field(default_factory=list)         # существующие папки данных

    @property
    def menu_items(self) -> int:
        return sum(self.menu.values())


def data_dirs() -> list[Path]:
    """Папки данных MKGA (существующие): `%APPDATA%\\MKGA` и `%LOCALAPPDATA%\\MKGA` (или `MKGA_HOME`)."""
    from .installer import default_mods_dir
    from .single_instance import app_data_dir
    found: list[Path] = []
    for d in (default_mods_dir().parent, app_data_dir()):
        if d.is_dir() and all(d.resolve() != f.resolve() for f in found):
            found.append(d)
    return found


def make_plan(appdata: str | Path | None = None) -> Plan:
    from .mcp import client_install as ci
    from .updater import app_dir
    plan = Plan(app_dir=app_dir(), data_dirs=data_dirs())
    try:
        plan.menu = {v: n for v, n in km.status(appdata=appdata).items() if n}
    except (km.MenuError, OSError):
        plan.menu = {}
    for item in ci.CLIENTS:
        st = ci.state(item.id)
        if st.connected:
            plan.clients.append(item.id)
            plan.client_titles.append(item.title)
    return plan


def describe(plan: Plan, *, with_data: bool) -> str:
    """Текст для окна подтверждения: что именно будет сделано."""
    lines = []
    if plan.menu_items:
        lines.append(f"• убрать MKGA из меню КОМПАС (пунктов: {plan.menu_items}); КОМПАС должен быть закрыт;")
    if plan.clients:
        lines.append("• отключить MKGA от ИИ-клиентов: " + ", ".join(plan.client_titles) + ";")
    if plan.app_dir is not None:
        lines.append(f"• после закрытия хаба отправить в корзину папку программы {plan.app_dir};")
    if with_data:
        for d in plan.data_dirs:
            lines.append(f"• отправить в корзину данные MKGA {d};")
        lines.append("• удалить ключи ИИ и входы GitHub/GitLab, сохранённые MKGA в Диспетчере учётных данных Windows;")
    lines.append("Ваши детали и сборки КОМПАС не удаляются.")
    return "\n".join(lines)


# --- 1. записи в чужих программах --------------------------------------------------------------------------
@dataclass
class Cleanup:
    done: list[str] = field(default_factory=list)              # что сделано (для журнала)
    errors: list[str] = field(default_factory=list)            # что не получилось

    @property
    def ok(self) -> bool:
        return not self.errors


def remove_integrations(*, store: Any = None, appdata: str | Path | None = None,
                        running: Callable[[], bool] | None = None,
                        clients: list[str] | None = None) -> Cleanup:
    """Убрать пункт MKGA из меню КОМПАС и MKGA из ИИ-клиентов. Каждая правка своей сессией отката."""
    from .core.safe_io import SafeIOError
    from .mcp import client_install as ci
    result = Cleanup()
    try:
        if any(km.status(appdata=appdata).values()):
            reports = km.apply([], appdata=appdata, store=store, running=running or km.is_kompas_running)
            removed = sum(r.before for r in reports if r.changed)
            result.done.append(f"Меню КОМПАС: убрано пунктов MKGA: {removed}")
    except (km.MenuError, SafeIOError, OSError) as e:
        result.errors.append(f"Меню КОМПАС не изменено: {e}")
    ids = clients if clients is not None else [c.id for c in ci.CLIENTS if ci.state(c.id).connected]
    for cid in ids:
        title = ci.client(cid).title
        try:
            ci.disconnect(cid, store=store)
            result.done.append(f"{title}: MKGA отключён")
        except Exception as e:  # noqa: BLE001  (ошибка одного клиента не мешает остальным)
            result.errors.append(f"{title}: не удалось отключить MKGA ({e})")
    return result


def remove_secrets() -> list[str]:
    """Удалить ключи ИИ (`MKGA/<провайдер>`) и входы GitHub/GitLab (`MKGA:vcs:...`) этого пользователя Windows."""
    done: list[str] = []
    try:
        from .ai import credentials as ai_keys
        from .ai.config import Config
        keys = ai_keys.default_store()
        for p in Config().load().providers:
            if keys.has(p.name) and keys.delete(p.name):
                done.append(f"ключ ИИ «{p.name}» удалён")
    except Exception as e:  # noqa: BLE001
        done.append(f"ключи ИИ: не удалось удалить ({type(e).__name__}: {e})")
    try:
        from .vcs import credentials as vcs_keys
        store = vcs_keys.default_store()
        for acc in store.accounts():
            if store.delete(acc.host, acc.login):
                done.append(f"вход {acc.host} ({acc.login}) удалён")
    except Exception as e:  # noqa: BLE001
        done.append(f"входы GitHub/GitLab: не удалось удалить ({type(e).__name__}: {e})")
    return done


# --- 2. папка программы и данные (после выхода) ---------------------------------------------------------------
REMOVE_SCRIPT = r"""# Удаление MKGA (пишется хабом, см. mkga/uninstall.py): папки уходят в корзину после закрытия программ MKGA.
param([string]$AppDir, [string]$Folders = '', [string]$Log, [int]$WaitSeconds = 120)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $env:TEMP
function Log([string]$m) { Add-Content -LiteralPath $Log -Value ("{0} {1}" -f (Get-Date -Format s), $m) -Encoding UTF8 }
Add-Type -AssemblyName Microsoft.VisualBasic
$code = 0
try {
    if ($AppDir) {
        $prefix = $AppDir.TrimEnd('\') + '\'
        $deadline = (Get-Date).AddSeconds($WaitSeconds)
        do {
            $busy = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
                $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) })
            # MCP-серверы MKGA держит ИИ-клиент: после отключения он их больше не запустит.
            foreach ($p in @($busy | Where-Object { $_.Name -ieq 'mkga-cli.exe' -and $_.CommandLine -match '(?i)\s"?mcp"?(\s|$)' })) {
                Log "останавливаю MCP-сервер MKGA (процесс $($p.ProcessId))"
                Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
            }
            $busy = @($busy | Where-Object { -not ($_.Name -ieq 'mkga-cli.exe' -and $_.CommandLine -match '(?i)\s"?mcp"?(\s|$)') })
            if ($busy.Count -eq 0) { break }
            Start-Sleep -Milliseconds 300
        } while ((Get-Date) -lt $deadline)
        if ($busy.Count -gt 0) { throw "программы MKGA ещё запущены ($($busy[0].Name)): закройте их и удалите папку $AppDir вручную" }
    }
    foreach ($f in @($AppDir) + @($Folders -split '\|')) {
        if (-not $f -or -not (Test-Path -LiteralPath $f)) { continue }
        for ($i = 1; $i -le 20; $i++) {
            try {
                [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($f, 'OnlyErrorDialogs', 'SendToRecycleBin')
                Log "в корзине: $f"; break
            } catch { if ($i -eq 20) { Log ("ОШИБКА: " + $f + ": " + $_); $code = 1 }; Start-Sleep -Milliseconds 500 }
        }
    }
} catch { Log ("ОШИБКА: " + $_); $code = 1 }
exit $code
"""


def script_arguments(app_dir: Path | None, folders: list[Path], log: Path, wait_seconds: int = 120) -> list[str]:
    args = ["-AppDir", str(app_dir) if app_dir else "", "-Log", str(log), "-WaitSeconds", str(wait_seconds)]
    if folders:
        # -File не разбирает массивы: одна строка, папки через «|» (в путях Windows этого знака не бывает)
        args += ["-Folders", "|".join(str(f) for f in folders)]
    return args


def schedule_removal(app_dir: Path | None, folders: list[Path], *,
                     launcher: Callable[..., object] = subprocess.Popen) -> Path:
    """Запустить скрипт удаления и вернуть путь к его журналу (в %TEMP%: папки MKGA сами уйдут в корзину).

    После вызова хаб должен ЗАКРЫТЬСЯ: скрипт ждёт выхода всех программ из папки программы.
    """
    if app_dir is None and not folders:
        raise UninstallError("удалять нечего: программа запущена из исходников, данные не выбраны")
    work = Path(tempfile.mkdtemp(prefix="mkga-uninstall-"))
    script = work / "uninstall-mkga.ps1"
    script.write_text(REMOVE_SCRIPT, encoding="utf-8-sig")     # UTF-8 с BOM: PowerShell 5 читает кириллицу в путях
    log = work / "uninstall-mkga.log"
    cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script),
           *script_arguments(app_dir, folders, log)]
    flags = 0x08000000 | 0x00000200 if os.name == "nt" else 0  # как у обновления: без окна, своя группа процессов
    try:
        launcher(cmd, cwd=tempfile.gettempdir(), close_fds=True, creationflags=flags)
    except OSError as e:
        raise UninstallError(f"не удалось запустить удаление: {e}") from e
    return log


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))
