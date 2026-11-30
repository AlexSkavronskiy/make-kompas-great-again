"""Чтение сохранённой детали (`mkga.core.inspect3d`): структура сводки, порядок дерева, габарит, переменные,
свойства, закрытие документа и картинка (`mkga.core.api5`).

Настоящая геометрия и настоящий COM проверяются живыми тестами (tests/test_live_inspect.py); здесь КОМПАСа нет.
Две части: (1) заглушки документа, которые отвечают так же, как КОМПАС (проверяются и отказы: файл уже открыт,
чтение упало); (2) фейковый КОМПАС (`mkga.core.fake`): деталь строится слоем `model3d`, сохраняется, открывается
скрыто и читается — так проверяется вся цепочка без КОМПАСа.
"""

import json
import math
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from mkga.core.fake import make_fake_kompas
from mkga.core.inspect3d import read_bounds, read_tree, read_variables, render_image, summarize
from mkga.core.kompas import KompasError
from mkga.core.safe_io import BackupStore

_OLD_HOME: str | None = None
_HOME: Path | None = None


def setUpModule():
    """Своя служебная папка MKGA: `render_image` без сессии пишет историю, она не должна попасть в настоящую."""
    global _OLD_HOME, _HOME
    _OLD_HOME = os.environ.get("MKGA_HOME")
    _HOME = Path(tempfile.mkdtemp(prefix="mkga-inspect3d-"))
    os.environ["MKGA_HOME"] = str(_HOME)


def tearDownModule():
    if _OLD_HOME is None:
        os.environ.pop("MKGA_HOME", None)
    else:
        os.environ["MKGA_HOME"] = _OLD_HOME
    if _HOME is not None:
        shutil.rmtree(_HOME, ignore_errors=True)


# --- заглушки КОМПАСа (отвечают только то, что читает inspect3d) -------------------------------------
class Obj:
    """Простой объект с полями (элемент дерева, переменная, тело)."""

    def __init__(self, **fields):
        self.__dict__.update(fields)


class Collection:
    """Коллекция КОМПАСа: Count и Item(i)."""

    def __init__(self, items=()):
        self._items = list(items)

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, index: int):
        return self._items[index]


class Body:
    """Тело детали с габаритом через [out]-параметры (как IBody7.GetGabarit)."""

    def __init__(self, bbox):
        self.bbox = bbox
        self.calls = []

    def _call_with_outs_(self, name, *outs):
        self.calls.append(name)
        for out, value in zip(outs, self.bbox):
            out.value = value
        return True


class RefusingBody:
    """Тело, которое отказывается отдавать габарит (как КОМПАС при неудаче GetGabarit)."""

    def _call_with_outs_(self, name, *outs):
        return False


class Top:
    """Верхняя деталь (IPart7) с коллекциями модели и крючком com_iface (`_iface_`)."""

    def __init__(self, *, sketches=(), extrusions=(), rotateds=(), cuts=(), order=None,
                 bbox=(-10, -10, 0, 10, 10, 20), variables=(), bodies=None):
        self.Sketchs = Collection(sketches)
        self.Extrusions = Collection(extrusions)
        self.Rotateds = Collection(rotateds)
        self.Cuts = Collection(cuts)
        self._order = list(order) if order is not None else None
        self.body = Body(bbox) if bodies is None else bodies
        self.variables = list(variables)
        self.Name, self.Marking, self.Material, self.Density, self.Mass = "", "", "Сталь 10", 7.856, 0.0
        self.updated = 0

    def SubFeatures(self, *args):
        if self._order is None:
            raise RuntimeError("фейк: SubFeatures недоступен")
        return [Obj(Name=name) for name in self._order]

    def Update(self) -> bool:
        self.updated += 1
        return False                       # как на настоящем КОМПАСе: после успешного пересчёта бывает False

    def _iface_(self, iface: str, kind: str, member: str, args: tuple):
        if (iface, member) == ("IFeature7", "ResultBodies"):
            return self.body
        if (iface, member) == ("IFeature7", "VariablesCount"):
            return len(self.variables)
        if (iface, member) == ("IFeature7", "Variable"):
            return self.variables[args[-1]]
        raise NotImplementedError(f"фейк: {iface}.{member}")


