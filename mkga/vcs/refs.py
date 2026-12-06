"""Проверка ссылок сборок: детали вне проекта, вне версий и отсутствующие (задача A13).

Человек работает в папке проекта, а часть деталей сборки лежит в другой папке («Загрузки», другой диск, сеть). У него
всё открывается, но в git эти файлы не попадают, и у коллеги сборка молча теряет детали (проверено на живом КОМПАС
v25, `docs/GITCAD_AUDIT.md`: масса 139,3 → 125,7 г без явной ошибки). Модуль находит такие ссылки **без КОМПАСа**:

- `.a3d` на v25 это ZIP; в записи `Sources` лежит XML (UTF-16) с путями компонентов относительно сборки
  (`..\\вне\\Покупная.m3d`). Формат не документирован: из XML берутся все значения атрибутов и тексты, которые
  выглядят как путь к файлу КОМПАС (`.m3d`, `.a3d`). Если файл не ZIP, записи `Sources` нет, XML не читается или
  путей в нём нет, сборка попадает в отчёт как «не удалось проверить» (никаких догадок «всё в порядке»).
- Вложенные подсборки читаются так же (рекурсивно, с защитой от циклов).

Что находится (`Finding.kind`):

- `outside`: файл вне папки проекта (другая папка, другой диск, сетевой путь);
- `unversioned`: файл в папке проекта, но в версии не попадает (шаблоны `include`/`exclude` из `.mkga/config.json`,
  `.gitignore`, расширение заглавными буквами: шаблоны git различают регистр);
- `missing`: файла нет (переименован, перемещён, не получен с сервера);
- `unreadable`: сборку не удалось прочитать (формат не распознан): проверить её ссылки нельзя.

Разрешённые папки вне проекта (стандартные изделия, общие библиотеки команды) задаются в `.mkga/config.json`:

    {"schema": 1, "include": [...], "exclude": [...],
     "external_allowed": ["D:\\\\Библиотека КБ", "%PUBLIC%\\\\Documents\\\\ASCON", "../Общие детали"]}

Абсолютный путь, путь с переменными окружения или относительный (от папки проекта). Ссылки в такие папки не
показываются совсем (ни «вне проекта», ни «нет файла»).

Модуль ничего не пишет и не переносит: только читает сборки и спрашивает git (`ls-files`, только чтение).
Запасной путь через КОМПАС (`api5.files_in_use` по открытой сборке) не сделан: формат `.a3d` до v25, чертежи и
спецификации не проверяются (их формат ссылок не исследован).
"""

from __future__ import annotations

import json
import ntpath
import os
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from .git import VcsError, find_git, run_git
from .repo import CONFIG_PATH, DEFAULT_EXCLUDE, DEFAULT_INCLUDE, SERVICE_DIR

#: Расширения сборок (читаются рекурсивно) и компонентов, которые ищутся в `Sources`.
ASSEMBLY_SUFFIX = ".a3d"
COMPONENT_SUFFIXES = (".m3d", ".a3d")
#: Запись ZIP со списком компонентов (v25).
SOURCES_ENTRY = "Sources"
#: Ключ разрешённых внешних папок в `.mkga/config.json`.
ALLOWED_KEY = "external_allowed"
#: Защита от чужих файлов: запись `Sources` больше этого не читается целиком.
MAX_SOURCES_BYTES = 32 * 1024 * 1024

OUTSIDE, UNVERSIONED, MISSING, UNREADABLE = "outside", "unversioned", "missing", "unreadable"
KIND_TITLES = {
    OUTSIDE: "Вне папки проекта (в версии не попадут)",
    UNVERSIONED: "В папке проекта, но не в версиях",
    MISSING: "Файла нет",
    UNREADABLE: "Сборку не удалось проверить",
}
_ORDER = (MISSING, OUTSIDE, UNVERSIONED, UNREADABLE)
#: Папки, которые не обходятся при поиске сборок проекта.
_SKIP_DIRS = {".git", SERVICE_DIR}


