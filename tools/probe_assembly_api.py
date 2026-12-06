"""Исследование API сборок КОМПАС для ИИ-агента (задача A16). НИЧЕГО ИЗ ЭТОГО ЕЩЁ НЕ ПРОВЕРЕНО НА ЖИВОМ КОМПАС.

Скрипт написан без КОМПАС (06.12.2026) по справке SDK КОМПАС (API7: IParts7.AddFromFile, IPart7.Placement,
IPlacement3D.SetOrigin/SetVector/GetOrigin/GetVector, IPart7.UpdatePlacement, IPart7.Fixed, IPart7.MateConstraints,
IMateConstraints3D.Add(MateConstraintType), IMateConstraint3D.BaseObject1/BaseObject2/ParamValue) и по уже
проверенному в проекте (`Documents.Add(ksDocumentAssembly, False)` и `TopPart.Parts.AddFromFile(путь, True, False)`
в tests/test_live_components.py, чтение `Parts.Count`/`Parts.Part(i).FileName` в mkga/core/api5.py). Его запускает
владелец на живом КОМПАС v25, результат переносится в docs/MODEL3D.md (раздел «Сборки») и в
`mkga.core.assembly.VERIFIED_OPS`.

Нужен ЗАПУЩЕННЫЙ КОМПАС. Скрипт создаёт СВОИ детали и сборки во временной папке (запись через сессию отката во
временном хранилище), документы создаёт скрытыми и закрывает без сохранения; ваши документы не затрагиваются.

    python tools/probe_assembly_api.py constants   # перечисление MateConstraintType и интерфейсы (КОМПАС можно не запускать)
    python tools/probe_assembly_api.py insert      # новая сборка, вставка двух деталей, состав, фиксация по умолчанию
    python tools/probe_assembly_api.py placement   # положение: SetOrigin, SetVector, UpdatePlacement, чтение обратно, масса, габарит
    python tools/probe_assembly_api.py mates       # сопряжения: совпадение, соосность, расстояние; сдвигают ли они компонент
    python tools/probe_assembly_api.py subassembly # сборка в сборке
    python tools/probe_assembly_api.py save        # сохранение .a3d, скрытое открытие, сводка, картинка
    python tools/probe_assembly_api.py executor    # исполнитель mkga.core.assembly на образце «плита + 4 винта + 4 шайбы»
    python tools/probe_assembly_api.py all         # всё подряд (по умолчанию)

Каждый шаг печатает «ОК» или «ОШИБКА» с текстом и идёт дальше: так один запуск показывает всё, что работает.
"""

from __future__ import annotations

import contextlib
import math
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mkga.console import ensure_utf8_output  # noqa: E402
from mkga.core import assembly, com_iface  # noqa: E402
from mkga.core import constants as C  # noqa: E402
from mkga.core.inspect3d import read_bounds  # noqa: E402
from mkga.core.model3d import Part  # noqa: E402
from mkga.core.safe_io import BackupStore  # noqa: E402

MODES = ("constants", "insert", "placement", "mates", "subassembly", "save", "executor", "all")
INTERFACES = ("IParts7", "IPart7", "IPlacement3D", "IMateConstraints3D", "IMateConstraint3D")
RESULTS: list[tuple[str, str, str]] = []      # (шаг, ОК/ОШИБКА, подробности)


def step(name: str):
    """Декоратор шага: печать результата, ошибка не останавливает следующие шаги."""
    def wrap(func):
        def run(*args, **kwargs):
            print(f"\n=== {name} ===")
            try:
                detail = func(*args, **kwargs) or ""
            except Exception as e:     # noqa: BLE001 - исследование: записать и идти дальше
                traceback.print_exc()
                RESULTS.append((name, "ОШИБКА", f"{type(e).__name__}: {e}"))
                return None
            RESULTS.append((name, "ОК", str(detail)))
            print("ОК", detail)
            return detail
        return run
    return wrap


# --- образцы -------------------------------------------------------------------------------------------