class Doc:
    """Документ-деталь: свойства, XML свойств (раздел спецификации), закрытие."""

    def __init__(self, top: Top, path: str | Path = "", name: str = "Деталь.m3d"):
        self.TopPart = top
        self.Path = str(path)
        self.Name = name
        self.closed_with = None
        self._owner = None
        self.properties_xml = ('<?xml version="1.0"?>\n<infObject>\n\t<property id="SPCSection" value="25" '
                               'type="int">\n\t\t<property id="subSectionNumb" value="0" type="int" />\n'
                               '\t</property>\n</infObject>\n')

    def Close(self, close_options: int) -> bool:
        self.closed_with = close_options
        if self._owner is not None and self in self._owner:
            self._owner.remove(self)
        return True

    def _iface_(self, iface: str, kind: str, member: str, args: tuple):
        if (iface, member) == ("IPropertyKeeper", "Properties"):
            return self.properties_xml
        raise NotImplementedError(f"фейк: {iface}.{member}")


class PathlessDoc(Doc):
    """Документ без читаемого пути: `is_open` по путям его не найдёт, а `_open_owned` обязан узнать объект."""

    @property
    def Path(self):
        raise AttributeError("у этой версии КОМПАСа путь документа не читается")

    @Path.setter
    def Path(self, value):
        pass


class Documents:
    def __init__(self, docs=(), opener=None):
        self._docs = list(docs)
        self.opener = opener
        self.opened: list[str] = []
        for d in self._docs:
            d._owner = self._docs

    @property
    def Count(self) -> int:
        return len(self._docs)

    def Item(self, index: int):
        return self._docs[index]

    def Open(self, path: str, visible: bool = True, read_only: bool = False):
        self.opened.append(path)
        doc = self.opener(path) if self.opener else Doc(Top(), path)
        if doc not in self._docs:                  # уже открытый документ не добавляется вторым
            doc._owner = self._docs
            self._docs.append(doc)
        return doc


class App7:
    def __init__(self, documents: Documents, active=None):
        self.Documents = documents
        self.active = active

    @property
    def ActiveDocument(self):
        if self.active is not None:
            return self.active
        return self.Documents.Item(0) if self.Documents.Count else None


class Kompas5:
    """Минимальный `Kompas`: версия, api5 (для картинки) и API7 с документами."""

    def __init__(self, documents: Documents, version=(25, 0, 5, 0)):
        self.api5 = object()
        self.app7 = App7(documents)
        self.version = version


