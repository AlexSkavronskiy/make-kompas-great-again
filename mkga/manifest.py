"""Манифест мода (файл mkga-mod.json в корне мода) и его проверка."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

MANIFEST_NAME = "mkga-mod.json"

ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,38}[a-z0-9]$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
KINDS = ("app", "macro", "library")
PROCESSES = ("tab", "separate")
MIN_KOMPAS_VERSION = 17  # с v17 (в т.ч. Home) доступны API и SDK

# Значок мода (поле `icon`, T09): квадратный PNG внутри папки мода.
ICON_MIN_SIDE = 16
ICON_MAX_SIDE = 256
ICON_MAX_BYTES = 512 * 1024

REQUIRED_KEYS = (
    "id", "name", "version", "description", "author", "license", "kind", "entry",
)


class ManifestError(ValueError):
    """Манифест некорректен."""


@dataclass(frozen=True)
class Manifest:
    id: str
    name: str
    version: str
    description: str
    author: str
    license: str
    kind: str
    entry: str
    kompas_versions: tuple[int, ...] = ()
    homepage: str = ""
    tags: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()  # pip-пакеты, например "pywin32"
    icon: str = ""                  # значок: относительный путь к PNG в папке мода ("" — значок по умолчанию)
    process: str = "tab"            # "tab": вкладка хаба; "separate": отдельный процесс (запасной путь)


def _check_entry(entry: str) -> None:
    if not entry or not isinstance(entry, str):
        raise ManifestError("entry: должен быть непустой строкой")
    p = PurePosixPath(entry.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts or re.match(r"^[A-Za-z]:", entry):
        raise ManifestError(f"entry: недопустимый путь {entry!r}")
    if p.suffix != ".py":
        raise ManifestError("entry: ожидается .py-файл")


def _check_relative(field: str, value: str) -> PurePosixPath:
    p = PurePosixPath(value.replace("\\", "/"))
    if (p.is_absolute() or ".." in p.parts or re.match(r"^[A-Za-z]:", value) or value.startswith(("/", "\\"))
            or not p.parts or p.name in ("", ".")):
        raise ManifestError(f"{field}: недопустимый путь {value!r}")
    return p


def _check_icon_field(icon: Any) -> str:
    if not isinstance(icon, str) or not icon.strip():
        raise ManifestError("icon: ожидается непустая строка, путь к PNG внутри папки мода, например \"icon.png\"")
    if len(icon) > 200:
        raise ManifestError("icon: слишком длинный путь")
    p = _check_relative("icon", icon)
    if p.suffix.lower() != ".png":
        raise ManifestError("icon: ожидается .png-файл")
    return p.as_posix()


def check_icon_file(mod_dir: str | Path, manifest: Manifest) -> Path | None:
    """Проверить файл значка мода: внутри папки мода (и после разрешения ссылок), PNG, квадрат 16..256 пикселей,
    8 бит на канал без чересстрочности, не больше ICON_MAX_BYTES. Без поля `icon` вернёт None.

    Вызывается при `mkga validate`, `mkga pack` и установке; окно мода при плохом значке берёт значок по умолчанию.
    """
    if not manifest.icon:
        return None
    from .png import PngError, check_supported, read_header

    root = Path(mod_dir).resolve()
    path = (root / manifest.icon).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        raise ManifestError(f"icon: файл {manifest.icon!r} вне папки мода") from None
    if not path.is_file():
        raise ManifestError(f"icon: нет файла {manifest.icon!r} в папке мода")
    size = path.stat().st_size
    if size > ICON_MAX_BYTES:
        raise ManifestError(f"icon: файл {size // 1024} КБ, больше предела {ICON_MAX_BYTES // 1024} КБ")
    with path.open("rb") as f:
        head = f.read(64)
    try:
        header = read_header(head)
        check_supported(header)
    except PngError as e:
        raise ManifestError(f"icon: {e}") from None
    w, h = header.width, header.height
    if w != h or not ICON_MIN_SIDE <= w <= ICON_MAX_SIDE:
        raise ManifestError(f"icon: нужен квадрат от {ICON_MIN_SIDE}x{ICON_MIN_SIDE} до {ICON_MAX_SIDE}x{ICON_MAX_SIDE} "
                            f"пикселей (рекомендуется 256x256), а в файле {w}x{h}")
    return path


def parse_manifest(data: Any) -> Manifest:
    if not isinstance(data, dict):
        raise ManifestError("манифест должен быть JSON-объектом")
    for key in REQUIRED_KEYS:
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ManifestError(f"поле {key!r} обязательно и должно быть непустой строкой")
    if not ID_RE.match(data["id"]):
        raise ManifestError(
            "id: латиница в нижнем регистре, цифры и дефис, 2–40 символов, "
            "начинается с буквы, не заканчивается дефисом"
        )
    if not SEMVER_RE.match(data["version"]):
        raise ManifestError("version: ожидается формат MAJOR.MINOR.PATCH")
    if data["kind"] not in KINDS:
        raise ManifestError(f"kind: одно из {', '.join(KINDS)}")
    _check_entry(data["entry"])

    versions = data.get("kompas_versions", [])
    if not isinstance(versions, list) or not all(
        isinstance(v, int) and not isinstance(v, bool) and v >= MIN_KOMPAS_VERSION
        for v in versions
    ):
        raise ManifestError(
            f"kompas_versions: список целых чисел не меньше {MIN_KOMPAS_VERSION}, например [22, 23, 24]"
        )
    for key in ("tags", "requires"):
        v = data.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            raise ManifestError(f"{key}: ожидается список строк")
    icon = _check_icon_field(data["icon"]) if "icon" in data else ""
    process = data.get("process", "tab")
    if not isinstance(process, str) or process not in PROCESSES:
        raise ManifestError(f"process: одно из {', '.join(PROCESSES)} (по умолчанию \"tab\")")

    return Manifest(
        id=data["id"],
        name=data["name"].strip(),
        version=data["version"],
        description=data["description"].strip(),
        author=data["author"].strip(),
        license=data["license"].strip(),
        kind=data["kind"],
        entry=data["entry"].replace("\\", "/"),
        kompas_versions=tuple(versions),
        homepage=str(data.get("homepage", "")),
        tags=tuple(data.get("tags", [])),
        requires=tuple(data.get("requires", [])),
        icon=icon,
        process=process,
    )


def load_manifest(path: str | Path, *, check_files: bool = False) -> Manifest:
    """Читает манифест из файла или из папки мода.

    check_files=True дополнительно проверяет файлы, на которые ссылается манифест (сейчас значок `icon`):
    так делают `mkga validate`, `mkga pack` и установка. Список установленных модов файлы не проверяет, чтобы
    мод с испорченным значком не пропадал из хаба (окно возьмёт значок по умолчанию).
    """
    p = Path(path)
    if p.is_dir():
        p = p / MANIFEST_NAME
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ManifestError(f"не найден {p}") from e
    except json.JSONDecodeError as e:
        raise ManifestError(f"{p}: некорректный JSON: {e}") from e
    manifest = parse_manifest(data)
    if check_files:
        check_icon_file(p.parent, manifest)
    return manifest
