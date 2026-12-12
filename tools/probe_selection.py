"""Читает выделение активного документа КОМПАС без изменений модели."""

import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "mods" / "components")]

from mkga.console import ensure_utf8_output  # noqa: E402
from mkga.core import selection  # noqa: E402
from mkga.core.kompas import connect  # noqa: E402


def main() -> None:
    ensure_utf8_output()
    kompas = connect()
    doc = kompas.app7.ActiveDocument
    print(f"КОМПАС: {kompas.version}")
    if doc is None:
        print("Активного документа нет")
        return
    print(f"DocumentType: {doc.DocumentType}")
    top = getattr(doc, "TopPart", None)
    try:
        objects = selection.selected_raw(doc)
    except Exception:
        traceback.print_exc()
        return
    print(f"Выделено объектов: {len(objects)}", flush=True)
    for index, obj in enumerate(objects, 1):
        try:
            print(f"{index}. ModelObjectType={getattr(obj, 'ModelObjectType', None)}, "
                  f"Type={getattr(obj, 'Type', None)}, Part={getattr(obj, 'Part', None) is not None}", flush=True)
            info = selection.describe(obj, top)
            if "component" in info:
                info["component"] = True  # не выводим имя и путь пользовательского компонента
            print(info, flush=True)
        except Exception:
            traceback.print_exc()
    if top is not None:
        from mkga_components.ui import ComponentsWindow

        try:
            print("Статус окна:", ComponentsWindow._describe_selection(None, kompas))
        except Exception:
            traceback.print_exc()


if __name__ == "__main__":
    main()