class TreeTests(unittest.TestCase):
    def test_order_kinds_and_parameters(self):
        sketch1 = Obj(Name="Эскиз:1", Plane=Obj(Name="Плоскость XOY"))
        sketch2 = Obj(Name="Эскиз:2", Plane=Obj(Name="Плоскость XOY"))
        ext = Obj(Name="Элемент выдавливания:1", Sketch=sketch1, Direction=0,
                  ExtrusionType=lambda normal: 0 if normal else 0,
                  Depth=lambda normal: 20.0 if normal else 0.0, OperationResult=1)
        cut = Obj(Name="Элемент выдавливания:2", Sketch=sketch2, Direction=0,
                  ExtrusionType=lambda normal: 0,
                  Depth=lambda normal: 0.0, OperationResult=2)
        top = Top(sketches=[sketch1, sketch2], extrusions=[ext, cut],
                  order=["Эскиз:1", "Элемент выдавливания:1", "Эскиз:2", "Элемент выдавливания:2"])

        tree = read_tree(top)

        self.assertEqual([item["kind"] for item in tree], ["sketch", "extrusion", "sketch", "extrusion"])
        self.assertEqual([item["name"] for item in tree],
                         ["Эскиз:1", "Элемент выдавливания:1", "Эскиз:2", "Элемент выдавливания:2"])
        self.assertEqual(tree[0]["plane"], "Плоскость XOY")
        self.assertEqual((tree[1]["direction"], tree[1]["depth_normal"], tree[1]["depth_reverse"],
                          tree[1]["result"]), (0, 20.0, 0.0, 1))
        self.assertEqual(tree[3]["result"], 2)                       # вырез: результат операции 2
        self.assertIs(tree[1]["sketch"], tree[0])                    # ссылка это сам элемент дерева
        self.assertIs(tree[3]["sketch"], tree[2])

    def test_rotated_is_read_by_its_own_collection(self):
        profile = Obj(Name="Эскиз:1", Plane=Obj(Name="Плоскость XOY"))
        rot = Obj(Name="Элемент вращения:1", Profile=profile, Axis=Obj(Name="Ось OY"),
                  Direction=0, Angle=lambda normal: 360.0, OperationResult=1)
        top = Top(sketches=[profile], rotateds=[rot], order=["Эскиз:1", "Элемент вращения:1"])

        tree = read_tree(top)

        self.assertEqual(tree[1]["kind"], "rotated")
        self.assertEqual((tree[1]["sketch"], tree[1]["axis"], tree[1]["angle"]), (tree[0], "Ось OY", 360.0))

    def test_unknown_feature_type_is_other(self):
        top = Top(order=["Эскиз:1", "Неизвестный элемент:1"])
        tree = read_tree(top)
        self.assertEqual(tree, [{"kind": "other", "name": "Эскиз:1"},
                                {"kind": "other", "name": "Неизвестный элемент:1"}])

    def test_without_subfeatures_collections_are_still_read(self):
        sketch = Obj(Name="Эскиз:1", Plane=Obj(Name="Плоскость YOZ"))
        top = Top(sketches=[sketch])                                  # SubFeatures недоступен
        self.assertEqual(read_tree(top), [{"kind": "sketch", "name": "Эскиз:1", "plane": "Плоскость YOZ"}])

    def test_elements_outside_subfeatures_are_not_lost(self):
        sketch = Obj(Name="Эскиз:1", Plane=Obj(Name="Плоскость XOY"))
        top = Top(sketches=[sketch], order=[])                        # порядок пуст
        self.assertEqual([item["name"] for item in read_tree(top)], ["Эскиз:1"])


class ComDispatch:
    """Объект COM как у pywin32 (CDispatch): есть `_oleobj_`, а вызов объекта это член по умолчанию, которого нет."""

    _oleobj_ = object()

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def __call__(self, *args):
        raise AttributeError("DISP_E_MEMBERNOTFOUND: у объекта нет члена по умолчанию")


class DefaultsTop(Top):
    """Деталь с объектами по умолчанию: `DefaultObject(номер)` отдаёт объект с `Reference`, как живой КОМПАС."""

    def DefaultObject(self, object_type):
        return ComDispatch(Name=f"Объект {object_type}", Reference=1000 + object_type)


