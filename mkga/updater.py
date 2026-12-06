"""Обновление хаба с GitHub: проверка новой версии, скачивание, проверка контрольной суммы, замена программы.

Как это работает (так же устроены большинство портативных программ без установщика):
  1. Раз в сутки (и по кнопке) хаб спрашивает у GitHub список релизов проекта (без входа, без токена, свои данные не
     отправляются) и сравнивает версию с текущей. Если есть новее, показывает сообщение. Отключается настройкой `auto_update_check`.
  2. После согласия пользователя скачивается `MKGA-<версия>-windows.zip` и `SHA256SUMS.txt` из релиза, сумма сверяется,
     архив распаковывается в соседнюю папку `MKGA.new` (с защитой от zip-slip и zip-бомб). До этого момента с установленной
     версией ничего не происходит.
  3. Запущенный `MKGA.exe` не может заменить сам себя, поэтому хаб пишет маленький скрипт PowerShell и закрывается. Скрипт ждёт,
     пока закроются все программы из папки MKGA (хаб и окна модов; MCP-серверы ИИ-клиентов останавливает сам, их держит
     клиент сколько угодно долго), переименовывает `MKGA` в `MKGA.old`, а `MKGA.new` в `MKGA`
     и запускает хаб заново. При любой ошибке прежняя папка возвращается на место.
  4. Данные пользователя (моды, настройки, свои детали, история отката) лежат в `%APPDATA%\\MKGA` и `%LOCALAPPDATA%\\MKGA` и
     обновлением не затрагиваются. Предыдущая версия остаётся в `MKGA.old` (один шаг отката руками, при следующем обновлении
     заменяется).

Обновление самой программы возможно только у собранной версии (`MKGA.exe`). Из исходников хаб только сообщает о новой версии.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import __version__
from .installer import _safe_extract, sha256_file

GITHUB_REPO = "Plovvv/make-kompas-great-again"
RELEASES_URL = "https://api.github.com/repos/{repo}/releases?per_page=15"
USER_AGENT = "MKGA-updater"                 # общее имя программы: ни имени пользователя, ни пути, ни версии КОМПАС
CHECK_EVERY_SECONDS = 24 * 3600             # автопроверка не чаще раза в сутки
SUMS_NAME = "SHA256SUMS.txt"
MAX_DOWNLOAD_BYTES = 300 * 1024 * 1024      # предел размера архива (защита от подмены на огромный файл)


class UpdateError(RuntimeError):
    """Обновление не удалось (текст понятен пользователю). Установленная версия при этом не меняется."""


@dataclass(frozen=True)
class Release:
    tag: str
    version: str
    notes: str
    zip_name: str
    zip_url: str
    zip_size: int
    sums_url: str
    page_url: str
    prerelease: bool = False


@dataclass(frozen=True)
class Prepared:
    release: Release
    zip_path: Path
    staged: Path                    # распакованная новая папка MKGA (рядом с установленной)


# --- версии ---------------------------------------------------------------------------------------------------------
def parse_version(text: str) -> tuple[int, ...]:
    """«v0.2.1» -> (0, 2, 1). Всё, что не цифры и точки в начале (суффиксы вроде -beta), игнорируется."""
    m = re.match(r"\s*[vV]?(\d+(?:\.\d+)*)", str(text))
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    if not a:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


# --- проверка новой версии ---------------------------------------------------------------------------------------
def _http_json(url: str, timeout: float = 15.0):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (адрес задан в коде, https)
        return json.loads(resp.read().decode("utf-8"))


def releases_from_json(data) -> list[Release]:
    """Релизы GitHub, у которых есть и архив для Windows, и файл контрольных сумм. Черновики пропускаются."""
    found: list[Release] = []
    if not isinstance(data, list):
        return found
    for item in data:
        if not isinstance(item, dict) or item.get("draft"):
            continue
        tag = str(item.get("tag_name") or "")
        version = ".".join(str(x) for x in parse_version(tag))
        if not version:
            continue
        assets = {str(a.get("name")): a for a in item.get("assets") or [] if isinstance(a, dict)}
        zip_name = f"MKGA-{version}-windows.zip"
        zip_asset, sums_asset = assets.get(zip_name), assets.get(SUMS_NAME)
        if not zip_asset or not sums_asset:
            continue
        zip_url, sums_url = str(zip_asset.get("browser_download_url") or ""), str(sums_asset.get("browser_download_url") or "")
        if not zip_url.startswith("https://") or not sums_url.startswith("https://"):
            continue
        found.append(Release(tag, version, str(item.get("body") or ""), zip_name, zip_url,
                             int(zip_asset.get("size") or 0), sums_url, str(item.get("html_url") or ""),
                             bool(item.get("prerelease"))))
    return found


def check(current: str = __version__, repo: str = GITHUB_REPO,
          fetch: Callable[[str], object] = _http_json) -> Release | None:
    """Самый новый релиз, если он новее `current`; иначе None. Сетевые ошибки поднимаются как UpdateError."""
    try:
        data = fetch(RELEASES_URL.format(repo=repo))
    except Exception as e:  # noqa: BLE001  сеть, JSON, таймаут: для пользователя это одно «не удалось проверить»
        raise UpdateError(f"Не удалось проверить обновления: {type(e).__name__}: {e}") from e
    releases = releases_from_json(data)
    if not releases:
        return None
    best = max(releases, key=lambda r: parse_version(r.version))
    return best if is_newer(best.version, current) else None


def release_to_dict(release: Release) -> dict:
    return {"tag": release.tag, "version": release.version, "notes": release.notes, "zip_name": release.zip_name,
            "zip_url": release.zip_url, "zip_size": release.zip_size, "sums_url": release.sums_url,
            "page_url": release.page_url, "prerelease": release.prerelease}


def release_from_dict(data) -> Release | None:
    """Release из сохранённого словаря (кэш настроек); повреждённое значение даёт None."""
    try:
        rel = Release(str(data["tag"]), str(data["version"]), str(data.get("notes", "")), str(data["zip_name"]),
                      str(data["zip_url"]), int(data.get("zip_size", 0)), str(data["sums_url"]),
                      str(data.get("page_url", "")), bool(data.get("prerelease", False)))
    except (KeyError, TypeError, ValueError):
        return None
    return rel if rel.zip_url.startswith("https://") and rel.sums_url.startswith("https://") else None


@dataclass
class UpdateOps:
    """Что хаб вызывает для обновления (в тестах подменяется): проверка, подготовка, замена, где лежит программа."""
    check: Callable[[], Release | None] = lambda: check()
    prepare: Callable[..., Prepared] = lambda release, target, progress=None: prepare(release, target, progress=progress)
    apply: Callable[[Prepared], Path] = lambda prepared: apply(prepared)
    app_dir: Callable[[], Path | None] = lambda: app_dir()
    can_replace: Callable[[Path], str] = lambda folder: can_replace(folder)
    blocking: Callable[[Path], list] = lambda folder: blocking_programs(folder, os.getpid())


def due(last_check: float | None, now: float | None = None, every: float = CHECK_EVERY_SECONDS) -> bool:
    """Пора ли делать автоматическую проверку (раз в сутки)."""
    now = time.time() if now is None else now
    return not last_check or now - float(last_check) >= every or float(last_check) > now


# --- скачивание и проверка --------------------------------------------------------------------------------------
def expected_hash(sums_text: str, file_name: str) -> str:
    """Сумма файла из `SHA256SUMS.txt` (формат `sha256sum`: «хеш  имя» или «хеш *имя»)."""
    for line in sums_text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[1].lstrip("*").strip() == file_name and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    raise UpdateError(f"В {SUMS_NAME} нет контрольной суммы для {file_name}: обновление остановлено")


def _download(url: str, dest: Path, progress: Callable[[int, int], None] | None = None,
              opener: Callable = urllib.request.urlopen) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with opener(req, timeout=30) as resp, open(part, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            if total > MAX_DOWNLOAD_BYTES:
                raise UpdateError("Архив слишком большой: обновление остановлено")
            done = 0
            while True:
                chunk = resp.read(1 << 18)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_DOWNLOAD_BYTES:
                    raise UpdateError("Архив слишком большой: обновление остановлено")
                out.write(chunk)
                if progress:
                    progress(done, total)
        os.replace(part, dest)
    except UpdateError:
        raise
    except Exception as e:  # noqa: BLE001
        raise UpdateError(f"Не удалось скачать обновление: {type(e).__name__}: {e}") from e
    finally:
        part.unlink(missing_ok=True)


def updates_dir() -> Path:
    """Папка для скачанных обновлений и скрипта замены: %LOCALAPPDATA%\\MKGA\\updates (MKGA_HOME\\updates)."""
    override = os.environ.get("MKGA_HOME")
    if override:
        return Path(override) / "updates"
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "MKGA" / "updates"


def app_dir() -> Path | None:
    """Папка собранной программы (с MKGA.exe) или None, если запущено из исходников."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent


