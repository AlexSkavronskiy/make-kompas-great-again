"""Установка модов: проверка хеша, безопасная распаковка, список, удаление.

План до действия (PRINCIPLES, п. 1.4): `plan_install`, `plan_install_entry` и `plan_uninstall` ничего не меняют
на диске и возвращают список `PlannedChange`, который хаб показывает человеку перед установкой или удалением.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .manifest import MANIFEST_NAME, Manifest, ManifestError, load_manifest, parse_manifest
from .registry import RegistryEntry


class InstallError(RuntimeError):
    """Не удалось установить мод."""


def default_mods_dir() -> Path:
    """Папка установленных модов: %APPDATA%\\MKGA\\mods на Windows, ~/.local/share/mkga/mods иначе."""
    override = os.environ.get("MKGA_HOME")
    if override:
        return Path(override) / "mods"
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "MKGA" / "mods"


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: str | Path) -> None:
    if not url.startswith("https://"):
        raise InstallError("скачивание разрешено только по https")
    with urllib.request.urlopen(url, timeout=60) as resp, open(dest, "wb") as out:  # noqa: S310
        shutil.copyfileobj(resp, out)


MAX_UNCOMPRESSED = 200 * 1024 * 1024   # предел суммарного размера распакованных файлов (защита от zip-бомбы)
MAX_MEMBERS = 5000


def _check_members(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """Проверить состав архива без распаковки: число и размер файлов, пути (zip-slip), ссылки."""
    infos = zf.infolist()
    if len(infos) > MAX_MEMBERS:
        raise InstallError(f"в архиве слишком много файлов: {len(infos)}")
    if sum(i.file_size for i in infos) > MAX_UNCOMPRESSED:
        raise InstallError("архив слишком большой после распаковки")
    for info in infos:
        p = PurePosixPath(info.filename.replace("\\", "/"))
        if p.is_absolute() or ".." in p.parts or (p.parts and ":" in p.parts[0]):
            raise InstallError(f"небезопасный путь в архиве: {info.filename!r}")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise InstallError(f"символьные ссылки в архиве запрещены: {info.filename!r}")
    return infos


def _safe_extract(zf: zipfile.ZipFile, target: Path) -> None:
    """Распаковка с защитой от выхода за пределы папки (zip-slip), ссылок и zip-бомб."""
    infos = _check_members(zf)
    root = target.resolve()
    for info in infos:
        name = info.filename.replace("\\", "/")
        dest = (root / name).resolve()
        if root != dest and root not in dest.parents:
            raise InstallError(f"небезопасный путь в архиве: {info.filename!r}")
    zf.extractall(root)


def _find_mod_root(folder: Path) -> Path:
    if (folder / MANIFEST_NAME).is_file():
        return folder
    subdirs = [d for d in folder.iterdir() if d.is_dir()]
    if len(subdirs) == 1 and (subdirs[0] / MANIFEST_NAME).is_file():
        return subdirs[0]
    raise InstallError(f"в архиве нет {MANIFEST_NAME} (ни в корне, ни в единственной папке)")


def install_zip(
    zip_path: str | Path,
    mods_dir: str | Path,
    *,
    expected_id: str | None = None,
    expected_sha256: str | None = None,
) -> Manifest:
    """Ставит мод из zip в mods_dir/<id>. Старая версия заменяется целиком."""
    zip_path, mods_dir = Path(zip_path), Path(mods_dir)
    if expected_sha256 is not None and sha256_file(zip_path) != expected_sha256.lower():
        raise InstallError("хеш архива не совпал с реестром — установка отменена")
    mods_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=mods_dir, prefix=".tmp-") as tmp:
        tmp_path = Path(tmp)
        try:
            with zipfile.ZipFile(zip_path) as zf:
                _safe_extract(zf, tmp_path / "x")
        except zipfile.BadZipFile as e:
            raise InstallError("файл не является zip-архивом") from e
        mod_root = _find_mod_root(tmp_path / "x")
        try:
            manifest = load_manifest(mod_root, check_files=True)
        except ManifestError as e:
            raise InstallError(f"манифест: {e}") from e
        if expected_id is not None and manifest.id != expected_id:
            raise InstallError(f"id в манифесте ({manifest.id!r}) не совпал с ожидаемым ({expected_id!r})")
        if not (mod_root / manifest.entry).is_file():
            raise InstallError(f"entry {manifest.entry!r} отсутствует в архиве")
        final = mods_dir / manifest.id
        backup = None
        if final.exists():
            backup = tmp_path / "old"
            final.rename(backup)
        try:
            shutil.move(str(mod_root), str(final))
        except Exception:
            if backup is not None and not final.exists():
                backup.rename(final)
            raise
    return manifest


def install_from_registry(entry: RegistryEntry, mods_dir: str | Path) -> Manifest:
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / entry.asset_name
        download(entry.download_url, archive)
        return install_zip(archive, mods_dir, expected_id=entry.id, expected_sha256=entry.sha256)


# --- план до действия (ничего не меняет на диске) ------------------------------------------------

INSTALL, REPLACE, REMOVE, KEEP = "install", "replace", "remove", "keep"


@dataclass(frozen=True)
class PlannedChange:
    """Что БУДЕТ сделано при установке или удалении мода. На диске при составлении плана ничего не меняется."""
    kind: str                   # install (новая папка) | replace (старая версия заменяется) | remove | keep (не трогается)
    path: str                   # папка на диске
    mod_id: str
    name: str = ""
    version: str = ""           # ставится (install, replace) или удаляется (remove)
    old_version: str = ""       # заменяемая версия (replace); пусто, если её не удалось прочитать
    files: int | None = None    # число файлов; None: станет известно только после скачивания
    size: int | None = None     # байт (после распаковки)


def _zip_manifest(zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo]) -> tuple[Manifest, str]:
    """Манифест из архива без распаковки и префикс папки мода внутри архива (как `_find_mod_root`)."""
    names = {i.filename.replace("\\", "/") for i in infos}
    prefix = ""
    if MANIFEST_NAME not in names:
        dirs = {PurePosixPath(n).parts[0] for n in names if n.endswith("/") or len(PurePosixPath(n).parts) > 1}
        if len(dirs) != 1 or f"{next(iter(dirs))}/{MANIFEST_NAME}" not in names:
            raise InstallError(f"в архиве нет {MANIFEST_NAME} (ни в корне, ни в единственной папке)")
        prefix = f"{next(iter(dirs))}/"
    member = next(i for i in infos if i.filename.replace("\\", "/") == prefix + MANIFEST_NAME)
    try:
        manifest = parse_manifest(json.loads(zf.read(member).decode("utf-8")))
    except (ValueError, UnicodeDecodeError) as e:   # ManifestError и JSONDecodeError это ValueError
        raise InstallError(f"манифест: {e}") from e
    if prefix + manifest.entry not in names:
        raise InstallError(f"entry {manifest.entry!r} отсутствует в архиве")
    return manifest, prefix


def _installed_version(folder: Path) -> str:
    try:
        return load_manifest(folder).version
    except ManifestError:
        return ""


def _plan_target(mod_id: str, name: str, version: str, mods_dir: Path,
                 files: int | None = None, size: int | None = None) -> list[PlannedChange]:
    final = mods_dir / mod_id
    changes = [PlannedChange(REPLACE if final.exists() else INSTALL, str(final), mod_id, name, version,
                             old_version=_installed_version(final) if final.exists() else "", files=files, size=size)]
    data = mods_dir.parent / "data" / mod_id
    if data.exists():
        changes.append(PlannedChange(KEEP, str(data), mod_id, name))
    return changes


def plan_install(zip_path: str | Path, mods_dir: str | Path, *, expected_id: str | None = None) -> list[PlannedChange]:
    """План установки мода из zip БЕЗ побочных эффектов: архив только читается (не распаковывается), папки не создаются.

    Проверки те же, что у `install_zip` (пути, ссылки, размер, манифест, entry, id); хеш архива сверяет сама установка.
    Ошибка архива поднимается как `InstallError` уже здесь, до вопроса человеку.
    """
    zip_path, mods_dir = Path(zip_path), Path(mods_dir)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = _check_members(zf)
            manifest, prefix = _zip_manifest(zf, infos)
    except zipfile.BadZipFile as e:
        raise InstallError("файл не является zip-архивом") from e
    except OSError as e:
        raise InstallError(f"не удалось прочитать архив: {e}") from e
    if expected_id is not None and manifest.id != expected_id:
        raise InstallError(f"id в манифесте ({manifest.id!r}) не совпал с ожидаемым ({expected_id!r})")
    members = [i for i in infos if not i.is_dir() and i.filename.replace("\\", "/").startswith(prefix)]
    return _plan_target(manifest.id, manifest.name, manifest.version, mods_dir,
                        files=len(members), size=sum(i.file_size for i in members))


def plan_install_entry(entry: RegistryEntry, mods_dir: str | Path) -> list[PlannedChange]:
    """План установки мода из каталога ДО скачивания (без сети): состав архива станет известен после загрузки."""
    return _plan_target(entry.id, entry.name, entry.tag.lstrip("vV"), Path(mods_dir))


def plan_uninstall(mod_id: str, mods_dir: str | Path) -> list[PlannedChange]:
    """План удаления мода БЕЗ побочных эффектов: папка мода (число файлов, размер); данные мода не удаляются."""
    mods_dir = Path(mods_dir)
    target = mods_dir / mod_id
    if not target.is_dir():
        return []
    if target.resolve().parent != mods_dir.resolve():
        raise InstallError("недопустимый id")
    try:
        manifest: Manifest | None = load_manifest(target)
    except ManifestError:
        manifest = None
    files = size = 0
    for p in target.rglob("*"):
        try:
            if p.is_file():
                files += 1
                size += p.stat().st_size
        except OSError:
            continue
    changes = [PlannedChange(REMOVE, str(target), mod_id, manifest.name if manifest else mod_id,
                             manifest.version if manifest else "", files=files, size=size)]
    data = mods_dir.parent / "data" / mod_id
    if data.exists():
        changes.append(PlannedChange(KEEP, str(data), mod_id, changes[0].name))
    return changes


def list_installed(mods_dir: str | Path) -> list[Manifest]:
    mods_dir = Path(mods_dir)
    if not mods_dir.is_dir():
        return []
    result = []
    for d in sorted(mods_dir.iterdir()):
        if d.is_dir() and not d.name.startswith(".") and (d / MANIFEST_NAME).is_file():
            try:
                result.append(load_manifest(d))
            except ManifestError:
                continue
    return result


def uninstall(mod_id: str, mods_dir: str | Path) -> bool:
    target = Path(mods_dir) / mod_id
    if not target.is_dir():
        return False
    if target.resolve().parent != Path(mods_dir).resolve():
        raise InstallError("недопустимый id")
    shutil.rmtree(target)
    return True