class LiveLikeTreeTests(unittest.TestCase):
    """Регресс 01.12.2026 (живой v25): связи дерева пропадали, плоскость называлась по-русски, было «Начало координат»."""

    def test_com_object_properties_are_read_not_called(self):
        from mkga.core import constants as C

        plane = ComDispatch(Name="Плоскость XY", Reference=1000 + C.o3d_planeXOY)
        sketch = ComDispatch(Name="Эскиз:1", Plane=plane)
        ext = ComDispatch(Name="Элемент выдавливания:1", Sketch=sketch, Direction=0,
                          ExtrusionType=lambda normal: 0, Depth=lambda normal: 5.0 if normal else 0.0,
                          OperationResult=1)
        axis = ComDispatch(Name="Ось Y", Reference=1000 + C.o3d_axisOY)
        rot = ComDispatch(Name="Элемент вращения:1", Profile=sketch, Axis=axis, Direction=0,
                          Angle=lambda normal: 90.0, OperationResult=1)
        top = DefaultsTop(sketches=[sketch], extrusions=[ext], rotateds=[rot],
                          order=["Эскиз:1", "Элемент выдавливания:1", "Элемент вращения:1"])

        tree = read_tree(top)

        self.assertEqual(tree[0]["plane"], "XOY")
        self.assertIs(tree[1]["sketch"], tree[0])
        self.assertEqual(tree[1]["depth_normal"], 5.0)
        self.assertIs(tree[2]["sketch"], tree[0])
        self.assertEqual(tree[2]["axis"], "OY")

    def test_own_plane_keeps_its_name(self):
        sketch = ComDispatch(Name="Эскиз:1", Plane=ComDispatch(Name="Смещённая плоскость:1", Reference=7))
        top = DefaultsTop(sketches=[sketch], order=["Эскиз:1"])
        self.assertEqual(read_tree(top)[0]["plane"], "Смещённая плоскость:1")

    def test_origin_is_not_a_tree_element(self):
        class OriginTop(Top):
            def SubFeatures(self, *args):
                return (Obj(Name="Начало координат", ModelObjectType=4), Obj(Name="Эскиз:1", ModelObjectType=5))

        sketch = Obj(Name="Эскиз:1", Plane=Obj(Name="Плоскость XOY"))
        self.assertEqual([item["name"] for item in read_tree(OriginTop(sketches=[sketch]))], ["Эскиз:1"])


class BoundsTests(unittest.TestCase):
    def test_gabarit_is_rounded_to_six_digits(self):
        top = Top(bbox=(-10.0000001, -10, 0, 10, 10, 20.0000004))
        self.assertEqual(read_bounds(top), (-10.0, -10.0, 0.0, 10.0, 10.0, 20.0))

    def test_gabarit_covers_all_bodies_of_a_multibody_part(self):
        first, second = Body((-1, -2, -3, 4, 5, 6)), Body((0, 0, 0, 6, 7, 1))
        top = Top(bodies=Collection([first, second]))
        # сводка это габарит всей детали: объединение тел, а не только первого
        self.assertEqual(read_bounds(top), (-1.0, -2.0, -3.0, 6.0, 7.0, 6.0))

    def test_refusal_becomes_a_clear_error(self):
        with self.assertRaises(KompasError) as cm:
            read_bounds(Top(bodies=RefusingBody()))
        self.assertIn("габарит", str(cm.exception))

    def test_no_bodies_is_an_error(self):
        with self.assertRaises(KompasError):
            read_bounds(Top(bodies=Collection([])))


class VariablesTests(unittest.TestCase):
    def test_name_value_note(self):
        top = Top(variables=[Obj(Name="D_outer", Value=20.0, Note="Наружный диаметр"),
                             Obj(Name="L", Value=20, Note="")])
        self.assertEqual(read_variables(top), [
            {"name": "D_outer", "value": 20.0, "note": "Наружный диаметр"},
            {"name": "L", "value": 20.0, "note": ""},
        ])

    def test_empty_part(self):
        self.assertEqual(read_variables(Top()), [])