def can_replace(folder: Path) -> str:
    """Пустая строка, если папку можно заменить, иначе понятная причина (нет прав на запись рядом с папкой и т.п.)."""
    parent = folder.parent
    try:
        probe = Path(tempfile.mkdtemp(prefix=".mkga-probe-", dir=parent))
        probe.rmdir()
    except OSError:
        return (f"Нет прав на запись в папку {parent}: программа не может обновиться сама. Распакуйте MKGA в папку "
                f"пользователя (например, Документы или Рабочий стол) или скачайте новую версию вручную.")
    return ""


def prepare(release: Release, target: Path, *, progress: Callable[[int, int], None] | None = None,
            opener: Callable = urllib.request.urlopen, work_dir: Path | None = None) -> Prepared:
    """Скачать архив релиза, сверить сумму и распаковать в `<target>.new` рядом с установленной папкой.

    Установленная папка не меняется. При любой ошибке временные файлы убираются.
    """
    work = Path(work_dir) if work_dir else updates_dir()
    zip_path, sums_path = work / release.zip_name, work / SUMS_NAME
    staged = target.with_name(target.name + ".new")
    try:
        _download(release.sums_url, sums_path, None, opener)
        want = expected_hash(sums_path.read_text(encoding="utf-8", errors="replace"), release.zip_name)
        _download(release.zip_url, zip_path, progress, opener)
        got = sha256_file(zip_path)
        if got != want:
            raise UpdateError("Контрольная сумма архива не совпала: файл повреждён или подменён, обновление остановлено")
        if staged.exists():
            shutil.rmtree(staged)
        with tempfile.TemporaryDirectory(prefix=".mkga-extract-", dir=target.parent) as tmp:
            try:
                with zipfile.ZipFile(zip_path) as zf:
                    _safe_extract(zf, Path(tmp))
            except (zipfile.BadZipFile, OSError) as e:
                raise UpdateError(f"Архив не открылся: {e}") from e
            roots = [p for p in Path(tmp).iterdir() if p.is_dir()]
            root = roots[0] if len(roots) == 1 and (roots[0] / "MKGA.exe").is_file() else None
            if root is None:
                raise UpdateError("В архиве нет папки MKGA с MKGA.exe: обновление остановлено")
            shutil.move(str(root), str(staged))
        return Prepared(release, zip_path, staged)
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        zip_path.unlink(missing_ok=True)
        raise