class RefFormatError(Exception):
    """Формат сборки не распознан: ссылки прочитать нельзя (это не значит, что их нет)."""


@dataclass(frozen=True)
class Finding:
    """Одна находка: в сборке `assembly` ссылка `ref` (как записано в файле) указывает на `target`."""

    kind: str
    assembly: str              # путь сборки: POSIX внутри проекта или абсолютный, если сборка вне проекта
    ref: str                   # путь компонента, как он записан в сборке ("" для `unreadable`)
    target: str                # где файл на самом деле (абсолютный путь), "" если не вычислить
    reason: str                # почему это находка, по-русски
    via: tuple[str, ...] = ()  # цепочка сборок сверху вниз, если находка во вложенной подсборке

    def line(self) -> str:
        """Строка «сборка → файл → где лежит» для окна, CLI и MCP."""
        chain = " → ".join((*self.via, self.assembly))
        if self.kind == UNREADABLE:
            return f"{chain}: {self.reason}"
        shown = self.target or self.ref
        return f"{chain} → {self.ref} → {shown}: {self.reason}"

    def as_dict(self) -> dict:
        return {"kind": self.kind, "assembly": self.assembly, "ref": self.ref, "target": self.target,
                "reason": self.reason, "via": list(self.via)}


@dataclass
class RefReport:
    """Итог проверки проекта: какие сборки прочитаны и что найдено."""

    folder: Path
    assemblies: list[str] = field(default_factory=list)   # проверенные сборки проекта (верхний уровень)
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)        # ограничения проверки (например, git не найден)

    def __bool__(self) -> bool:
        return bool(self.findings)

    def of_kind(self, kind: str) -> list[Finding]:
        return [f for f in self.findings if f.kind == kind]

    def lines(self, limit: int | None = None) -> list[str]:
        """Текст отчёта по группам; `limit` ограничивает число строк находок (остальное «… и ещё N»)."""
        out: list[str] = []
        if not self.assemblies:
            out.append("Сборок (.a3d) в папке проекта нет: проверять нечего.")
        elif not self.findings:
            out.append(f"Проверено сборок: {len(self.assemblies)}. Все компоненты лежат в проекте и попадают "
                       "в версии (или в разрешённых папках).")
        else:
            out.append(f"Проверено сборок: {len(self.assemblies)}. Находок: {len(self.findings)}.")
        shown = 0
        hidden = 0
        for kind in _ORDER:
            items = self.of_kind(kind)
            if not items:
                continue
            out.append(f"{KIND_TITLES[kind]} ({len(items)}):")
            for item in items:
                if limit is not None and shown >= limit:
                    hidden += 1
                    continue
                out.append(f"  {item.line()}")
                shown += 1
        if hidden:
            out.append(f"  … и ещё {hidden} (полный список: «Проверить ссылки» или mkga vcs check)")
        out.extend(self.notes)
        return out

    def text(self, limit: int | None = None) -> str:
        return "\n".join(self.lines(limit))

    def warning(self, limit: int = 12) -> str:
        """Текст предупреждения перед «Зафиксировать» и «Отправить» (пусто, если находок нет)."""
        if not self.findings:
            return ""
        body = [line for line in self.lines(limit)[1:] if not line.startswith(("Проверено", "Сборок"))]
        return "\n".join([
            "Сборки ссылаются на файлы, которых не будет в версиях: у коллег такие детали пропадут из сборки "
            "без явной ошибки (масса молча меньше).", "", *body, "",
            "MKGA сам ничего не переносит. Скопируйте файлы в папку проекта и поправьте ссылку в КОМПАС, либо "
            f"добавьте общую папку в «{ALLOWED_KEY}» в {CONFIG_PATH}.",
        ])

    def as_dict(self) -> dict:
        return {"folder": str(self.folder), "assemblies": list(self.assemblies),
                "findings": [f.as_dict() for f in self.findings], "notes": list(self.notes)}