class SummaryTests(unittest.TestCase):
    """Сводка: схема, порядок открытия/закрытия и отказы (файл уже открыт, файла нет)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.folder = Path(self._tmp.name)
        self.path = self.folder / "Втулка.m3d"
        self.path.write_bytes(b"FAKE-KOMPAS-DOCUMENT")             # «сохранённая деталь»
        sketch = Obj(Name="Эскиз:1", Plane=Obj(Name="Плоскость XOY"))
        ext = Obj(Name="Элемент выдавливания:1", Sketch=sketch, Direction=0,
                  ExtrusionType=lambda normal: 0, Depth=lambda normal: 20.0, OperationResult=1)
        self.top = Top(sketches=[sketch], extrusions=[ext], order=["Эскиз:1", "Элемент выдавливания:1"],
                       variables=[Obj(Name="D_outer", Value=20.0, Note="Наружный диаметр")])
        self.top.Mass = 49.36070377320305                       # цилиндр R10 x 20 из живой проверки
        self.top.Name, self.top.Marking = "Втулка", "СНАБ.000000.001"
        self.doc = Doc(self.top, self.path)
        self.documents = Documents([], opener=lambda path: self.doc)

    def tearDown(self):
        self._tmp.cleanup()

    def test_schema_1_and_all_fields(self):
        kompas = Kompas5(self.documents)
        summary = summarize(kompas, self.path)

        self.assertEqual(set(summary), {"schema", "file", "kompas_version", "mass_g", "volume_mm3", "bbox_mm",
                                        "props", "variables", "tree"})
        self.assertEqual(summary["schema"], 1)
        self.assertEqual(summary["file"], "Втулка.m3d")
        self.assertEqual(summary["kompas_version"], [25, 0, 5, 0])
        self.assertAlmostEqual(summary["mass_g"], 49.36070377320305)
        self.assertAlmostEqual(summary["volume_mm3"], 6283.185307179587, places=6)
        self.assertEqual(summary["bbox_mm"], [-10.0, -10.0, 0.0, 10.0, 10.0, 20.0])
        self.assertEqual(summary["props"], {"title": "Втулка", "marking": "СНАБ.000000.001",
                                            "material": "Сталь 10", "density_g_cm3": 7.856,
                                            "spec_section": 25})
        self.assertEqual(summary["variables"], [{"name": "D_outer", "value": 20.0, "note": "Наружный диаметр"}])
        self.assertEqual([item["kind"] for item in summary["tree"]], ["sketch", "extrusion"])
        self.assertIsInstance(json.dumps(summary, ensure_ascii=False), str)   # сводка сериализуется в JSON

    def test_document_is_opened_hidden_read_only_and_closed(self):
        kompas = Kompas5(self.documents)
        before = self.documents.Count
        self.documents.opened.clear()

        summarize(kompas, self.path)

        # скрыто и только для чтения: Documents.Open(путь, False, True)
        self.assertEqual(self.documents.opened, [str(self.path.resolve())])
        self.assertEqual(self.doc.closed_with, 0)                            # kdDoNotSaveChanges (без сохранения)
        self.assertEqual(self.documents.Count, before)

    def test_document_is_closed_even_when_reading_fails(self):
        def broken(path):
            self.doc.TopPart = Top(bodies=RefusingBody())   # габарит не читается: сводка падает
            return self.doc
        self.documents.opener = broken
        kompas = Kompas5(self.documents)
        before = self.documents.Count

        with self.assertRaises(KompasError):
            summarize(kompas, self.path)

        self.assertEqual(self.doc.closed_with, 0)       # скрытый документ не оставлен открытым
        self.assertEqual(self.documents.Count, before)

    def test_refuses_a_document_that_is_already_open(self):
        already = Doc(Top(), self.path)
        documents = Documents([already])                # файл открыт «пользователем»
        kompas = Kompas5(documents)

        with self.assertRaises(KompasError) as cm:
            summarize(kompas, self.path)

        self.assertIn("открыт", str(cm.exception).lower())
        self.assertEqual(documents.opened, [])          # второй раз не открывали
        self.assertIsNone(already.closed_with)          # чужой документ не закрыт

    def test_missing_file_is_not_opened(self):
        kompas = Kompas5(self.documents)
        with self.assertRaises(KompasError) as cm:
            summarize(kompas, self.folder / "нет.m3d")
        self.assertIn("не найден", str(cm.exception))
        self.assertEqual(self.documents.opened, [])

    def test_refuses_when_open_returns_the_already_open_document(self):
        already = PathlessDoc(Top(), self.path)         # путь не читается: is_open его не найдёт
        documents = Documents([already], opener=lambda path: already)
        kompas = Kompas5(documents)

        with self.assertRaises(KompasError) as cm:
            summarize(kompas, self.path)

        self.assertIn("открыт", str(cm.exception).lower())
        self.assertEqual(documents.opened, [str(self.path.resolve())])
        self.assertIsNone(already.closed_with)          # чужой документ не закрыт
        self.assertEqual(documents.Count, 1)            # второй документ не появился

    def test_active_document_is_preserved(self):
        user_doc = Doc(Top(), self.folder / "Пользователь.m3d", "Пользователь.m3d")
        documents = Documents([user_doc], opener=lambda path: self.doc)
        app = App7(documents, active=user_doc)
        kompas = Kompas5(documents)
        kompas.app7 = app

        summarize(kompas, self.path)

        self.assertIs(app.ActiveDocument, user_doc)
        self.assertEqual(self.doc.closed_with, 0)

    def test_hidden_open_must_not_replace_the_active_document(self):
        user_doc = Doc(Top(), self.folder / "Пользователь.m3d", "Пользователь.m3d")
        documents = Documents([user_doc])
        app = App7(documents, active=user_doc)

        opened = []

        def opener(path):
            hidden = Doc(Top(), path)
            app.active = hidden                         # имитация: скрытое открытие сделало активным чужой
            opened.append(hidden)
            return hidden

        documents.opener = opener
        kompas = Kompas5(documents)
        kompas.app7 = app

        with self.assertRaises(KompasError) as cm:
            summarize(kompas, self.path)

        self.assertIn("активным", str(cm.exception))
        self.assertEqual(opened[0].closed_with, 0)      # скрытый документ всё равно закрыт
        self.assertIs(app.ActiveDocument, opened[0])    # и это честно видно в ошибке



# --- фейковый КОМПАС: вся цепочка без КОМПАСа ------------------------------------------------------
BBOX = [-10.0, -10.0, 0.0, 10.0, 10.0, 20.0]
VOLUME = math.pi * (10 ** 2 - 3 ** 2) * 20          # цилиндр R10 x 20 со сквозным отверстием R3


def build_sample(part) -> None:
    """Цилиндр R10 x 20 со сквозным отверстием R3 (как в исследовании A01 и живом тесте)."""
    with part.sketch("XOY") as sk:
        sk.circle(0, 0, 10)
    part.extrude(sk, 20)
    with part.sketch("XOY") as hole:
        hole.circle(0, 0, 3)
    part.cut_extrude(hole, direction="both")


class FakeInspectTests(unittest.TestCase):
    """Фейковый КОМПАС: сводка сохранённого файла и картинка без показа окна."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.folder = Path(self._tmp.name)
        self.k = make_fake_kompas(version=(25, 0, 5, 0))
        self.count = self.k.app7.Documents.Count
        self.store = BackupStore(self.folder / "backups", trash=lambda p: p.unlink())

    def tearDown(self):
        self._tmp.cleanup()

    def saved_sample(self, name: str = "образец.m3d", prepare=None):
        """Построить деталь, сохранить её в свою папку и закрыть документ (как это делает мод)."""
        from mkga.core.model3d import Part

        with Part.new(self.k) as part:
            build_sample(part)
            if prepare is not None:
                prepare(part)
            path = self.folder / name
            # Как в моде/живом тесте: только сессия отката и Part.save_as, без прямого doc.SaveAs.
            with self.store.begin("fake-inspect", "сохранить образец") as session:
                part.save_as(session, path)
        self.assertEqual(self.k.app7.Documents.Count, self.count)   # документ закрыт без сохранения
        self.assertTrue(path.is_file())
        return path

    def test_summary_of_a_saved_part(self):
        path = self.saved_sample()

        summary = summarize(self.k, path)

        self.assertEqual(summary["schema"], 1)
        self.assertEqual(summary["file"], "образец.m3d")
        self.assertEqual(summary["kompas_version"], [25, 0, 5, 0])
        self.assertAlmostEqual(summary["volume_mm3"], VOLUME, places=6)
        self.assertAlmostEqual(summary["mass_g"], VOLUME * 7.856 / 1000.0, places=6)
        for got, want in zip(summary["bbox_mm"], BBOX):
            self.assertAlmostEqual(got, want, places=6)
        self.assertEqual(summary["props"], {"title": "", "marking": "",
                                             "material": "Сталь 10 ГОСТ 1050-2013",
                                             "density_g_cm3": 7.856, "spec_section": None})
        self.assertEqual(summary["variables"], [])

    def test_tree_order_names_and_operation_results(self):
        summary = summarize(self.k, self.saved_sample())
        tree = summary["tree"]

        self.assertEqual([item["kind"] for item in tree], ["sketch", "extrusion", "sketch", "extrusion"])
        # имена как в КОМПАСе: префикс по виду элемента («Эскиз:N», «Элемент выдавливания:N»)
        self.assertEqual([item["name"].split(":")[0] for item in tree],
                         ["Эскиз", "Элемент выдавливания", "Эскиз", "Элемент выдавливания"])
        self.assertEqual(len({tree[0]["name"], tree[2]["name"]}), 2)        # у эскизов разные имена
        self.assertEqual(len({tree[1]["name"], tree[3]["name"]}), 2)
        self.assertEqual(tree[0]["plane"], "XOY")           # плоскость по умолчанию: имя как в рецепте
        self.assertEqual((tree[1]["result"], tree[3]["result"]), (1, 2))      # 1 тело, 2 вырез
        self.assertAlmostEqual(tree[1]["depth_normal"], 20.0)
        self.assertIs(tree[1]["sketch"], tree[0])           # ссылка это сам элемент дерева
        self.assertIs(tree[3]["sketch"], tree[2])

    def test_properties_variables_and_density(self):
        seen = {}

        def prepare(part):
            part.set_title("Втулка")
            part.set_properties(marking="СНАБ.000000.001", material="Сталь 45", density=7.85)
            part.set_spec_section(30)
            part.top.AddVariable("D_outer", 20.0, "Наружный диаметр")
            seen["doc"] = part.doc          # свойства документа проверяем на нём самом

        summary = summarize(self.k, self.saved_sample(prepare=prepare))

        # title/marking/material/density хранятся в детали (`top`) и переживают сохранение.
        # spec_section хранится в XML свойств ДОКУМЕНТА, а фейк `mkga.core.fake` переносит на диск только
        # построение детали (FakeDocument.SaveAs -> app.saved), поэтому после скрытого открытия файла
        # свойство неизвестно. Разбор XML с номером раздела проверяет SummaryTests, запись и чтение свойства
        # в сохранённом файле на живом КОМПАСе — tests/test_live_components.py (test_spec_section_property...).
        self.assertEqual(summary["props"], {"title": "Втулка", "marking": "СНАБ.000000.001",
                                             "material": "Сталь 45", "density_g_cm3": 7.85,
                                             "spec_section": None})
        self.assertEqual(summary["variables"], [{"name": "D_outer", "value": 20.0,
                                                 "note": "Наружный диаметр"}])
        self.assertAlmostEqual(summary["volume_mm3"], VOLUME, places=6)     # объём от плотности не зависит
        self.assertAlmostEqual(summary["mass_g"], VOLUME * 7.85 / 1000.0, places=6)
        # set_spec_section на фейке действительно записал объект спецификации и свойство SPCSection
        self.assertEqual(seen["doc"].spec_sections, [30])
        self.assertIn('id="SPCSection" value="30"', seen["doc"].properties_xml)

    def test_summarize_leaves_no_hidden_document(self):
        path = self.saved_sample()
        summarize(self.k, path)
        self.assertEqual(self.k.app7.Documents.Count, self.count)

    def test_summary_of_a_multibody_part_takes_gabarit_over_all_bodies(self):
        def prepare(part):
            part.top.fake_bodies_mm = [(-10.0, -10.0, 0.0, 10.0, 10.0, 10.0),
                                       (0.0, 0.0, 10.0, 5.0, 5.0, 30.0)]
            part.top.fake_volume_mm3 = 1500.0             # масса/объём КОМПАСа тоже по всей детали

        summary = summarize(self.k, self.saved_sample(prepare=prepare))

        self.assertEqual(summary["bbox_mm"], [-10.0, -10.0, 0.0, 10.0, 10.0, 30.0])
        self.assertAlmostEqual(summary["volume_mm3"], 1500.0)
        self.assertEqual(self.k.app7.Documents.Count, self.count)

    def test_fake_open_returns_the_already_open_document(self):
        path = self.saved_sample()
        doc = self.k.app7.Documents.Open(str(path), False, True)
        try:
            again = self.k.app7.Documents.Open(str(path), False, True)
            self.assertIs(again, doc)                     # как API7: второй документ не создаётся
            self.assertEqual(self.k.app7.Documents.Count, self.count + 1)
        finally:
            doc.Close(0)


    def test_summarize_refuses_a_document_that_is_already_open(self):
        path = self.saved_sample()
        doc = self.k.app7.Documents.Open(str(path), False, True)     # «пользователь открыл деталь»
        try:
            with self.assertRaises(KompasError) as cm:
                summarize(self.k, path)
            self.assertIn("открыт", str(cm.exception).lower())
            self.assertIsNone(doc.closed_with)                      # чужой документ не закрыт
        finally:
            doc.Close(0)                                            # свой документ закрываем сами

    def test_render_image_writes_a_real_format_and_closes_the_hidden_document(self):
        path = self.saved_sample()
        png = self.folder / "вид.png"

        render_image(self.k, path, png, fmt="png", dpi=300)

        self.assertTrue(png.is_file())
        self.assertEqual(png.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")   # формат задаёт параметр, а не имя файла
        self.assertEqual(self.k.api5.params[-1], {"format": 3, "colorBPP": 24,
                                                  "extResolution": 300, "extScale": 1.0})
        self.assertEqual(self.k.api5.closed, 1)                       # скрытый документ закрыт
        self.assertEqual(self.k.app7.Documents.Count, self.count)     # и в списке документов его нет

    def test_render_image_jpg(self):
        path = self.saved_sample()
        jpg = self.folder / "вид.jpg"
        render_image(self.k, path, jpg, fmt="jpg")
        self.assertEqual(jpg.read_bytes()[:2], b"\xff\xd8")            # JPEG: SOI
        self.assertEqual(self.k.api5.params[-1]["format"], 2)

    def test_render_image_refuses_a_document_that_is_already_open(self):
        path = self.saved_sample()
        doc = self.k.app7.Documents.Open(str(path), False, True)
        try:
            target = self.folder / "вид.png"
            with self.assertRaises(KompasError) as cm:
                render_image(self.k, path, target)
            self.assertIn("открыт", str(cm.exception).lower())
            self.assertFalse(target.exists())
            self.assertEqual(self.k.api5.closed, 0)                 # чужой документ не закрывали
        finally:
            doc.Close(0)

    def test_render_image_unknown_format_and_dpi_are_rejected_before_kompas(self):
        path = self.saved_sample()
        for kwargs in ({"fmt": "tiff"}, {"dpi": 5}, {"dpi": 5000}):
            with self.assertRaises(KompasError):
                render_image(self.k, path, self.folder / "вид.png", **kwargs)
        self.assertEqual(self.k.api5.opened, [])                    # КОМПАС даже не начинали


if __name__ == "__main__":
    unittest.main()