# --- кто ещё запущен из папки программы -------------------------------------------------------------------------
def running_programs(folder: Path, exclude_pid: int | None = None) -> list[tuple[int, str]]:
    """Процессы, запущенные из папки `folder` (pid, имя exe), кроме `exclude_pid`. Не Windows: пустой список.

    Нужно хабу до закрытия: окна модов (`MKGA.exe`) держат папку, и замена ждала бы их, пока хаб уже закрыт и человек не
    видит, почему программа не открывается. MCP-серверы (`mkga-cli.exe mcp`) скрипт замены останавливает сам.
    """
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes
    psapi, kernel32 = ctypes.WinDLL("psapi"), ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    pids = (wintypes.DWORD * 4096)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcesses(ctypes.byref(pids), ctypes.sizeof(pids), ctypes.byref(needed)):
        return []
    kernel32.GetLongPathNameW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)

    def long_form(path: str) -> str:
        # Путь exe процесса бывает в короткой форме 8.3 (TEMP на раннере GitHub: RUNNER~1), а resolve() даёт длинную:
        # без приведения процессы из папки не находились (CI 06.12.2026).
        out = ctypes.create_unicode_buffer(32768)
        n = kernel32.GetLongPathNameW(path, out, len(out))
        return out.value if 0 < n < len(out) else path

    prefix = os.path.normcase(long_form(str(Path(folder).resolve()))).rstrip("\\") + "\\"
    found = []
    for pid in pids[: needed.value // ctypes.sizeof(wintypes.DWORD)]:
        if not pid or pid == exclude_pid:
            continue
        handle = kernel32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                path = long_form(buf.value)
                if os.path.normcase(path).startswith(prefix):
                    found.append((int(pid), os.path.basename(path)))
        finally:
            kernel32.CloseHandle(handle)
    return found


def blocking_programs(folder: Path, exclude_pid: int | None = None) -> list[tuple[int, str]]:
    """То, что помешает замене и что закрыть может только человек: всё, кроме `mkga-cli.exe` (MCP-серверы и короткие
    команды; серверы скрипт останавливает сам)."""
    return [(pid, name) for pid, name in running_programs(folder, exclude_pid) if name.lower() != "mkga-cli.exe"]


# --- замена программы ---------------------------------------------------------------------------------------------
APPLY_SCRIPT = r"""# Замена папки MKGA на новую версию (пишется хабом при обновлении, см. mkga/updater.py)
param(
    [string]$AppDir, [string]$Staged, [string]$Old, [string]$Exe, [string]$Log,
    [int]$WaitSeconds = 180, [switch]$NoRestart
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $env:TEMP
function Log([string]$m) { Add-Content -LiteralPath $Log -Value ("{0} {1}" -f (Get-Date -Format s), $m) -Encoding UTF8 }
$ok = $false
# Второй запуск замены (повторное нажатие «Обновить») не должен драться с первым за папки.
$mutex = New-Object System.Threading.Mutex($false, 'Local\MKGA-apply-update')
if (-not $mutex.WaitOne(0)) { Log "замена уже идёт в другом процессе: этот запуск ничего не делает"; exit 1 }
try {
    Log "обновление: ждём закрытия программ из $AppDir"
    $prefix = $AppDir.TrimEnd('\') + '\'
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    $busy = @()
    do {
        $busy = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) })
        # MCP-серверы (mkga-cli.exe mcp) держит открытыми ИИ-клиент (Claude, Codex, VS Code) сколько угодно долго: без
        # этого замена ждала до конца срока и сдавалась (06.12.2026). Сервер ничего не хранит, клиент запустит его снова.
        $mcp = @($busy | Where-Object { $_.Name -ieq 'mkga-cli.exe' -and $_.CommandLine -match '(?i)\s"?mcp"?(\s|$)' })
        foreach ($p in $mcp) {
            Log "останавливаю MCP-сервер MKGA (процесс $($p.ProcessId)): ИИ-клиент подключится к новой версии заново"
            Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        }
        $busy = @($busy | Where-Object { $mcp -notcontains $_ })
        if ($busy.Count -eq 0 -and $mcp.Count -eq 0) { break }
        Start-Sleep -Milliseconds 300
    } while ((Get-Date) -lt $deadline)
    if ($busy.Count -gt 0) { throw "программы MKGA ещё запущены ($($busy[0].Name)): закройте их и повторите обновление" }
    if (Test-Path -LiteralPath $Old) { Remove-Item -LiteralPath $Old -Recurse -Force }
    for ($i = 1; $i -le 20; $i++) {
        try { Move-Item -LiteralPath $AppDir -Destination $Old -ErrorAction Stop; break }
        catch { if ($i -eq 20) { throw }; Start-Sleep -Milliseconds 500 }
    }
    try { Move-Item -LiteralPath $Staged -Destination $AppDir -ErrorAction Stop }
    catch {
        Move-Item -LiteralPath $Old -Destination $AppDir -ErrorAction SilentlyContinue
        throw
    }
    $ok = $true
    Log "готово: новая версия на месте, прежняя в $Old"
} catch {
    Log ("ОШИБКА: " + $_)
    if (-not (Test-Path -LiteralPath $AppDir) -and (Test-Path -LiteralPath $Old)) {
        Move-Item -LiteralPath $Old -Destination $AppDir -ErrorAction SilentlyContinue
    }
}
if (-not $NoRestart) {
    $exePath = Join-Path $AppDir $Exe
    # Хаб после обновления открывается обычным окном и поверх остальных (в 1 из 4 живых проб 06.12.2026 он запускался
    # свёрнутым): -WindowStyle Normal и метка MKGA_AFTER_UPDATE, по ней хаб сам выводит окно вперёд.
    $env:MKGA_AFTER_UPDATE = '1'
    if (Test-Path -LiteralPath $exePath) { Start-Process -FilePath $exePath -WorkingDirectory $AppDir -WindowStyle Normal }
}
if ($ok) { exit 0 } else { exit 1 }
"""


def script_arguments(target: Path, staged: Path, log: Path, exe: str = "MKGA.exe", *, wait_seconds: int = 180,
                     no_restart: bool = False) -> list[str]:
    old = target.with_name(target.name + ".old")
    args = ["-AppDir", str(target), "-Staged", str(staged), "-Old", str(old), "-Exe", exe, "-Log", str(log),
            "-WaitSeconds", str(wait_seconds)]
    return args + (["-NoRestart"] if no_restart else [])


def write_script(directory: Path | None = None) -> Path:
    """Записать скрипт замены (UTF-8 с BOM: PowerShell 5 так читает кириллицу в путях)."""
    folder = Path(directory) if directory else updates_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "apply-update.ps1"
    path.write_text(APPLY_SCRIPT, encoding="utf-8-sig")
    return path


def powershell_command(script: Path, args: list[str]) -> list[str]:
    return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script), *args]


