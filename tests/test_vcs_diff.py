"""Различия версий (A07): сводки, рецепты и картинки версий на фейковом КОМПАСе.

КОМПАСа нет: сводки берутся из `mkga.core.inspect3d.summarize` по деталям, построенным на фейке
(`mkga.core.fake`), и из словарей той же схемы. Настоящая геометрия и настоящий COM проверяются живым
тестом (`tests/test_live_inspect.py`); здесь проверяется только сравнение и порядок текста.
"""

import json
import tempfile
import unittest
from pathlib import Path

from mkga.core.fake import make_fake_kompas
from mkga.core.inspect3d import summarize
from mkga.core.kompas import KompasError
from mkga.core.model3d import Part
from mkga.core.safe_io import BackupStore
from mkga.vcs.diff import (ADDED, CHANGED, NUMERIC_TOLERANCE, REMOVED, Change, diff_recipes,
                           diff_summaries, format_changes, render_versions)

ROOT = Path(__file__).resolve().parent.parent
RECIPES = ROOT / "docs" / "recipes"


# --- сводки схемы `schema: 1` (как у inspect3d) ------------------------------------------------------
def sketch(name="Эскиз:1", plane="Плоскость XOY") -> dict:
    return {"kind": "sketch", "name": name, "plane": plane}


def extrusion(depth=20.0, result=1, ref=None) -> dict:
    return {"kind": "extrusion", "name": "Элемент выдавливания:1", "sketch": ref or sketch(),
            "direction": 0, "end_type": 0, "depth_normal": depth, "depth_reverse": 0.0, "result": result}


def summary(*, file="Втулка.m3d", mass_g=49.3607, volume_mm3=6283.185307, bbox=(-10, -10, 0, 10, 10, 20),
            props=None, variables=(), tree=None) -> dict:
    """Сводка той же формы, что `inspect3d._read_summary`: только нужные тесту поля."""
    return {
        "schema": 1,
        "file": file,
        "kompas_version": [25, 0, 5, 0],
        "mass_g": mass_g,
        "volume_mm3": volume_mm3,
        "bbox_mm": list(bbox),
        "props": {"title": "Втулка", "marking": "", "material": "Сталь 45", "density_g_cm3": 7.85,
                  "spec_section": None} if props is None else props,
        "variables": list(variables),
        "tree": [sketch(), extrusion()] if tree is None else list(tree),
    }


def fields(changes) -> list[str]:
    return [change.field for change in changes]


def texts(changes) -> str:
    return "\n".join(change.text for change in changes)


