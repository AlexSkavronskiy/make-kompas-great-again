"""API5: вызовы по номеру члена из библиотеки типов и растровый экспорт детали без показа окна.

Зачем отдельно от API7: часть нужных методов есть только в API5 (картинка детали). Поздняя привязка
(единственный режим проекта, см. `kompas.force_late_binding`) по ИМЕНИ эти методы не отдаёт («Член группы
не найден»), поэтому вызов идёт как в `com_iface.py`: QueryInterface по IID интерфейса, номер члена (memid)
из библиотеки типов API5 и `Invoke` с этим номером. Логика та же, что в исследовании API
(`tools/probe_ai_api.py`, задача A01), здесь она перенесена в ядро (задача A03).

    api = Api5()
    kobj = api.query(kompas.api5, "KompasObject")
    doc = api.query(api.call(kobj, "Document3D"), "ksDocument3D")
    api.call(doc, "Open", str(Path(путь).resolve()), True)    # True = скрыто, окно не показывается

Готовое действие: `render_image(kompas, путь, цель, fmt="png", dpi=150, session=...)` — изометрия детали
в PNG или JPG. Документ открывается скрыто, только чтение, и закрывается в любом случае (в том числе при
исключении). Файл, уже открытый в КОМПАСе, скрыто повторно не открывается (`Open` вернёт False), поэтому
это проверяется ДО вызова `Open`: чужой документ мы не закрываем (docs/PRINCIPLES.md, п. 1).

Картинка всегда пишется через `mkga.core.safe_io`, даже если сессию не передали: без сессии `render_image`
создаёт её сам. Существующий файл попадает в снимок, `undo` его вернёт, а при ошибке откат не оставит
полузаписанной картинки. КОМПАС пишет во временную папку, в цель байты попадают только после успеха:
старый файл с тем же именем не может сойти за новую картинку. Цель обязана иметь расширение `.png`,
`.jpg` или `.jpeg`; путь, который является файлом детали (символическая или жёсткая ссылка), отвергается.

Поддерживаются только PNG и JPG: в исследовании A01 на v25 (30.11.2026, `python tools/probe_ai_api.py image`)
получены именно они. Код 0 (BMP) в библиотеке типов есть, но выгрузка BMP не проверялась и не предлагается.
Сам этот модуль живым прогоном не проверялся: тесты идут на фейковом КОМПАСе (`mkga/core/fake.py`).

Фейковый КОМПАС: объект может иметь крючок `_iface_(iface, kind, member, args)` — тогда вызов уходит туда
(kind: "call" | "get" | "put"). Готовые крючки для картинки есть в этом модуле (`FakeApi5`): их достаточно,
чтобы `render_image` работал без КОМПАСа и писал PNG- или JPG-заглушку.

Ловушки, отмеченные в исследовании A01 на v25:

- формат задаёт поле `format` параметра (3 PNG, 2 JPG), а не расширение имени файла: без `format` получится BMP;
- пока скрытый документ открыт, он виден в `Documents.Count`;
- путь документа в версиях читается по-разному: проверка «уже открыт» перебирает свойства и не падает, если
  какого-то нет (набор подтверждён не на всех версиях).
"""

from __future__ import annotations

import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import constants as C
from .kompas import API5_TYPELIB, KompasError, com_errors
from .safe_io import BackupStore

# Значения поля `format` параметра растра (Kompas6Constants, ksRasterFormat*), подтверждены на v25.
JPG, PNG = 2, 3
RASTER_FORMATS = {"png": PNG, "jpg": JPG, "jpeg": JPG}

# Расширения цели, которые принимает render_image (BMP не поддерживается).
_TARGET_SUFFIXES = frozenset(f".{name}" for name in RASTER_FORMATS)

# Свойства документа, по которым можно узнать его путь (набор у разных версий разный, проверено не всё).
# Порядок важен: на v25 `FileName` пуст, `Path` это только ПАПКА, а полный путь лежит в `PathName`.
_PATH_ATTRS = ("PathName", "FileName", "Path")