def sample_parts(kompas, folder: Path) -> tuple[Path, Path]:
    """Цилиндр R10 x 20 (ось Z, z 0..20) и брусок 40 x 30 x 10 (z 0..10) в новой папке, через сессию отката."""
    store = BackupStore(folder / "backups", trash=lambda p: p.unlink())
    paths = folder / "cyl.m3d", folder / "box.m3d"
    with store.begin("probe-assembly", "образцы") as session:
        with Part.new(kompas) as part:
            with part.sketch("XOY") as sk:
                sk.circle(0, 0, 10)
            part.extrude(sk, 20)
            part.verify_volume(math.pi * 100 * 20)
            part.save_as(session, paths[0])
        with Part.new(kompas) as part:
            with part.sketch("XOY") as sk:
                sk.rect(-20, -15, 40, 30)
            part.extrude(sk, 10)
            part.verify_volume(40 * 30 * 10)
            part.save_as(session, paths[1])
    return paths


@contextlib.contextmanager
def new_assembly(kompas):
    doc = kompas.new_document(C.ksDocumentAssembly, False)
    try:
        yield doc
    finally:
        kompas.close_document(doc)


def origin_of(component) -> tuple[float, ...]:
    outs = com_iface.out_doubles(3)
    com_iface.invoke_with_outs(component.Placement, "GetOrigin", *outs)
    return tuple(round(float(o.value), 6) for o in outs)


def vector_of(component, axis: int) -> tuple[float, ...]:
    outs = com_iface.out_doubles(3)
    com_iface.invoke_with_outs(component.Placement, "GetVector", axis, *outs)
    return tuple(round(float(o.value), 6) for o in outs)


# --- шаги ----------------------------------------------------------------------------------------------

@step("constants: перечисление MateConstraintType и интерфейсы")
def probe_constants():
    from mkga.core import typelib
    from mkga.core.kompas import API7_TYPELIB
    found = {}
    for guid in (typelib.CONSTANTS3D_TYPELIB, API7_TYPELIB):
        try:
            enums = typelib.read_enums(guid)
        except Exception as e:     # noqa: BLE001 - нет Windows, pywin32 или КОМПАС
            print("библиотека типов", guid, "не читается:", e)
            continue
        for enum, members in enums.items():
            if "Mate" in enum or any(name.startswith("mc_") for name in members):
                found[enum] = members
    if not found:
        raise RuntimeError("перечисление сопряжений не найдено (нужны Windows, pywin32 и установленный КОМПАС)")
    for enum, members in found.items():
        print(enum, members)
    for name in assembly.MATES.values():
        print(f"  константа рецепта {name[2]}: {'есть' if any(name[2] in m for m in found.values()) else 'НЕТ'}")
    for iface in INTERFACES:
        with contextlib.suppress(Exception):
            print()
            for line in typelib.describe_interface(iface):
                print("  ", line)
    return f"перечислений с сопряжениями: {len(found)}"


@step("insert: новая сборка и вставка из файла")
def probe_insert(kompas, folder: Path):
    cyl, box = sample_parts(kompas, folder / "insert")
    with new_assembly(kompas) as doc:
        top = doc.TopPart
        first = top.Parts.AddFromFile(str(cyl), True, False)
        second = top.Parts.AddFromFile(str(box), True, False)
        print("AddFromFile вернул:", type(first).__name__, type(second).__name__)
        print("Parts.Count:", top.Parts.Count)
        for i in range(top.Parts.Count):
            c = top.Parts.Part(i)
            print(f"  {i}: Name={c.Name!r} FileName={c.FileName!r} Fixed={c.Fixed!r}")
        print("Масса сборки (г):", top.Mass, "сумма ожидается", math.pi * 100 * 20 * 7.856e-3 + 12000 * 7.856e-3)
        return f"компонентов {top.Parts.Count}; фиксация первого {top.Parts.Part(0).Fixed}, второго {top.Parts.Part(1).Fixed}"