# --- чтение сборки -------------------------------------------------------------------------------------
def _decode(raw: bytes) -> str:
    """Текст `Sources`: UTF-16 с меткой (как на v25), UTF-16 без метки или UTF-8."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8")
    if len(raw) >= 2 and raw[1:2] == b"\x00" and raw[0:1] != b"\x00":
        return raw.decode("utf-16-le")
    if len(raw) >= 2 and raw[0:1] == b"\x00" and raw[1:2] != b"\x00":
        return raw.decode("utf-16-be")
    return raw.decode("utf-8")


_DECLARATION = re.compile(r"^\s*<\?xml[^>]*\?>", re.S)


def _looks_like_component(value: str) -> bool:
    text = value.strip().strip('"')
    if not text or len(text) > 1024 or "\n" in text or "\0" in text:
        return False
    return text.lower().endswith(COMPONENT_SUFFIXES)


# Настоящая запись `Sources` v25 (живая проверка 06.12.2026) не является правильным XML: несколько корневых
# `<source>` подряд, имена тегов с цифры (`<3d_geom>`). Путь компонента лежит в `<path>` относительно сборки,
# `<embPath>` пустой. Поэтому после строгого разбора есть терпимый: ищем значения атрибутов и тексты элементов
# лексически, без дерева. `embPath` (путь вложенной копии, смысл не проверен) не берём.
_SKIP_TAGS = {"embpath"}
_ELEMENT_TEXT = re.compile(r"<([^\s<>/!?]+)[^<>]*?(?<!/)>([^<>]*)</\1\s*>", re.S)
_ATTRIBUTE = re.compile(r"""[\s<][^\s=<>"'/]+\s*=\s*(?:"([^"<>]*)"|'([^'<>]*)')""")
_ENTITIES = {"&lt;": "<", "&gt;": ">", "&quot;": '"', "&apos;": "'", "&amp;": "&"}
_ENTITY = re.compile(r"&(?:lt|gt|quot|apos|amp|#\d+|#x[0-9a-fA-F]+);")


def _unescape(value: str) -> str:
    def one(m: re.Match) -> str:
        text = m.group(0)
        if text in _ENTITIES:
            return _ENTITIES[text]
        try:
            code = int(text[3:-1], 16) if text[2] in "xX" else int(text[2:-1])
            return chr(code)
        except (ValueError, OverflowError):
            return text
    return _ENTITY.sub(one, value)


def _tolerant_values(text: str) -> list[str]:
    """Значения атрибутов и тексты элементов в порядке файла, без построения дерева (XML может быть неправильным)."""
    found: list[tuple[int, str]] = []
    for m in _ELEMENT_TEXT.finditer(text):
        if m.group(1).lower() not in _SKIP_TAGS:
            found.append((m.start(2), _unescape(m.group(2))))
    for m in _ATTRIBUTE.finditer(text):
        value = m.group(1) if m.group(1) is not None else m.group(2)
        found.append((m.start(), _unescape(value)))
    return [value for _, value in sorted(found)]


def _strict_values(text: str) -> list[str]:
    root = ET.fromstring(text)
    values: list[str] = []
    for node in root.iter():
        values.extend(node.attrib.values())
        if node.text and str(node.tag).lower() not in _SKIP_TAGS:
            values.append(node.text)
    return values


def parse_sources(raw: bytes) -> list[str]:
    """Пути компонентов из записи `Sources` (порядок как в файле, без повторов).

    Берутся значения атрибутов и тексты элементов, похожие на путь к `.m3d`/`.a3d`. Сначала строгий разбор XML,
    при ошибке терпимый (настоящая запись v25 не является правильным XML). Если и так путей нет, нечитаемый XML
    это `RefFormatError`."""
    try:
        text = _decode(raw)
    except UnicodeDecodeError as e:
        raise RefFormatError(f"запись {SOURCES_ENTRY} не в UTF-16/UTF-8 ({e})") from None
    text = _DECLARATION.sub("", text.lstrip("\ufeff"), count=1)
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise RefFormatError(f"запись {SOURCES_ENTRY}: неожиданный DOCTYPE, читать не стали")
    try:
        values = _strict_values(text)
    except ET.ParseError as e:
        values = _tolerant_values(text)
        if not any(_looks_like_component(v) for v in values):
            raise RefFormatError(f"запись {SOURCES_ENTRY} не читается как XML ({e})") from None
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if _looks_like_component(value):
            path = value.strip().strip('"')
            if path not in seen:
                seen.add(path)
                out.append(path)
    return out


def read_assembly_refs(path: str | Path) -> list[str]:
    """Пути компонентов сборки, как они записаны в файле (без КОМПАСа). Формат не распознан: `RefFormatError`."""
    src = Path(path)
    try:
        if not zipfile.is_zipfile(src):
            raise RefFormatError("файл не ZIP: формат сборки не распознан (известен только формат v25)")
        with zipfile.ZipFile(src) as zf:
            names = {name.lower(): name for name in zf.namelist()}
            entry = names.get(SOURCES_ENTRY.lower())
            if entry is None:
                raise RefFormatError(f"в файле нет записи {SOURCES_ENTRY}: формат сборки не распознан")
            info = zf.getinfo(entry)
            if info.file_size > MAX_SOURCES_BYTES:
                raise RefFormatError(f"запись {SOURCES_ENTRY} слишком большая ({info.file_size} байт)")
            raw = zf.read(entry)
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as e:
        raise RefFormatError(f"файл не прочитан ({e})") from None
    refs = parse_sources(raw)
    if not refs:
        raise RefFormatError(f"в записи {SOURCES_ENTRY} не найдено ни одного пути к компонентам (сборка пустая "
                             "или формат не распознан)")
    return refs


# --- пути ------------------------------------------------------------------------------------------------
def _is_windows_absolute(raw: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:[\\/]", raw)) or raw.startswith(("\\\\", "//"))


def is_network(raw: str) -> bool:
    """Сетевой путь (UNC): `\\\\сервер\\папка\\...`."""
    return raw.startswith(("\\\\", "//"))


def resolve_ref(assembly: Path, raw: str) -> tuple[Path | None, str]:
    """Где лежит компонент: (локальный путь или None, абсолютный путь текстом).

    Относительный путь считается от папки сборки (разделитель `\\` как в Windows). Путь Windows с диском или
    сетевой на другой системе (тесты на Linux) не проверяется на диске: локальный путь None."""
    text = raw.strip()
    if _is_windows_absolute(text):
        if os.name == "nt":
            local = Path(ntpath.normpath(text))
            return local, str(local)
        return None, ntpath.normpath(text)
    if os.name == "nt":
        joined = ntpath.normpath(ntpath.join(str(assembly.parent), text))
        return Path(joined), joined
    rel = text.replace("\\", "/")
    joined = posixpath.normpath(posixpath.join(assembly.parent.as_posix(), rel))
    return Path(joined), joined


def _key(path: Path | str) -> str:
    text = os.path.normpath(os.path.abspath(str(path)))
    return os.path.normcase(text)


def _inside(path: Path | str, folder: Path | str) -> bool:
    """Путь внутри папки (без учёта регистра на Windows, без разрешения ссылок)."""
    p, f = _key(path), _key(folder)
    return p == f or p.startswith(f.rstrip(os.sep) + os.sep)


def _inside_text(target: str, folder: str) -> bool:
    """Сравнение путей Windows текстом (путь с диском на другой системе)."""
    a = ntpath.normcase(ntpath.normpath(target))
    b = ntpath.normcase(ntpath.normpath(folder)).rstrip("\\")
    return a == b or a.startswith(b + "\\")


def _actual_name(path: Path) -> Path:
    """Путь с настоящим регистром имени файла (на Windows `деталь.m3d` найдёт `Деталь.m3d`)."""
    parent = path.parent
    try:
        names = os.listdir(parent)
    except OSError:
        return path
    if path.name in names:
        return path
    low = path.name.lower()
    for name in names:
        if name.lower() == low:
            return parent / name
    return path


# --- настройки ------------------------------------------------------------------------------------------
def load_settings(folder: Path) -> tuple[list[str], list[str], list[str]]:
    """(include, exclude, разрешённые папки) из `.mkga/config.json`; без файла шаблоны по умолчанию."""
    path = folder / CONFIG_PATH
    if not path.is_file():
        return list(DEFAULT_INCLUDE), list(DEFAULT_EXCLUDE), []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise VcsError(f"не удалось прочитать {CONFIG_PATH}: {e}") from None
    if not isinstance(data, dict):
        raise VcsError(f"{CONFIG_PATH}: ожидался объект JSON")
    include = data.get("include") or list(DEFAULT_INCLUDE)
    exclude = data.get("exclude") or []
    allowed = data.get(ALLOWED_KEY) or []
    for items, title in ((include, "include"), (exclude, "exclude"), (allowed, ALLOWED_KEY)):
        if not isinstance(items, list) or not all(isinstance(x, str) and x.strip() for x in items):
            raise VcsError(f"{CONFIG_PATH}: поле {title} должно быть списком непустых строк")
    return list(include), list(exclude), [x.strip() for x in allowed]


def allowed_folders(folder: Path, allowed: list[str]) -> list[str]:
    """Разрешённые папки абсолютными путями: переменные окружения раскрыты, относительные от папки проекта."""
    out = []
    for item in allowed:
        text = os.path.expandvars(os.path.expanduser(item))
        if _is_windows_absolute(text) and os.name != "nt":
            out.append(ntpath.normpath(text))
            continue
        path = Path(text.replace("\\", "/") if os.name != "nt" else text)
        if not path.is_absolute():
            path = folder / path
        out.append(os.path.normpath(str(path)))
    return out


def _is_allowed(local: Path | None, target: str, folders: list[str]) -> bool:
    """Компонент лежит в разрешённой папке. Путь Windows с диском на другой системе сравнивается текстом."""
    for allowed in folders:
        if local is not None and (os.name == "nt" or not _is_windows_absolute(allowed)) and _inside(local, allowed):
            return True
        if local is None and _is_windows_absolute(allowed) and _inside_text(target, allowed):
            return True
    return False


def _wanted(rel: str, include: list[str], exclude: list[str]) -> bool:
    """Шаблоны как в `Repo` и git: регистр букв различается (`*.m3d` не берёт `Деталь.M3D`)."""
    name = PurePosixPath(rel).name

    def match(patterns: list[str]) -> bool:
        return any(fnmatchcase(rel, p) or fnmatchcase(name, p) for p in patterns)

    return match(include) and not match(exclude)


def _unversioned_reason(rel: str, include: list[str], exclude: list[str]) -> str | None:
    """Почему файл не попадёт в версии по шаблонам проекта (None: попадёт)."""
    if _wanted(rel, include, exclude):
        return None
    pure = PurePosixPath(rel)
    lower = pure.with_suffix(pure.suffix.lower()).as_posix()
    if pure.suffix != pure.suffix.lower() and _wanted(lower, include, exclude):
        return (f"расширение заглавными буквами ({pure.suffix}): шаблоны версий различают регистр; переименуйте "
                f"в {PurePosixPath(lower).name} и поправьте ссылку в КОМПАС")
    if any(fnmatchcase(rel, p) or fnmatchcase(pure.name, p) for p in exclude):
        return f"исключён шаблоном exclude в {CONFIG_PATH}"
    return f"не подходит под шаблоны include в {CONFIG_PATH}"


def _git_ignored(folder: Path, rels: list[str], git: Path | None) -> set[str]:
    """Какие из путей (POSIX внутри проекта) git не возьмёт из-за `.gitignore`/`info/exclude` (только чтение)."""
    if not rels or git is None or not (folder / ".git").exists():
        return set()
    data = run_git(folder, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--", *rels,
                   read_only=True, git=git, env={"GIT_LITERAL_PATHSPECS": "1"})
    return {item.decode("utf-8", "replace") for item in data.split(b"\0") if item}


# --- проверка проекта -------------------------------------------------------------------------------------
def project_assemblies(folder: Path, exclude: list[str]) -> list[Path]:
    """Сборки в папке проекта (любой регистр расширения), кроме `.git`, `.mkga` и исключённых (`~$*`, `*.bak`)."""
    out = []
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            if not name.lower().endswith(ASSEMBLY_SUFFIX):
                continue
            if any(fnmatchcase(name, p) for p in exclude):
                continue
            out.append(Path(dirpath) / name)
    return out


def _display(path: Path, folder: Path) -> str:
    """Путь для отчёта: POSIX внутри проекта (регистр букв как на диске) или абсолютный вне его."""
    if _inside(path, folder):
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(folder))
        return PurePosixPath(*Path(rel).parts).as_posix()
    return str(path)


def check_project(folder: str | Path, git: str | Path | None = None, *, use_git: bool = True) -> RefReport:
    """Проверить все сборки проекта (и их подсборки): что в версии не попадёт или отсутствует.

    Только читает. Без git проверка `.gitignore` пропускается (об этом строка в `notes`)."""
    root = Path(folder).expanduser()
    if not root.is_dir():
        raise VcsError(f"папки нет: {root}")
    root = Path(os.path.abspath(root))
    include, exclude, allowed = load_settings(root)
    allowed_abs = allowed_folders(root, allowed)
    report = RefReport(folder=root)

    pending: list[tuple[Finding, str]] = []         # находки-кандидаты «вне версий» до проверки .gitignore
    visited: set[str] = set()

    def walk(assembly: Path, via: tuple[str, ...]) -> None:
        key = _key(assembly)
        if key in visited:
            return
        visited.add(key)
        shown = _display(assembly, root)
        try:
            refs = read_assembly_refs(assembly)
        except RefFormatError as e:
            report.findings.append(Finding(UNREADABLE, shown, "", "", f"не удалось проверить: {e}", via))
            return
        for raw in refs:
            local, target = resolve_ref(assembly, raw)
            if _is_allowed(local, target, allowed_abs):
                continue
            network = is_network(raw.strip())
            inside = local is not None and _inside(local, root)
            # Сетевую папку на диске не проверяем: недоступный сервер держал бы проверку десятки секунд.
            exists = local.is_file() if local is not None and not network else None
            if exists is False:
                where = "в папке проекта" if inside else "вне папки проекта"
                report.findings.append(Finding(MISSING, shown, raw, target, f"файла нет ({where}): переименован, "
                                               "перемещён или не получен с сервера", via))
                continue
            if not inside:
                if network:
                    reason = "сетевая папка вне проекта"
                elif local is None:
                    reason = "другой диск или папка вне проекта"
                else:
                    reason = "вне папки проекта"
                report.findings.append(Finding(OUTSIDE, shown, raw, target, reason, via))
            else:
                actual = _actual_name(local)
                rel = _display(actual, root)
                why = _unversioned_reason(rel, include, exclude)
                if why is not None:
                    report.findings.append(Finding(UNVERSIONED, shown, raw, str(actual), why, via))
                else:
                    pending.append((Finding(UNVERSIONED, shown, raw, str(actual),
                                            "исключён .gitignore (git его не возьмёт)", via), rel))
            if exists and raw.strip().lower().endswith(ASSEMBLY_SUFFIX):
                walk(local, (*via, shown))

    for assembly in project_assemblies(root, exclude):
        report.assemblies.append(_display(assembly, root))
        walk(assembly, ())

    if pending:
        exe = None
        if use_git:
            exe = Path(git) if git is not None else find_git()
        if exe is None or not (root / ".git").exists():
            report.notes.append("Проверка .gitignore не выполнена: " + ("git не найден." if exe is None
                                                                         else "папка ещё не репозиторий."))
        else:
            try:
                ignored = _git_ignored(root, sorted({rel for _f, rel in pending}), exe)
            except VcsError as e:
                ignored = set()
                report.notes.append(f"Проверка .gitignore не выполнена: {e}")
            report.findings.extend(f for f, rel in pending if rel in ignored)

    report.findings.sort(key=lambda f: (_ORDER.index(f.kind), f.via, f.assembly, f.ref.lower()))
    return report