#: Типы документов, в модели которых могут быть компоненты из других файлов.
_ASSEMBLY_TYPES = (C.ksDocumentAssembly, C.ksDocumentTechnologyAssembly)


# --- служебное ---------------------------------------------------------------------------------
def _hook(obj) -> Any:
    """Крючок фейкового КОМПАСа у объекта (`_iface_`) или None. У COM-объекта его нет."""
    try:
        return getattr(obj, "_iface_", None)
    except Exception:  # COM-обёртка может не знать такого свойства
        return None


def _raw(x):
    """pywin32-обёртка -> «сырой» IDispatch (его и нужно спрашивать через QueryInterface)."""
    return getattr(x, "_oleobj_", x)


def _wrap(x):
    """Вернувшийся IDispatch -> обёртка с доступом по именам; всё остальное без изменений (фейк, числа)."""
    try:
        import pythoncom
        from win32com.client import dynamic
    except ImportError:  # без pywin32 настоящего КОМПАСа нет; фейк возвращает обычные объекты
        return x
    if isinstance(x, pythoncom.TypeIIDs[pythoncom.IID_IDispatch]):
        return dynamic.Dispatch(x)
    if isinstance(x, tuple):
        return tuple(_wrap(i) for i in x)
    return x


class Member:
    """Пара «объект + номера членов интерфейса»: то, на чём вызываются методы API5.

    Получается из `Api5.query`; `disp` это IDispatch нужного интерфейса, `ids` — номера членов по именам.
    """

    __slots__ = ("obj", "disp", "ids", "iface")

    def __init__(self, obj, disp, ids: dict[str, int], iface: str):
        self.obj, self.disp, self.ids, self.iface = obj, disp, ids, iface

    def __repr__(self) -> str:  # для сообщений об ошибках
        return f"Member({self.iface})"


class Api5:
    """Вызовы API5 по номеру члена из библиотеки типов (по имени поздняя привязка не отвечает).

    Библиотека типов загружается при первом обращении и запоминается в объекте; без pywin32
    (Linux, тесты на фейке) ничего не грузится, пока не понадобится настоящий COM.
    """

    def __init__(self) -> None:
        self._infos: dict[str, Any] | None = None
        self._ids: dict[str, tuple[Any, dict[str, int]]] = {}

    def typeinfos(self) -> dict[str, Any]:
        """Интерфейсы библиотеки типов API5 по имени (загружается один раз)."""
        if self._infos is None:
            try:
                import pythoncom
            except ImportError as e:  # не Windows или нет pywin32
                raise KompasError("для API5 нужен Windows и пакет pywin32 (pip install pywin32)") from e
            with com_errors("загрузка библиотеки типов API5"):
                lib = pythoncom.LoadRegTypeLib(API5_TYPELIB, 1, 0, 0)
                self._infos = {lib.GetDocumentation(i)[0]: lib.GetTypeInfo(i)
                               for i in range(lib.GetTypeInfoCount())}
        return self._infos

    def member_ids(self, iface: str) -> tuple[Any, dict[str, int]]:
        """IID интерфейса и номера его членов по именам (запоминается)."""
        if iface not in self._ids:
            ti = self.typeinfos().get(iface)
            if ti is None:
                raise KompasError(f"интерфейс {iface} не найден в библиотеке типов API5")
            attr = ti.GetTypeAttr()
            ids: dict[str, int] = {}
            for i in range(attr.cFuncs):
                fd = ti.GetFuncDesc(i)
                ids[ti.GetNames(fd.memid)[0]] = fd.memid
            self._ids[iface] = (attr.iid, ids)
        return self._ids[iface]

    def query(self, obj, iface: str) -> Member:
        """Запросить у объекта интерфейс `iface` (QueryInterface); у фейка — просто крючок."""
        if _hook(obj) is not None:  # фейковый КОМПАС: IID и номера членов не нужны
            return Member(obj, None, {}, iface)
        iid, ids = self.member_ids(iface)      # здесь же понятная ошибка, если нет pywin32 или интерфейса
        import pythoncom

        with com_errors(f"запрос интерфейса {iface} (API5)"):
            disp = _raw(obj).QueryInterface(iid, pythoncom.IID_IDispatch)
        return Member(obj, disp, ids, iface)

    def call(self, member: Member, name: str, *args):
        """Метод интерфейса `name`."""
        return self._invoke(member, "call", name, args)

    def get(self, member: Member, name: str, *args):
        """Свойство (в том числе с параметрами) на чтение."""
        return self._invoke(member, "get", name, args)

    def put(self, member: Member, name: str, *args):
        """Свойство на запись: последний аргумент это значение."""
        return self._invoke(member, "put", name, args)

    def _invoke(self, member: Member, kind: str, name: str, args: tuple):
        hook = _hook(member.obj) if member.disp is None else None
        if member.disp is None:
            if hook is None:
                raise KompasError(f"API5: объект не поддерживает интерфейс {member.iface} ({name})")
            with com_errors(f"фейк API5: {member.iface}.{name}"):
                return _wrap(hook(member.iface, kind, name, args))
        memid = member.ids.get(name)
        if memid is None:
            raise KompasError(f"у интерфейса {member.iface} нет члена {name} (API5)")
        import pythoncom

        flags = {"call": pythoncom.DISPATCH_METHOD, "get": pythoncom.DISPATCH_PROPERTYGET,
                 "put": pythoncom.DISPATCH_PROPERTYPUT}[kind]
        with com_errors(f"{member.iface}.{name} (API5)"):
            result = member.disp.Invoke(memid, 0, flags, True, *(_raw(a) for a in args))
        return _wrap(result)