class SummaryDiffTestCase(unittest.TestCase):
    """Различия сводок: что именно считается изменением и как оно называется."""

    def test_identical_summaries_have_no_changes(self):
        base = summary()
        self.assertEqual(diff_summaries(base, summary()), [])
        self.assertEqual(format_changes([]), "Различий нет.")

    def test_diameter_change_shows_volume_bbox_and_tree_param(self):
        # Диаметр 20 -> 24 это объём, габарит и радиус в дереве (в сводке inspect3d радиус это глубина
        # выдавливания, поэтому меняем и её; ручной элемент с параметром `radius` проверяется ниже).
        before = summary()
        after = summary(mass_g=71.0794, volume_mm3=9047.786842, bbox=(-12, -12, 0, 12, 12, 25),
                        tree=[sketch(), extrusion(depth=25.0)])
        changes = diff_summaries(before, after)
        self.assertEqual(fields(changes), ["mass_g", "volume_mm3", "bbox_mm",
                                           'tree["Элемент выдавливания:1"].depth_normal'])
        self.assertTrue(all(change.kind == CHANGED for change in changes))
        text = texts(changes)
        self.assertIn("объём: 6283.185307 мм³ → 9047.786842 мм³", text)
        self.assertIn("габарит: 20 × 20 × 20 мм", text)
        self.assertIn("24 × 24 × 25 мм", text)
        self.assertIn("глубина 20 → 25", text)

    def test_tree_item_with_radius_param(self):
        def with_thread(radius):
            return summary(tree=[sketch(), extrusion(),
                                 {"kind": "thread", "name": "Условное изображение резьбы:1",
                                  "radius": radius, "length": 20.0}])

        changes = diff_summaries(with_thread(10.0), with_thread(11.0))
        self.assertEqual(fields(changes),
                         ['tree["Условное изображение резьбы:1"].radius'])
        self.assertEqual(changes[0].before, 10.0)
        self.assertEqual(changes[0].after, 11.0)
        self.assertIn("радиус 10 → 11", changes[0].text)

    def test_numbers_use_tolerance_both_absolute_and_relative(self):
        base = summary()
        # 1e-7 (абсолютный допуск) и 5e-4 при объёме 6283 (относительный допуск 6.3e-3) не различие.
        near = summary(volume_mm3=6283.185307 + 1e-7,
                       bbox=(-10, -10, 0, 10.0000001, 10, 20))
        self.assertEqual(diff_summaries(base, near), [])
        # А это уже различие (больше допуска и по объёму, и по габариту).
        far = summary(volume_mm3=6283.185307 + 1e-2, bbox=(-10, -10, 0, 10.001, 10, 20))
        self.assertEqual(fields(diff_summaries(base, far)), ["volume_mm3", "bbox_mm"])
        self.assertLess(NUMERIC_TOLERANCE, 1e-2)

    def test_props_and_variables(self):
        before = summary(props={"title": "Втулка", "marking": "", "material": "Сталь 45",
                                "density_g_cm3": 7.85, "spec_section": None},
                         variables=[{"name": "D", "value": 20, "note": "диаметр"},
                                    {"name": "L", "value": 20, "note": ""}])
        after = summary(props={"title": "Втулка 20x6x20", "marking": "МКГА.001",
                               "material": "Сталь 10", "density_g_cm3": 7.856, "spec_section": 25},
                        variables=[{"name": "D", "value": 22, "note": "наружный диаметр"},
                                   {"name": "S", "value": 3, "note": ""}])
        changes = diff_summaries(before, after)
        self.assertEqual(fields(changes), ["props.density_g_cm3", "props.marking", "props.material",
                                           "props.spec_section", "props.title",
                                           "variables.D", "variables.D.note",
                                           "variables.L", "variables.S"])
        kinds = {change.field: change.kind for change in changes}
        self.assertEqual((kinds["variables.L"], kinds["variables.S"]), (REMOVED, ADDED))
        self.assertEqual(changes[0].text,
                         "свойство «плотность»: 7.85 г/см³ → 7.856 г/см³")
        text = texts(changes)
        self.assertIn("свойство «материал»: «Сталь 45» → «Сталь 10»", text)
        self.assertIn("свойство «раздел спецификации»: — → 25", text)
        self.assertIn("переменная D: 20 → 22", text)
        self.assertIn("примечание переменной D: «диаметр» → «наружный диаметр»", text)
        self.assertIn("удалена переменная L (была 20)", text)
        self.assertIn("добавлена переменная S = 3", text)

    def test_tree_added_and_removed_items(self):
        cut = {"kind": "cut", "name": "Вырез:1", "result": 2}
        before = summary(tree=[sketch(), extrusion(), cut])
        after = summary(tree=[sketch(), extrusion(depth=30.0),
                              {"kind": "fillet", "name": "Скругление:1", "result": 1}])
        changes = diff_summaries(before, after)
        self.assertEqual(fields(changes),
                         ['tree["Элемент выдавливания:1"].depth_normal',
                          'tree["Скругление:1"]', 'tree["Вырез:1"]'])
        # Порядок: сначала дерево «стало», затем удалённые элементы (так читается как в дереве после правки).
        self.assertEqual([change.kind for change in changes], [CHANGED, ADDED, REMOVED])
        self.assertIn("добавлен элемент «Скругление:1» (скругление)", changes[1].text)
        self.assertIn("удалён элемент «Вырез:1» (вырез)", changes[2].text)

    def test_tree_matched_by_name_not_by_position(self):
        # Тот же набор элементов в другом порядке: это НЕ изменение.
        first = summary(tree=[sketch(), extrusion()])
        second = summary(tree=[extrusion(), sketch()])
        self.assertEqual(diff_summaries(first, second), [])
        # Переименование элемента это добавление и удаление, а не «изменился элемент»; ссылка операции на
        # переименованный эскиз видна отдельной строкой.
        renamed = summary(tree=[sketch("Эскиз:2"), extrusion(ref=sketch("Эскиз:2"))])
        changes = diff_summaries(first, renamed)
        self.assertEqual([change.kind for change in changes], [ADDED, CHANGED, REMOVED])
        self.assertEqual(fields(changes), ['tree["Эскиз:2"]',
                                           'tree["Элемент выдавливания:1"].sketch.name',
                                           'tree["Эскиз:1"]'])

    def test_nested_sketch_param_is_a_dotted_path(self):
        before = summary(tree=[sketch(), extrusion(ref=sketch(plane="Плоскость XOY"))])
        after = summary(tree=[sketch(), extrusion(ref=sketch(plane="Плоскость XOZ"))])
        changes = diff_summaries(before, after)
        self.assertEqual(fields(changes), ['tree["Элемент выдавливания:1"].sketch.plane'])
        self.assertIn("эскиз.плоскость", changes[0].text)

    def test_new_and_deleted_file(self):
        base = summary()
        added = diff_summaries(None, base)
        self.assertEqual(len(added), 1)
        self.assertEqual((added[0].kind, added[0].field, added[0].before, added[0].after),
                         (ADDED, "file", None, "Втулка.m3d"))
        self.assertEqual(added[0].text, "новый файл: Втулка.m3d")
        removed = diff_summaries(base, None)
        self.assertEqual((removed[0].kind, removed[0].field), (REMOVED, "file"))
        self.assertEqual(removed[0].text, "удалён файл: Втулка.m3d")
        self.assertEqual(diff_summaries(None, None), [])

    def test_file_name_and_version_are_not_compared(self):
        # `file` и `kompas_version` это паспорт сводки, а не свойство детали.
        before = summary(file="старое.m3d")
        after = summary(file="новое.m3d")
        after["kompas_version"] = [24, 0, 3, 0]
        self.assertEqual(diff_summaries(before, after), [])

    def test_change_is_frozen_and_keeps_values(self):
        change = diff_summaries(summary(), summary(volume_mm3=1.0))[0]
        self.assertIsInstance(change, Change)
        with self.assertRaises(Exception):
            change.kind = ADDED          # dataclass(frozen=True): Change неизменяем
        self.assertEqual((change.before, change.after), (6283.185307, 1.0))

    def test_bad_summary_is_an_error_not_a_quiet_diff(self):
        with self.assertRaises(TypeError):
            diff_summaries("не сводка", summary())
        with self.assertRaises(TypeError):
            diff_summaries(summary(), summary(props="Сталь 45"))
        with self.assertRaises(TypeError):
            diff_summaries(summary(), summary(tree="Эскиз:1"))

    def test_format_changes_counts_and_marks(self):
        before = summary(variables=[{"name": "D", "value": 20, "note": ""}])
        after = summary(volume_mm3=1.0, variables=[{"name": "S", "value": 3, "note": ""}])
        text = format_changes(diff_summaries(before, after))
        lines = text.splitlines()
        self.assertEqual(lines[0], "Различия: 3 (удалено 1, изменено 1, добавлено 1)")
        self.assertEqual([line.strip()[0] for line in lines[1:]], ["−", "~", "+"])


