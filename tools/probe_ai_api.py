"""Проверка возможностей API КОМПАС, на которых строится ИИ-агент и контроль версий (docs/AI_AND_VERSIONS.md, п. 7).

Нужен ЗАПУЩЕННЫЙ КОМПАС (проверено на v25.0.5.0, 30.11.2026). Скрипт создаёт СВОЮ скрытую деталь (цилиндр R10 x 20 с
отверстием R3), читает из неё данные и закрывает её без сохранения. Ваши документы не затрагиваются. Что проверяется:

    python tools/probe_ai_api.py tree        # дерево построения: эскизы, операции, их параметры
    python tools/probe_ai_api.py bounds      # габариты тела (GetGabarit) и переменные детали
    python tools/probe_ai_api.py image       # картинка модели PNG/JPG без показа окна (API5)
    python tools/probe_ai_api.py all         # всё подряд (по умолчанию)

Результаты и ограничения: docs/AI_AND_VERSIONS.md, раздел «Результаты исследования». Код функций можно переносить в
`mkga.core` как есть (он использует только `mkga.core.com_iface` и вызовы по номеру члена из библиотеки типов).
"""

from __future__ import annotations

import math
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mkga.console import ensure_utf8_output  # noqa: E402
from mkga.core import com_iface  # noqa: E402
from mkga.core.kompas import API5_TYPELIB, connect  # noqa: E402
from mkga.core.model3d import Part  # noqa: E402

PNG, JPG = 3, 2          # ksRasterFormatPNG, ksRasterFormatJPG (Kompas6Constants)


def build_sample(kompas) -> Part:
    """Цилиндр R10 x 20 со сквозным отверстием R3 в новой скрытой детали (владеем ею, поэтому можем закрыть)."""
    part = Part.new(kompas)
    with part.sketch("XOY") as sketch:
        sketch.circle(0, 0, 10)
    part.extrude(sketch, 20)
    with part.sketch("XOY") as hole:
        hole.circle(0, 0, 3)
    part.cut_extrude(hole, direction="both")
    part.verify_volume(math.pi * (10 ** 2 - 3 ** 2) * 20, 1e-6)
    return part


def read_tree(top) -> list[dict]:
    """Дерево построения детали: порядок, имя и параметры эскизов и операций выдавливания (в том числе вырезов).

    `top.SubFeatures(0, False, False)` даёт все элементы дерева по порядку (имена вида «Эскиз:1»,
    «Элемент выдавливания:1»); параметры читаются через типизированные коллекции модели: `Sketchs`, `Extrusions`
    (`Direction`, `ExtrusionType(Normal)`, `Depth(Normal)`, `OperationResult`: 1 это тело, 2 вырез). Другие коллекции
    (`Rotateds`, `Holes3D`, `Chamfers`, `Fillets`, `Cuts` и т.д.) читаются так же.
    """
    order = [f.Name for f in top.SubFeatures(0, False, False)]
    sketches = {}
    for i in range(top.Sketchs.Count):
        s = top.Sketchs.Item(i)
        sketches[s.Name] = {"kind": "sketch", "plane": s.Plane.Name if s.Plane else None}
    ops = {}
    for i in range(top.Extrusions.Count):
        e = top.Extrusions.Item(i)
        ops[e.Name] = {"kind": "extrusion", "sketch": e.Sketch.Name, "direction": int(e.Direction),
                       "end_type": int(e.ExtrusionType(True)), "depth_normal": float(e.Depth(True)),
                       "depth_reverse": float(e.Depth(False)), "result": int(e.OperationResult)}
    return [{"name": name, **sketches.get(name, ops.get(name, {"kind": "other"}))} for name in order]


def read_bounds(top) -> tuple[float, ...]:
    """Габарит первого тела (x1, y1, z1, x2, y2, z2) в мм: `IFeature7.ResultBodies` -> `IBody7.GetGabarit`."""
    body = com_iface.get(top, "IFeature7", "ResultBodies")      # у детали с одним телом это сам IBody7
    outs = com_iface.out_doubles(6)
    if not com_iface.invoke_with_outs(body, "GetGabarit", *outs):
        raise RuntimeError("КОМПАС не вернул габарит")
    return tuple(round(float(o.value), 6) for o in outs)