# --- что открыто в КОМПАСе ----------------------------------------------------------------------
def document_path(doc) -> Path | None:
    """Путь открытого документа или None (новый несохранённый документ пути не имеет).

    `Name` документа это имя, а не путь; путь в версиях читается по-разному (`FileName`, `Path`,
    `PathName`), поэтому свойства перебираются и отсутствие любого из них не считается ошибкой.
    """
    for name in _PATH_ATTRS:
        try:
            value = getattr(doc, name)
        except Exception:  # такого свойства в этой версии нет
            continue
        if isinstance(value, str) and value.strip():
            if name == "Path" and value.endswith(("\\", "/")):          # это папка: добавить имя файла
                title = getattr(doc, "Name", None)
                if not isinstance(title, str) or not title.strip():
                    continue
                return Path(value) / title
            return Path(value)
    return None


def _key(path: str | Path) -> str:
    """Сравнимый вид пути (Windows не различает регистр, символические ссылки и т.п.)."""
    try:
        return str(Path(path).expanduser().resolve()).casefold()
    except OSError:
        return str(path).casefold()


def is_open(kompas, path: str | Path) -> bool:
    """Открыт ли этот файл в КОМПАСе (видимо или скрыто).

    Документы без пути (новый несохранённый) пропускаются, а если у объекта нет коллекции документов
    (упрощённая заглушка в тестах), проверять нечего: False.
    """
    target = _key(path)
    try:
        with com_errors("чтение списка открытых документов"):
            docs = kompas.app7.Documents
            count = int(docs.Count)
            items = [docs.Item(i) for i in range(count)]
    except (AttributeError, TypeError, ValueError):
        return False
    for doc in items:
        opened = document_path(doc)
        if opened is not None and _key(opened) == target:
            return True
    return False


def _documents_list(kompas) -> list:
    try:
        with com_errors("чтение списка открытых документов"):
            docs = kompas.app7.Documents
            return [docs.Item(i) for i in range(int(docs.Count))]
    except (AttributeError, TypeError, ValueError):
        return []