@step("placement: SetOrigin, SetVector, UpdatePlacement, чтение обратно")
def probe_placement(kompas, folder: Path):
    cyl, box = sample_parts(kompas, folder / "placement")
    with new_assembly(kompas) as doc:
        top = doc.TopPart
        top.Parts.AddFromFile(str(box), True, False)
        comp = top.Parts.AddFromFile(str(cyl), True, False)
        print("начало до:", origin_of(comp))
        matrix = assembly.rotation_matrix([{"axis": "OX", "angle": 90}])
        placement = comp.Placement
        print("SetOrigin:", placement.SetOrigin(10.0, 20.0, 30.0))
        for axis, index in ((C.o3d_axisOX, 0), (C.o3d_axisOY, 1), (C.o3d_axisOZ, 2)):
            print("SetVector", axis, ":", placement.SetVector(axis, *(matrix[r][index] for r in range(3))))
        print("начало ДО UpdatePlacement (новый объект Placement):", origin_of(comp))
        print("UpdatePlacement:", comp.UpdatePlacement(True), "(на v25 06.12.2026 всегда False)")
        got = origin_of(comp)
        print("начало после:", got, "ожидается (10, 20, 30)")
        want = [tuple(matrix[r][i] for r in range(3)) for i in range(3)]
        print("оси X, Y, Z:", [vector_of(comp, a) for a in (C.o3d_axisOX, C.o3d_axisOY, C.o3d_axisOZ)],
              "ожидается", want)
        # Какой порядок SetVector даёт нужные оси (исполнитель пробует их так же: assembly.PLACEMENT_ORDERS)
        for order in assembly.PLACEMENT_ORDERS:
            p = comp.Placement
            p.SetOrigin(10.0, 20.0, 30.0)
            for index in order:
                p.SetVector((C.o3d_axisOX, C.o3d_axisOY, C.o3d_axisOZ)[index], *(matrix[r][index] for r in range(3)))
            comp.UpdatePlacement(True)
            axes = [vector_of(comp, a) for a in (C.o3d_axisOX, C.o3d_axisOY, C.o3d_axisOZ)]
            ok = all(abs(axes[i][r] - want[i][r]) < 1e-6 for i in range(3) for r in range(3))
            print("  порядок", "".join("XYZ"[i] for i in order), "->", axes, "ОК" if ok else "не то")
        with contextlib.suppress(Exception):
            print("RebuildModel:", top.RebuildModel(True))
        top.Update()
        print("Масса сборки:", top.Mass)
        expected = assembly._union([assembly.transform_bbox((-20, -15, 0, 20, 15, 10), (0, 0, 0), assembly.IDENTITY),
                                    assembly.transform_bbox((-10, -10, 0, 10, 10, 20), (10, 20, 30), matrix)])
        try:
            print("Габарит сборки read_bounds:", read_bounds(top), "расчёт:", expected)
        except Exception as e:     # noqa: BLE001
            print("Габарит сборки через ResultBodies НЕ читается:", e, "расчёт:", expected)
        for i in range(int(top.Parts.Count)):
            try:
                print(f"  тела вставки {i} (ResultBodies, своя система?):", read_bounds(top.Parts.Part(i)))
            except Exception as e:     # noqa: BLE001
                print(f"  тела вставки {i} НЕ читаются:", e)
        try:
            print("Габарит по компонентам (assembly_bounds):", assembly.assembly_bounds(top), "расчёт:", expected)
        except Exception as e:     # noqa: BLE001
            print("Габарит по компонентам НЕ получен:", e)
        print("Fixed = True:")
        comp.Fixed = True
        print("  Fixed теперь:", comp.Fixed)
        return f"начало {got}"


@step("mates: совпадение, соосность, расстояние")
def probe_mates(kompas, folder: Path):
    cyl, box = sample_parts(kompas, folder / "mates")
    consts = {}
    for kind, (_geometry, _value, name) in assembly.MATES.items():
        try:
            consts[kind] = assembly._mate_constant(kompas, name)
        except Exception as e:     # noqa: BLE001
            print("нет константы", name, e)
    print("константы:", consts)
    with new_assembly(kompas) as doc:
        top = doc.TopPart
        base = top.Parts.AddFromFile(str(box), True, False)
        base.Fixed = True
        comp = top.Parts.AddFromFile(str(cyl), True, False)
        print("сопряжения до:", top.MateConstraints.Count)
        mate = top.MateConstraints.Add(consts["coaxial"])
        mate.BaseObject1 = comp.DefaultObject(C.o3d_axisOZ)
        mate.BaseObject2 = base.DefaultObject(C.o3d_axisOZ)
        print("соосность Update:", mate.Update())
        mate = top.MateConstraints.Add(consts["distance"])
        mate.BaseObject1 = comp.DefaultObject(C.o3d_planeXOY)
        mate.BaseObject2 = base.DefaultObject(C.o3d_planeXOY)
        mate.ParamValue = 10.0
        print("расстояние 10 Update:", mate.Update())
        with contextlib.suppress(Exception):
            top.RebuildModel(True)
        print("начало цилиндра после сопряжений:", origin_of(comp), "(ожидается z = 10 или -10)")
        print("сопряжений:", top.MateConstraints.Count)
        return f"сопряжений {top.MateConstraints.Count}, начало {origin_of(comp)}"