def read_variables(top) -> list[tuple[str, float, str]]:
    """Переменные детали (имя, значение, комментарий): `VariablesCount` и `Variable(i)` интерфейса IFeature7."""
    count = int(com_iface.get(top, "IFeature7", "VariablesCount", False, False))
    out = []
    for i in range(count):
        v = com_iface.get(top, "IFeature7", "Variable", False, False, i)
        out.append((v.Name, float(v.Value), v.Note))
    return out


# --- картинка: API5 (в API7 экспорта растра документа нет) ------------------------------------------------------
class _Api5:
    """Вызовы API5 по номеру члена из библиотеки типов (поздняя привязка API5 не отдаёт эти методы по имени)."""

    def __init__(self):
        import pythoncom
        self._pc = pythoncom
        lib = pythoncom.LoadRegTypeLib(API5_TYPELIB, 1, 0, 0)
        self._infos = {lib.GetDocumentation(i)[0]: lib.GetTypeInfo(i) for i in range(lib.GetTypeInfoCount())}

    def query(self, obj, iface: str):
        ti = self._infos[iface]
        attr = ti.GetTypeAttr()
        ids = {ti.GetNames(ti.GetFuncDesc(i).memid)[0]: ti.GetFuncDesc(i).memid for i in range(attr.cFuncs)}
        return obj.QueryInterface(attr.iid, self._pc.IID_IDispatch), ids

    def call(self, pair, name: str, *args):
        disp, ids = pair
        return disp.Invoke(ids[name], 0, self._pc.DISPATCH_METHOD, True, *args)


def export_image(kompas, m3d_path: Path, target: Path, fmt: int = PNG, dpi: int = 150) -> None:
    """Сохранить изометрию детали в PNG или JPG, НЕ показывая окно: `ksDocument3D.Open(invisible=True)` и
    `SaveAsToRasterFormat`. Расширение имени файла формат не задаёт, его задаёт `format` параметра (иначе будет BMP).
    Скрытый документ виден в `Documents.Count`, пока открыт; обязательно вызывать `close()`. Если этот же файл уже открыт в
    КОМПАС (видимо или скрыто), `Open` возвращает False: сначала закройте документ.
    """
    from win32com.client import dynamic
    api = _Api5()
    kobj = api.query(kompas.api5._oleobj_, "KompasObject")
    doc = api.query(api.call(kobj, "Document3D"), "ksDocument3D")
    if not api.call(doc, "Open", str(m3d_path), True):
        raise RuntimeError("КОМПАС не открыл файл скрыто")
    try:
        params = api.call(doc, "RasterFormatParam")
        param = dynamic.Dispatch(params)
        param.format, param.colorBPP, param.extResolution, param.extScale = fmt, 24, dpi, 1.0
        if not api.call(doc, "SaveAsToRasterFormat", str(target), params):
            raise RuntimeError("КОМПАС не сохранил картинку")
    finally:
        api.call(doc, "close")


def main(argv: list[str]) -> int:
    ensure_utf8_output()
    what = argv[0] if argv else "all"
    if what not in ("tree", "bounds", "image", "all"):
        print(__doc__)
        return 2
    kompas = connect()
    print(f"КОМПАС {'.'.join(map(str, kompas.version))}")
    part = build_sample(kompas)
    try:
        top = part.top
        if what in ("tree", "all"):
            print("\nДерево построения:")
            for item in read_tree(top):
                print("  ", item)
        if what in ("bounds", "all"):
            print("\nГабарит тела (мм), ожидается (-10, -10, 0, 10, 10, 20):", read_bounds(top))
            top.AddVariable("D_outer", 20.0, "Наружный диаметр")
            print("Переменные детали:", read_variables(top))
        if what in ("image", "all"):
            with tempfile.TemporaryDirectory(prefix="mkga-probe-", ignore_cleanup_errors=True) as tmp:
                m3d = Path(tmp) / "sample.m3d"
                part.doc.SaveAs(str(m3d))                         # своя деталь во временной папке
                part.close()                                      # файл, открытый в КОМПАС, скрыто повторно не открыть (Open вернёт False)
                for name, fmt in (("png", PNG), ("jpg", JPG)):
                    target = Path(tmp) / f"sample.{name}"
                    export_image(kompas, m3d, target, fmt)
                    print(f"Картинка {name}: {target.stat().st_size} байт, заголовок {target.read_bytes()[:4]!r}")
    finally:
        part.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