def _component_files(top, found: set[str]) -> None:
    """Файлы всех компонентов модели, включая вложенные подсборки."""
    parts = getattr(top, "Parts", None)
    if parts is None:
        return
    for i in range(int(parts.Count)):
        child = parts.Part(i)
        name = str(child.FileName or "").strip()
        if name:
            key = _key(name)
            if key in found:
                continue
            found.add(key)
        _component_files(child, found)


def files_in_use(kompas) -> set[str]:
    """Файлы, которые сейчас держит КОМПАС: открытые документы и компоненты открытых сборок (в виде `_key`).

    Компоненты открытой сборки в `Documents` не входят (проверено на v25 для скрыто открытой сборки), но
    КОМПАС уже загрузил их в память: замена такого файла на диске потом затирается сохранением. Если состав
    сборки прочитать не удалось, бросается `KompasError` (вызывающий код считает файлы занятыми).
    """
    found: set[str] = set()
    for doc in _documents_list(kompas):
        opened = document_path(doc)
        if opened is not None:
            found.add(_key(opened))
        if getattr(doc, "DocumentType", None) in _ASSEMBLY_TYPES:
            with com_errors("чтение состава открытой сборки"):
                _component_files(doc.TopPart, found)
    return found


def in_use_checker(kompas):
    """Проверка «файл занят КОМПАСом» для одной операции: состав открытых документов читается один раз."""
    cache: list[set[str]] = []

    def check(path: str | Path) -> bool:
        if not cache:
            cache.append(files_in_use(kompas))
        return _key(path) in cache[0]

    return check


def is_in_use(kompas, path: str | Path) -> bool:
    """Открыт ли файл сам или как компонент открытой сборки. Для защиты от перезаписи на диске."""
    return _key(path) in files_in_use(kompas)


# --- картинка -----------------------------------------------------------------------------------
def format_code(fmt: str | int) -> int:
    """Код формата растра по имени ("png", "jpg") или по готовому числу константы."""
    if isinstance(fmt, bool):
        raise KompasError(f"неизвестный формат картинки: {fmt!r}")
    if isinstance(fmt, int):
        if fmt in (JPG, PNG):
            return fmt
        raise KompasError(f"неизвестный формат картинки: {fmt!r} (2 JPG, 3 PNG; BMP не поддерживается)")
    code = RASTER_FORMATS.get(str(fmt).lower().lstrip("."))
    if code is None:
        raise KompasError(f"неизвестный формат картинки: {fmt!r} (png или jpg; BMP не поддерживается)")
    return code


def _same_file(a: Path, b: Path) -> bool:
    """Один и тот же файл: тот же путь, символическая или жёсткая ссылка."""
    try:
        return a.samefile(b)
    except OSError:  # цели ещё нет (или нет прав): сравниваем разрешённые пути
        try:
            return a.resolve() == b.resolve()
        except OSError:
            return False


@contextmanager
def _open_hidden(api: Api5, kobj: Member, src: Path) -> Iterator[Member]:
    """Открыть деталь скрыто и закрыть её в любом случае (даже если внутри было исключение)."""
    doc = api.query(api.call(kobj, "Document3D"), "ksDocument3D")
    if not api.call(doc, "Open", str(src.resolve()), True):
        raise KompasError(
            f"КОМПАС не открыл {src.name} скрыто: возможно, документ уже открыт (закройте его) "
            "или файл занят другой программой")
    try:
        yield doc
    except BaseException:
        try:
            api.call(doc, "close")
        except Exception:   # не подменяем исходную ошибку ошибкой закрытия
            pass
        raise
    else:
        try:
            api.call(doc, "close")
        except Exception as e:
            raise KompasError(f"не удалось закрыть скрытый документ {src.name}: {e}") from e