@step("subassembly: сборка в сборке")
def probe_subassembly(kompas, folder: Path):
    work = folder / "sub"
    cyl, box = sample_parts(kompas, work)
    store = BackupStore(work / "backups2", trash=lambda p: p.unlink())
    sub = work / "sub.a3d"
    with store.begin("probe-assembly", "подсборка") as session:
        with new_assembly(kompas) as doc:
            doc.TopPart.Parts.AddFromFile(str(cyl), True, False)
            doc.TopPart.Parts.AddFromFile(str(box), True, False)
            kompas.save_as(session, doc, sub)
    with new_assembly(kompas) as doc:
        comp = doc.TopPart.Parts.AddFromFile(str(sub), True, False)
        print("подсборка вставлена:", comp is not None, "её компонентов:", comp.Parts.Count)
        print("масса верхней сборки:", doc.TopPart.Mass)
        return f"компонентов в подсборке {comp.Parts.Count}"


@step("save: сохранение .a3d, сводка и картинка")
def probe_save(kompas, folder: Path):
    from mkga.core.inspect3d import render_image
    work = folder / "save"
    cyl, box = sample_parts(kompas, work)
    store = BackupStore(work / "backups2", trash=lambda p: p.unlink())
    path = work / "asm.a3d"
    with store.begin("probe-assembly", "сборка") as session:
        with new_assembly(kompas) as doc:
            doc.TopPart.Parts.AddFromFile(str(cyl), True, False)
            doc.TopPart.Parts.AddFromFile(str(box), True, False)
            kompas.save_as(session, doc, path)
        summary = assembly.summarize_assembly(kompas, path)
        print("сводка:", summary)
        image = render_image(kompas, path, work / "asm.png", fmt="png", session=session)
        print("картинка:", image, Path(image).stat().st_size, "байт")
    return f"компонентов {summary['component_count']}, масса {summary['mass_g']}"


@step("executor: mkga.core.assembly на образце «плита + 4 винта + 4 шайбы»")
def probe_executor(kompas, folder: Path):
    from mkga.mcp.assembly_tools import CatalogStandards
    data = assembly.parse((ROOT / "docs" / "recipes" / "assemblies" / "plate-screws.mkga.json").read_text("utf-8"))
    work = folder / "executor"
    work.mkdir()
    store = BackupStore(work / "backups", trash=lambda p: p.unlink())
    with store.begin("probe-assembly", "образец сборки") as session:
        result = assembly.build(data, kompas, work, session, "Плита", standards=CatalogStandards(),
                                allow_unverified=True)
    print("файлы:", [p.name for p in result.files])
    print("сверено:", result.checks)
    print("предупреждения:", result.warnings)
    return f"масса {result.mass_g:.6g} г (сумма {result.expected_mass_g:.6g}), габарит {result.bbox_mm}"


def main(argv: list[str]) -> int:
    ensure_utf8_output()
    mode = argv[0] if argv else "all"
    if mode not in MODES:
        print(__doc__)
        return 2
    if mode in ("constants", "all"):
        probe_constants()
    if mode != "constants":
        from mkga.core.kompas import com_thread, connect
        with com_thread():
            kompas = connect()
            print("КОМПАС", ".".join(map(str, kompas.version)))
            before = kompas.app7.Documents.Count
            # ignore_cleanup_errors: КОМПАС может ещё держать файлы сборки (на v25 PermissionError при выходе)
            with tempfile.TemporaryDirectory(prefix="mkga-probe-asm-", ignore_cleanup_errors=True) as tmp:
                folder = Path(tmp)
                for name, func in (("insert", probe_insert), ("placement", probe_placement), ("mates", probe_mates),
                                   ("subassembly", probe_subassembly), ("save", probe_save),
                                   ("executor", probe_executor)):
                    if mode in (name, "all"):
                        func(kompas, folder)
            print("\nДокументов до и после:", before, kompas.app7.Documents.Count)
    print("\nИтог (перенесите в docs/MODEL3D.md, раздел «Сборки», и в mkga.core.assembly.VERIFIED_OPS):")
    for name, status, detail in RESULTS:
        print(f"  {status:7} {name}: {detail}")
    return 0 if all(status == "ОК" for _n, status, _d in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