def apply(prepared: Prepared, target: Path | None = None, *, launcher: Callable[..., object] = subprocess.Popen,
          restart: bool = True) -> Path:
    """Запустить замену и вернуть путь к журналу. После вызова хаб должен ЗАКРЫТЬСЯ: скрипт ждёт его выхода.

    restart=False: после замены программу не запускать (для проверок).
    """
    target = target or app_dir()
    if target is None:
        raise UpdateError("Обновление на месте работает только у собранной версии (MKGA.exe)")
    work = updates_dir()
    log = work / "apply-update.log"
    script = write_script(work)
    args = script_arguments(target, prepared.staged, log, no_restart=not restart)
    # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP. DETACHED_PROCESS нельзя: с ним PowerShell молча ничего не выполняет
    # (проверено 30.11.2026), а скрипт переживает закрытие хаба и без него.
    flags = 0x08000000 | 0x00000200 if os.name == "nt" else 0
    try:
        launcher(powershell_command(script, args), cwd=tempfile.gettempdir(), close_fds=True, creationflags=flags)
    except OSError as e:
        raise UpdateError(f"Не удалось запустить замену программы: {e}") from e
    return log


def short_notes(notes: str, limit: int = 1200) -> str:
    """Описание релиза для диалога: без разметки ссылок и не длиннее `limit` символов."""
    text = re.sub(r"\r\n?", "\n", notes or "").strip()
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return text if len(text) <= limit else text[:limit].rstrip() + "…"