def render_image(kompas, path: str | Path, target: str | Path, fmt: str | int = "png", dpi: int = 150,
                 session=None) -> Path:
    """Сохранить изометрию детали в PNG или JPG, НЕ показывая окно и не меняя документ.

    `kompas`: подключённый КОМПАС (`mkga.core.kompas.Kompas`) или фейковый.
    `path`: файл детали (`.m3d`); `target`: куда писать картинку (`.png`, `.jpg` или `.jpeg`).
    `fmt`: "png" (по умолчанию) или "jpg" (можно число константы 3/2). Формат задаёт параметр растра,
    а не расширение: при "jpg" и имени `*.png` внутри будет JPG. BMP не поддерживается.
    `dpi`: разрешение (`extResolution`), 150 по умолчанию.
    `session`: сессия отката (`ctx.session(...)` или `BackupStore().begin(...)`). Если не передана,
    создаётся своя. Запись всегда идёт через `session.write_bytes`: существующая картинка попадает в
    снимок, `undo` её вернёт, а при ошибке сессия откатится. При предпросмотре (`session.dry_run`) на диск
    ничего не пишется и КОМПАС не запускается.

    КОМПАС пишет картинку во временную папку, в цель она попадает через сессию только после успеха.
    Поэтому старый файл с тем же именем не может сойти за новую картинку.

    Файл, уже открытый в КОМПАСе, не открывается повторно скрыто: об этом понятная ошибка, чужой документ
    не закрывается. Скрытый документ закрывается всегда, в том числе при исключении. Цель, которая является
    файлом детали (символическая или жёсткая ссылка), отвергается.

    Возвращает путь картинки. Живым прогоном этот код не проверялся (см. docstring модуля).
    """
    src = Path(path).expanduser().resolve()
    dst = Path(target).expanduser()
    code = format_code(fmt)
    if isinstance(dpi, bool) or not isinstance(dpi, int) or not 30 <= dpi <= 1200:
        raise KompasError(f"разрешение картинки должно быть целым числом 30..1200, а не {dpi!r}")
    if not src.is_file():
        raise KompasError(f"файл не найден: {src}")
    if dst.is_dir():
        raise KompasError(f"по пути картинки папка: {dst}")
    if dst.suffix.lower() == ".bmp":
        raise KompasError("BMP не поддерживается: сохраните картинку как .png или .jpg")
    if dst.suffix.lower() not in _TARGET_SUFFIXES:
        raise KompasError(f"картинку можно сохранить только как .png или .jpg, а не как {dst.name!r}")
    if dst.is_symlink() or _same_file(dst, src):
        raise KompasError(f"нельзя сохранить картинку поверх файла детали: {dst}")
    if not dst.parent.is_dir():
        raise KompasError(f"папки для картинки нет: {dst.parent}")
    if is_open(kompas, src):
        raise KompasError(f"документ уже открыт в КОМПАСе: {src.name}. Закройте его и повторите "
                          "(открыть чужой документ скрыто нельзя, а закрывать его мы не будем)")
    if session is not None and session.dry_run:
        session.write_bytes(dst, b"")           # только запись в список изменений предпросмотра
        return dst

    api = Api5()
    # Крючок фейка обычно у `kompas.api5`, но принимаем и крючок на самом объекте `Kompas`:
    # так фейк подключается, даже если заглушка API5 чужая.
    source = kompas.api5
    if _hook(source) is None and _hook(kompas) is not None:
        source = kompas
    if _hook(source) is None and not hasattr(source, "_oleobj_"):
        raise KompasError("у заглушки API5 нет крючка _iface_ (см. mkga.core.api5.FakeApi5): "
                          "картинку на фейковом КОМПАСе так не получить")
    kobj = api.query(source, "KompasObject")
    ext = ".png" if code == PNG else ".jpg"
    with tempfile.TemporaryDirectory(prefix="mkga-image-", ignore_cleanup_errors=True) as tmp:
        staged = Path(tmp) / f"image{ext}"      # свежая папка: старый файл цели сюда не попадёт
        with _open_hidden(api, kobj, src) as doc:
            params = api.call(doc, "RasterFormatParam")
            if params is None:
                raise KompasError("КОМПАС не вернул параметры растрового экспорта")
            # Поля можно ставить по именам: параметр приходит как IDispatch (так было в исследовании A01).
            try:
                params.format = code
                params.colorBPP = 24
                params.extResolution = int(dpi)
                params.extScale = 1.0
            except Exception as e:
                raise KompasError(f"не удалось задать параметры картинки: {e}") from e
            if not api.call(doc, "SaveAsToRasterFormat", str(staged), params):
                raise KompasError(f"КОМПАС не сохранил картинку для {src.name}")
        if not staged.is_file() or staged.stat().st_size == 0:
            raise KompasError(f"КОМПАС сообщил об успехе, но файла картинки нет: {staged.name}")
        data = staged.read_bytes()

    if session is None:
        store = BackupStore()
        with store.begin("inspect", f"Картинка детали {src.name}") as own:
            own.write_bytes(dst, data)
    else:
        session.write_bytes(dst, data)
    return dst