class FakeKompasSummaryTestCase(unittest.TestCase):
    """Сквозная проверка: две детали построены на фейке, сохранены через сессию, прочитаны `summarize`."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name)
        self.kompas = make_fake_kompas()

    def build(self, name: str, radius: float, depth: float) -> Path:
        """Цилиндр заданного радиуса и длины, сохранённый через сессию отката (как делает мод)."""
        store = BackupStore(self.folder / "backups", trash=lambda path: path.unlink())
        path = self.folder / name
        with Part.new(self.kompas) as part:
            with part.sketch("XOY") as sk:
                sk.circle(0, 0, radius)
            part.extrude(sk, depth)
            with store.begin("test-vcs", "сохранить версию") as session:
                part.save_as(session, path)
        self.assertTrue(path.is_file())
        return path

    def test_real_summaries_of_two_versions(self):
        before = summarize(self.kompas, self.build("v1.m3d", 10, 20))
        after = summarize(self.kompas, self.build("v2.m3d", 10, 30))
        changes = diff_summaries(before, after)
        self.assertEqual(fields(changes), ["mass_g", "volume_mm3", "bbox_mm",
                                           'tree["Элемент выдавливания:1"].depth_normal'])
        self.assertAlmostEqual(before["volume_mm3"], 6283.185307, places=6)
        self.assertAlmostEqual(after["volume_mm3"], 9424.777961, places=6)
        self.assertIn("глубина 20 → 30", texts(changes))


class RecipeDiffTestCase(unittest.TestCase):
    """Различия рецептов: канонический вид, имена в заголовке, замечание о неразобранном тексте."""

    def setUp(self):
        self.text = (RECIPES / "01-bushing.mkga.json").read_text(encoding="utf-8")
        self.changed = self.text.replace('"D": 20', '"D": 22')
        self.assertNotEqual(self.changed, self.text)

    def test_changed_param_is_a_diff_line(self):
        diff = diff_recipes(self.text, self.changed)
        lines = diff.splitlines()
        self.assertEqual((lines[0], lines[1]), ("--- было", "+++ стало"))
        self.assertIn('    "D": 20,', diff)
        self.assertIn('    "D": 22,', diff)
        self.assertIn('   "name": "Втулка 20x6x20; V = pi/4*(D^2 - d^2)*L",', diff)   # контекст
        self.assertIn("-", "\n".join(lines[4:6]))
        self.assertTrue(any(line.startswith('+    "D": 22,') for line in lines))

    def test_custom_names_and_reverse_change(self):
        diff = diff_recipes(self.changed, self.text, name_a="Версия 1", name_b="Версия 2")
        self.assertTrue(diff.startswith("--- Версия 1\n+++ Версия 2\n"))
        self.assertIn('-    "D": 22,', diff)
        self.assertIn('+    "D": 20,', diff)

    def test_identical_recipes_ignore_key_order_and_spacing(self):
        self.assertEqual(diff_recipes(self.text, self.text), "Различий нет.")
        # Тот же рецепт, записанный компактно: канонический вид совпадает, поэтому различий нет.
        compact = json.dumps(json.loads(self.text), ensure_ascii=False, sort_keys=False)
        self.assertEqual(diff_recipes(self.text, compact),
                         "Различий нет: рецепты совпадают в каноническом виде.")
        self.assertEqual(diff_recipes(None, None), "Различий нет.")

    def test_unparsed_recipe_is_diffed_raw_with_a_note(self):
        broken = self.text.replace('"schema": 1', '"schema": 2')
        diff = diff_recipes(broken, self.text)
        self.assertTrue(diff.startswith("рецепт «было» не разобран:"))
        self.assertIn("сравниваю исходный текст", diff)
        self.assertIn('-  "schema": 2,', diff)
        self.assertIn('+  "schema": 1,', diff)

    def test_new_recipe_has_only_added_lines(self):
        diff = diff_recipes(None, self.text)
        self.assertTrue(diff.startswith("--- было\n+++ стало\n"))
        body = [line for line in diff.splitlines()[2:] if line[:1] in ("+", "-")]
        self.assertTrue(body)
        self.assertTrue(all(line.startswith("+") for line in body))

    def test_not_text_is_an_error(self):
        with self.assertRaises(TypeError):
            diff_recipes(1, self.text)


class RenderVersionsTestCase(unittest.TestCase):
    """Картинки версий: временные папки, байты PNG/JPG, рабочий файл не трогается."""

    PNG = b"\x89PNG\r\n\x1a\n"
    JPG = b"\xff\xd8\xff"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name)
        self.work = self.folder / "work"
        self.kompas = make_fake_kompas()

    def version(self, name: str, depth: float) -> bytes:
        """Байты .m3d версии: деталь строится на фейке и сохраняется через сессию."""
        store = BackupStore(self.folder / "backups", trash=lambda path: path.unlink())
        path = self.folder / name
        with Part.new(self.kompas) as part:
            with part.sketch("XOY") as sk:
                sk.circle(0, 0, 10)
            part.extrude(sk, depth)
            with store.begin("test-vcs", "версия для картинки") as session:
                part.save_as(session, path)
        data = path.read_bytes()
        self.assertTrue(data)
        return data

    def test_two_versions_render_into_images_and_temp_dirs_are_removed(self):
        versions = [("1-втулка.m3d", self.version("v1.m3d", 20)),
                    ("2-втулка.m3d", self.version("v2.m3d", 30))]
        images = render_versions(self.kompas, versions, self.work)
        self.assertEqual(len(images), 2)
        for image in images:
            self.assertTrue(image.startswith(self.PNG))
        self.assertTrue(self.work.is_dir())
        self.assertEqual(list(self.work.iterdir()), [])        # все временные папки версий удалены
        # Открывались именно копии во временной папке, а не исходные файлы пользователя.
        opened = [Path(path) for path in self.kompas.api5.opened]   # API5 фейка запоминает пути `Open`
        self.assertEqual(len(opened), 2)
        for path in opened:
            # resolve(): на раннере GitHub TEMP в короткой форме (RUNNER~1), а КОМПАС получает полный путь.
            self.assertEqual(path.parent.parent.resolve(), self.work.resolve())
            self.assertTrue(path.name.endswith(".m3d"))
        self.assertEqual(sorted(path.name for path in opened), ["1-втулка.m3d", "2-втулка.m3d"])

    def test_versions_bytes_are_not_changed_on_disk(self):
        data = self.version("v1.m3d", 20)
        render_versions(self.kompas, [("v1.m3d", data)], self.work)
        self.assertEqual((self.folder / "v1.m3d").read_bytes(), data)

    def test_jpg_format_and_name_without_suffix(self):
        data = self.version("v1.m3d", 20)
        images = render_versions(self.kompas, [("версия", data)], self.work, fmt="jpg")
        self.assertTrue(images[0].startswith(self.JPG))
        self.assertEqual([Path(path).name for path in self.kompas.api5.opened], ["версия.m3d"])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_only_last_part_of_name_is_used(self):
        data = self.version("v1.m3d", 20)
        for name in ("детали/втулка.m3d", "детали\\втулка"):
            with self.subTest(name=name):
                self.kompas.app7.api5.api.opened.clear()
                render_versions(self.kompas, [(name, data)], self.work)
                self.assertEqual([Path(path).name for path in self.kompas.api5.opened],
                                 ["втулка.m3d"])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_empty_list_and_missing_work_dir(self):
        self.assertEqual(render_versions(self.kompas, [], self.work), [])
        self.assertTrue(self.work.is_dir())                    # служебная папка создаётся

    def test_bad_version_is_rejected_and_folder_removed(self):
        with self.assertRaises(ValueError):
            render_versions(self.kompas, [("v1.m3d", b"")], self.work)
        with self.assertRaises(ValueError):
            render_versions(self.kompas, [("", b"data")], self.work)
        with self.assertRaises(ValueError):
            render_versions(self.kompas, [("v1.m3d", "текст")], self.work)
        with self.assertRaises(ValueError):
            render_versions(self.kompas, [("v1.m3d", b"data", "лишнее")], self.work)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_render_failure_removes_temp_dir(self):
        self.kompas.app7.api5.api.save_result = False            # КОМПАС «не сохранил» картинку
        with self.assertRaises(KompasError):
            render_versions(self.kompas, [("v1.m3d", self.version("v1.m3d", 20))], self.work)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_bad_format_is_rejected_before_any_folder(self):
        with self.assertRaises(KompasError):
            render_versions(self.kompas, [("v1.m3d", b"data")], self.work, fmt="bmp")
        self.assertEqual(list(self.work.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