# --- фейковый КОМПАС ----------------------------------------------------------------------------
# Минимальные, но настоящие по формату заглушки картинок: PNG (1x1) и JPG.
_STUB_PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
             b"\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
             b"\x00\x00\x00\x00IEND\xaeB`\x82")
_STUB_JPG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00H\x00H\x00\x00\xff\xd9"
_STUBS = {PNG: _STUB_PNG, JPG: _STUB_JPG}


class FakeApi5:
    """Крючки API5 для фейкового КОМПАСа: `render_image` работает без КОМПАСа.

    Подключение (в `mkga/core/fake.py`, у заглушки API5 и у документа):

        api = FakeApi5()
        def _iface_(self, iface, kind, member, args):
            return self._api5._iface_(iface, kind, member, args)

    `FakeApi5` сам отдаёт себя же как документ для `ksDocument3D`, поэтому второго класса не нужно.
    Поведение: `Open` запоминается (и возвращает `open_result`), `SaveAsToRasterFormat` пишет картинку-
    заглушку настоящего формата (PNG/JPG) и запоминает `dpi`, `close` считает закрытия.
    """

    def __init__(self) -> None:
        self.open_result = True          # False: имитировать «документ уже открыт» / отказ
        self.save_result = True          # False: имитировать отказ сохранения картинки
        self.opened: list[str] = []      # пути, которые просили открыть скрыто
        self.rendered: list[Path] = []   # куда сохранили картинку
        self.params: list[dict] = []     # с какими параметрами сохраняли
        self.closed = 0                  # сколько раз документ закрыли

    def _iface_(self, iface: str, kind: str, member: str, args: tuple):
        if (iface, member) == ("KompasObject", "Document3D"):
            return self
        if iface != "ksDocument3D":
            raise NotImplementedError(f"фейк API5: {iface}.{member}")
        if member == "Open":
            path = str(args[0])
            self.opened.append(path)
            return bool(self.open_result)
        if member == "RasterFormatParam":
            return _FakeRasterParams()
        if member == "SaveAsToRasterFormat":
            if not self.save_result:
                return False
            target = Path(str(args[0]))
            param = args[1] if len(args) > 1 else None
            code = int(getattr(param, "format", PNG))
            self.params.append({"format": code,
                                "colorBPP": int(getattr(param, "colorBPP", 24)),
                                "extResolution": int(getattr(param, "extResolution", 150)),
                                "extScale": float(getattr(param, "extScale", 1.0))})
            target.write_bytes(_STUBS[code])
            self.rendered.append(target)
            return True
        if member in ("close", "Close"):
            self.closed += 1
            return None
        raise NotImplementedError(f"фейк API5: {iface}.{member}")


class _FakeRasterParams:
    """Параметры растра для фейка: поля, которые выставляет `render_image`."""

    def __init__(self) -> None:
        self.format, self.colorBPP = PNG, 24
        self.extResolution, self.extScale = 150, 1.0
