"""Инструменты MCP только для чтения (A04, п. 6.1): реестр, состояние КОМПАСа, каталог, чтение детали, рецепт.

КОМПАСа нет: всё проверяется на фейковом КОМПАСе (`mkga.core.fake`). Живая проверка (версия, документы,
картинка настоящей детали, подключение MCP-клиентом) — человек и `tests/test_live_inspect.py`.
"""

import json
import math
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from mkga.core import constants as C
from mkga.core.fake import FakeDocument, make_fake_kompas
from mkga.core.kompas import KompasNotAvailable
from mkga.core.model3d import Part
from mkga.core.safe_io import BackupStore
from mkga.installer import sha256_file
from mkga.mcp import components, read_tools
from mkga.mcp.tools import DATA_MARKER, ToolEnv, ToolInputError, all_tools, call_tool

ROOT = Path(__file__).resolve().parent.parent
REPO_MOD_DIR = ROOT / "mods" / "components"

#: Порядок таблицы п. 6.1, часть «только чтение» (наши инструменты).
READ_ONLY_NAMES = ["kompas_status", "catalog_search", "catalog_describe",
                   "part_inspect", "part_image", "recipe_validate"]
#: Инструменты записи (A05): могут быть ещё не подключены, но чужих имён в реестре быть не должно.
WRITE_NAMES = {"recipe_create", "part_create_from_standard", "assembly_create", "vcs_commit", "vcs_restore"}
#: Инструменты других задач, которые тоже ничего не пишут (могут появиться или отсутствовать).
READ_ONLY_EXTRA = {"kompas_selection", "recipe_preview", "assembly_preview", "vcs_status", "vcs_log",
                   "modeling_guide", "recipe_examples", "recipe_example"}


_OLD_HOME: str | None = None
_HOME: Path | None = None


def setUpModule():
    """Своя служебная папка MKGA: не читаем установленный мод и настройки разработчика."""
    global _OLD_HOME, _HOME
    _OLD_HOME = os.environ.get("MKGA_HOME")
    _HOME = Path(tempfile.mkdtemp(prefix="mkga-mcp-read-"))
    os.environ["MKGA_HOME"] = str(_HOME)


def tearDownModule():
    if _OLD_HOME is None:
        os.environ.pop("MKGA_HOME", None)
    else:
        os.environ["MKGA_HOME"] = _OLD_HOME
    if _HOME is not None:
        shutil.rmtree(_HOME, ignore_errors=True)


def no_kompas():
    """Подключение, когда КОМПАС не запущен (как `mkga.core.kompas.connect` без КОМПАСа)."""
    raise KompasNotAvailable("КОМПАС не запущен. Откройте КОМПАС-3D и повторите.")


def make_recipe():
    """Простой правильный рецепт: цилиндр R10 x 20 с ожидаемым объёмом (мм³)."""
    return {
        "schema": 1,
        "name": "Цилиндр R10 x 20",
        "params": {"D": 20, "L": 20},
        "ops": [
            {"op": "sketch", "id": "s", "plane": "XOY", "shapes": [{"circle": {"x": 0, "y": 0, "r": "D/2"}}]},
            {"op": "extrude", "sketch": "s", "depth": "L"},
        ],
        "expect": {"volume_mm3": math.pi * 10 ** 2 * 20, "volume_tol": 1e-6},
    }


def build_sample(part) -> None:
    """Цилиндр R10 x 20 со сквозным отверстием R3 (как в tests/test_inspect3d.py)."""
    with part.sketch("XOY") as sk:
        sk.circle(0, 0, 10)
    part.extrude(sk, 20)
    with part.sketch("XOY") as hole:
        hole.circle(0, 0, 3)
    part.cut_extrude(hole, direction="both")


class ToolTestCase(unittest.TestCase):
    """Общая основа: своя временная папка, окружение инструментов и вызов через `call_tool`."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name)
        self.work = self.folder / "work"

    def make_env(self, kompas=no_kompas) -> ToolEnv:
        return ToolEnv(kompas=kompas, work_dir=self.work, output_dir=self.folder / "out",
                       log=lambda _text: None)

    def call(self, name, arguments, env=None):
        return call_tool(env or self.make_env(), all_tools(), name, arguments)

    def data(self, result):
        """Данные результата после строки DATA_MARKER (JSON)."""
        text = result.text()
        self.assertIn(DATA_MARKER, text)
        return json.loads(text.split(DATA_MARKER, 1)[1])

    def saved_sample(self, kompas, name: str = "образец.m3d") -> Path:
        """Построить деталь на фейке и сохранить через сессию отката (как это делает мод)."""
        store = BackupStore(self.folder / "backups", trash=lambda p: p.unlink())
        with Part.new(kompas) as part:
            build_sample(part)
            path = self.folder / name
            with store.begin("test-mcp", "сохранить образец") as session:
                part.save_as(session, path)
        self.assertTrue(path.is_file())
        return path


# --- реестр инструментов ----------------------------------------------------------------------------
class RegistryTests(unittest.TestCase):
    def test_order_matches_table_6_1_read_only_part(self):
        names = [tool.name for tool in all_tools()]
        self.assertEqual(names[:len(READ_ONLY_NAMES)], READ_ONLY_NAMES)
        self.assertTrue(set(names) - set(READ_ONLY_NAMES) <= WRITE_NAMES | READ_ONLY_EXTRA, names)
        read_only = [tool.name for tool in all_tools(read_only=True)]
        self.assertEqual(read_only[:len(READ_ONLY_NAMES)], READ_ONLY_NAMES)
        self.assertTrue(set(read_only) - set(READ_ONLY_NAMES) <= READ_ONLY_EXTRA, read_only)

    def test_all_read_tools_do_not_write(self):
        for tool in read_tools.TOOLS:
            self.assertFalse(tool.writes, tool.name)

    def test_schemas_are_closed_and_every_tool_has_russian_description(self):
        for tool in read_tools.TOOLS:
            schema = tool.input_schema
            self.assertEqual(schema["type"], "object", tool.name)
            self.assertIs(schema.get("additionalProperties"), False, tool.name)
            self.assertGreater(len(tool.description), 80, tool.name)
            for key in schema.get("required", []):
                self.assertIn(key, schema["properties"], tool.name)

    def test_kompas_status_has_no_parameters(self):
        status = next(tool for tool in read_tools.TOOLS if tool.name == "kompas_status")
        self.assertEqual(status.input_schema, {"type": "object", "properties": {},
                                               "additionalProperties": False})


# --- kompas_status ----------------------------------------------------------------------------------
class KompasStatusTests(ToolTestCase):
    def test_open_documents_name_path_and_type(self):
        part = FakeDocument("Втулка.m3d", self.folder / "Втулка.m3d")
        assembly = FakeDocument("Сборка.a3d", self.folder / "Сборка.a3d")
        assembly.DocumentType = C.ksDocumentAssembly
        kompas = make_fake_kompas(version=(24, 0, 3, 0), documents=[part, assembly])

        result = self.call("kompas_status", {}, env=self.make_env(lambda: kompas))

        self.assertFalse(result.is_error)
        self.assertIn("24.0.3.0", result.text())
        data = self.data(result)
        self.assertEqual((data["connected"], data["version"], data["edition"]), (True, "24.0.3.0", "полная"))
        self.assertEqual([item["name"] for item in data["documents"]], ["Втулка.m3d", "Сборка.a3d"])
        self.assertEqual([item["type"] for item in data["documents"]], ["деталь", "сборка"])
        self.assertEqual(data["documents"][0]["path"], str(self.folder / "Втулка.m3d"))

    def test_unsaved_document_has_no_path(self):
        kompas = make_fake_kompas(documents=[FakeDocument("")])
        data = self.data(self.call("kompas_status", {}, env=self.make_env(lambda: kompas)))
        self.assertEqual(data["documents"][0]["path"], "")

    def test_study_and_home_editions(self):
        study = make_fake_kompas(study=True)
        home = make_fake_kompas(home=True)
        self.assertEqual(self.data(self.call("kompas_status", {}, env=self.make_env(lambda: study)))["edition"],
                         "учебная")
        self.assertEqual(self.data(self.call("kompas_status", {}, env=self.make_env(lambda: home)))["edition"],
                         "домашняя")

    def test_no_kompas_is_an_error_result(self):
        result = self.call("kompas_status", {})
        self.assertTrue(result.is_error)
        self.assertIn("КОМПАС не запущен", result.text())
        self.assertNotIn(DATA_MARKER, result.text())

    def test_unknown_argument_is_rejected(self):
        with self.assertRaises(ToolInputError):
            self.call("kompas_status", {"path": "x"})


# --- catalog_search / catalog_describe --------------------------------------------------------------
class CatalogTests(ToolTestCase):
    def test_search_by_number_id_and_name(self):
        for query, expected in (("din-912", "din-912"), ("DIN 912", "din-912"), ("винт", "din-912")):
            with self.subTest(query=query):
                result = self.call("catalog_search", {"query": query})
                self.assertFalse(result.is_error)
                data = self.data(result)
                self.assertIn(expected, [item["id"] for item in data])
                self.assertEqual(set(data[0]), {"id", "number", "name", "shape"})

    def test_search_without_matches_is_an_error(self):
        result = self.call("catalog_search", {"query": "нет-такого-стандарта-42"})
        self.assertTrue(result.is_error)
        self.assertIn("ничего не найдено", result.text())

    def test_empty_query_is_an_error(self):
        self.assertTrue(self.call("catalog_search", {"query": "   "}).is_error)

    def test_results_are_capped_at_fifty(self):
        items = [SimpleNamespace(id=f"s{i}", number=f"N{i}", kind_name="", full_name="", aliases=(),
                                 shape="x") for i in range(60)]
        catalog = SimpleNamespace(standards={item.id: item for item in items})
        self.assertEqual(len(read_tools._found(catalog, "")), read_tools.MAX_FOUND)

    def test_describe_returns_sizes_lengths_classes_and_names(self):
        result = self.call("catalog_describe", {"standard_id": "din-912"})
        self.assertFalse(result.is_error)
        self.assertIn("Источник данных", result.text())
        data = self.data(result)
        self.assertEqual((data["id"], data["number"]), ("din-912", "DIN 912"))
        self.assertIn("M8", data["sizes_mm"])
        self.assertGreater(len(data["lengths_mm"]), 0)
        self.assertIn("8.8", data["strength_classes"])
        self.assertIn("DIN 912", data["names_example"]["file_stem"])
        self.assertGreater(len(data["source"]), 10)

    def test_describe_accepts_other_case(self):
        self.assertFalse(self.call("catalog_describe", {"standard_id": "DIN-912"}).is_error)

    def test_unknown_id_gives_suggestions(self):
        result = self.call("catalog_describe", {"standard_id": "din-91x"})
        self.assertTrue(result.is_error)
        self.assertIn("Похожие", result.text())
        self.assertIn("din-", result.text())

    def test_parameter_is_required(self):
        with self.assertRaises(ToolInputError):
            self.call("catalog_describe", {})


# --- мод «components» -------------------------------------------------------------------------------
def zip_mod(src: Path, archive: Path) -> str:
    """Собрать простой архив мода (как папка поставки) и вернуть его sha256."""
    with zipfile.ZipFile(archive, "w") as zf:
        for path in sorted(src.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                zf.write(path, path.relative_to(src).as_posix())
    return sha256_file(archive)


class ComponentsTests(ToolTestCase):
    def test_repo_checkout_is_the_dev_fallback(self):
        loaded = components.load_components()
        self.assertEqual(Path(loaded.mod_dir), REPO_MOD_DIR)
        self.assertIn("din-912", loaded.catalog.standards)
        self.assertTrue(callable(loaded.builder_module.create_part))
        self.assertTrue(callable(loaded.catalog_module.load_catalog))

    def test_result_is_cached(self):
        self.assertIs(components.load_components(), components.load_components())

    def test_missing_mod_is_a_clear_error(self):
        with mock.patch.object(components, "default_mods_dir", lambda: self.folder / "mods"), \
                mock.patch.object(components, "_bundled_mod_dir", lambda: None), \
                mock.patch.object(components, "_repo_mod_dir", lambda: self.folder / "mods" / "components"):
            with self.assertRaises(components.ComponentsUnavailable) as cm:
                components.load_components()
            self.assertIn("не найден", str(cm.exception))
            result = self.call("catalog_search", {"query": "винт"})
            self.assertTrue(result.is_error)
            self.assertIn("Каталог комплектующих", result.text())

    def test_mod_from_bundle_is_unpacked_to_service_folder(self):
        bundle = self.folder / "bundled"
        bundle.mkdir()
        archive = bundle / "components-0.0.1.zip"
        digest = zip_mod(REPO_MOD_DIR, archive)
        index = {"schema": 1, "mods": [{"id": "components", "name": "Каталог комплектующих",
                                       "description": "", "version": "0.0.1", "tags": [],
                                       "file": archive.name, "sha256": digest}]}
        (bundle / "index.json").write_text(json.dumps(index), encoding="utf-8")
        with mock.patch.dict(os.environ, {"MKGA_BUNDLED": str(bundle)}):
            loaded = components.load_components()
        self.assertIn("bundled", Path(loaded.mod_dir).parts)
        self.assertTrue((Path(loaded.mod_dir) / "mkga-mod.json").is_file())
        self.assertIn("din-912", loaded.catalog.standards)

    def fake_mod(self, folder: Path, version: str) -> Path:
        """Папка, похожая на мод: манифест нужной версии и пакет `mkga_components`."""
        (folder / "mkga_components").mkdir(parents=True)
        manifest = json.loads((REPO_MOD_DIR / "mkga-mod.json").read_text(encoding="utf-8"))
        manifest["version"] = version
        (folder / "mkga-mod.json").write_text(json.dumps(manifest), encoding="utf-8")
        return folder

    def test_newest_copy_wins_over_an_older_installed_mod(self):
        # Регресс 01.12.2026: установленный мод старше программы, `catalog_search` падал на подписи load_catalog.
        mods = self.folder / "mods"
        self.fake_mod(mods / "components", "0.1.0")
        with mock.patch.object(components, "default_mods_dir", lambda: mods), \
                mock.patch.object(components, "_bundled_mod_dir", lambda: None):
            self.assertEqual(components._find_mod_dir(), REPO_MOD_DIR)

    def test_equal_versions_keep_the_installed_mod(self):
        mods = self.folder / "mods"
        version = json.loads((REPO_MOD_DIR / "mkga-mod.json").read_text(encoding="utf-8"))["version"]
        installed = self.fake_mod(mods / "components", version)
        with mock.patch.object(components, "default_mods_dir", lambda: mods), \
                mock.patch.object(components, "_bundled_mod_dir", lambda: None):
            self.assertEqual(components._find_mod_dir(), installed)

    def test_broken_bundle_does_not_hide_the_repo_mod(self):
        def broken():
            raise components.ComponentsUnavailable("битый архив")

        with mock.patch.object(components, "default_mods_dir", lambda: self.folder / "mods"), \
                mock.patch.object(components, "_bundled_mod_dir", broken):
            self.assertEqual(components._find_mod_dir(), REPO_MOD_DIR)

    def test_old_load_catalog_without_names_file(self):
        calls = []

        def load_catalog(builtin_dir, user_dir=None):          # подпись мода до 0.5.0
            calls.append((builtin_dir, user_dir))
            return "каталог"

        module = SimpleNamespace(load_catalog=load_catalog)
        self.assertEqual(components._load_catalog(module, Path("b"), Path("d")), "каталог")
        self.assertEqual(calls, [(Path("b"), Path("d") / "standards")])


# --- проверка пути к детали -------------------------------------------------------------------------
class CheckedPartPathTests(ToolTestCase):
    def test_existing_part_file_is_resolved(self):
        path = self.folder / "Деталь.m3d"
        path.write_bytes(b"fake")
        self.assertEqual(read_tools.checked_part_path(str(path)), path.resolve())

    def test_symlink_is_resolved(self):
        real = self.folder / "Деталь.a3d"
        real.write_bytes(b"fake")
        link = self.folder / "ссылка.m3d"
        try:
            link.symlink_to(real)
        except OSError as e:          # Windows без режима разработчика и прав администратора (WinError 1314)
            self.skipTest(f"символическую ссылку создать нельзя: {e}")
        self.assertEqual(read_tools.checked_part_path(str(link)), real.resolve())

    def test_relative_path_is_rejected(self):
        with self.assertRaises(read_tools.BadPath) as cm:
            read_tools.checked_part_path("Деталь.m3d")
        self.assertIn("полный путь", str(cm.exception))

    def test_wrong_suffix_is_rejected(self):
        path = self.folder / "текст.txt"
        path.write_bytes(b"x")
        with self.assertRaises(read_tools.BadPath) as cm:
            read_tools.checked_part_path(str(path))
        self.assertIn(".m3d", str(cm.exception))

    def test_missing_file_is_rejected(self):
        with self.assertRaises(read_tools.BadPath) as cm:
            read_tools.checked_part_path(str(self.folder / "нет.m3d"))
        self.assertIn("не найден", str(cm.exception))

    def test_network_paths_are_rejected(self):
        for raw in ("\\\\server\\share\\деталь.m3d", "//server/share/деталь.m3d"):
            with self.subTest(path=raw):
                with self.assertRaises(read_tools.BadPath) as cm:
                    read_tools.checked_part_path(raw)
                self.assertIn("Сетевые", str(cm.exception))


# --- part_inspect / part_image ----------------------------------------------------------------------
class PartInspectTests(ToolTestCase):
    def test_summary_of_a_saved_part(self):
        kompas = make_fake_kompas(version=(24, 0, 3, 0))
        path = self.saved_sample(kompas)
        result = self.call("part_inspect", {"path": str(path)}, env=self.make_env(lambda: kompas))
        self.assertFalse(result.is_error)
        text = result.text()
        for word in ("Габарит", "Объём", "масса", "Дерево построения", "эскиз", "выдавливание"):
            self.assertIn(word, text)
        data = self.data(result)
        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["file"], "образец.m3d")
        self.assertAlmostEqual(data["volume_mm3"], math.pi * (10 ** 2 - 3 ** 2) * 20, places=6)

    def test_file_open_in_kompas_is_read_from_a_saved_copy(self):
        kompas = make_fake_kompas(version=(24, 0, 3, 0))
        path = self.saved_sample(kompas)
        user_doc = FakeDocument(path.name, path)              # файл открыт пользователем
        docs = kompas.app7.Documents
        docs._docs.append(user_doc)

        class ByFileName(dict):                               # фейк помнит построение по пути, а не в файле:
            def get(self, key, default=None):                 # копия с тем же именем открывается с ним же
                return next((v for k, v in self.items() if Path(k).name.lower() == Path(key).name.lower()),
                            default)
        kompas.app7.saved = ByFileName(kompas.app7.saved)
        env = self.make_env(lambda: kompas)
        for tool in ("part_inspect", "part_image"):
            with self.subTest(tool=tool):
                result = self.call(tool, {"path": str(path)}, env=env)
                self.assertFalse(result.is_error, result.text())
                self.assertIn("СОХРАНЁННАЯ версия", result.text())
                self.assertIn(user_doc, docs._docs)            # документ пользователя не закрыт
                self.assertEqual(list((self.work / "tmp").iterdir()), [])

    def test_no_kompas_is_an_error_result(self):
        path = self.folder / "Деталь.m3d"
        path.write_bytes(b"fake")
        result = self.call("part_inspect", {"path": str(path)})
        self.assertTrue(result.is_error)
        self.assertIn("КОМПАС не запущен", result.text())

    def test_bad_path_is_an_error_result(self):
        (self.folder / "Деталь.txt").write_bytes(b"x")
        for raw in (str(self.folder / "Деталь.txt"), str(self.folder / "нет.m3d"), "Деталь.m3d"):
            with self.subTest(path=raw):
                result = self.call("part_inspect", {"path": raw})
                self.assertTrue(result.is_error)
                self.assertNotIn(DATA_MARKER, result.text())


class PartImageTests(ToolTestCase):
    def _image(self, kompas, fmt="png"):
        path = self.saved_sample(kompas)
        return self.call("part_image", {"path": str(path), "format": fmt},
                         env=self.make_env(lambda: kompas))

    def test_png_image_is_returned(self):
        result = self._image(make_fake_kompas())
        self.assertFalse(result.is_error)
        image = [item for item in result.content if item["type"] == "image"]
        self.assertEqual(len(image), 1)
        self.assertEqual(image[0]["mimeType"], "image/png")
        self.assertIn("PNG", result.text())

    def test_jpg_image_is_returned(self):
        result = self._image(make_fake_kompas(), fmt="jpg")
        self.assertFalse(result.is_error)
        image = [item for item in result.content if item["type"] == "image"]
        self.assertEqual(image[0]["mimeType"], "image/jpeg")

    def test_temporary_folder_is_removed(self):
        self._image(make_fake_kompas())
        tmp_root = self.work / "tmp"
        self.assertTrue(tmp_root.is_dir())
        self.assertEqual(list(tmp_root.iterdir()), [])

    def test_no_kompas_is_an_error_result_and_leaves_no_temp(self):
        path = self.folder / "Деталь.m3d"
        path.write_bytes(b"fake")
        result = self.call("part_image", {"path": str(path)})
        self.assertTrue(result.is_error)
        self.assertIn("КОМПАС не запущен", result.text())
        tmp_root = self.work / "tmp"
        self.assertEqual(list(tmp_root.iterdir()) if tmp_root.is_dir() else [], [])

    def test_unknown_format_is_a_schema_error(self):
        path = self.folder / "Деталь.m3d"
        path.write_bytes(b"fake")
        with self.assertRaises(ToolInputError):
            self.call("part_image", {"path": str(path), "format": "bmp"})

    def test_missing_file_is_an_error_result(self):
        result = self.call("part_image", {"path": str(self.folder / "нет.m3d")})
        self.assertTrue(result.is_error)
        self.assertIn("не найден", result.text())


# --- recipe_validate --------------------------------------------------------------------------------
class RecipeValidateTests(ToolTestCase):
    def test_valid_recipe_object(self):
        result = self.call("recipe_validate", {"recipe": make_recipe()})
        self.assertFalse(result.is_error)
        self.assertIn("ок", result.text())
        data = self.data(result)
        self.assertEqual((data["ok"], data["ops"]), (True, 2))
        self.assertEqual(data["op_kinds"], {"sketch": 1, "extrude": 1})
        self.assertAlmostEqual(data["params"]["D"], 20.0)
        self.assertAlmostEqual(data["expect"]["volume_mm3"], math.pi * 10 ** 2 * 20)

    def test_valid_recipe_as_json_string(self):
        result = self.call("recipe_validate", {"recipe": json.dumps(make_recipe())})
        self.assertFalse(result.is_error)
        self.assertEqual(self.data(result)["ops"], 2)

    def test_empty_ops_is_reported(self):
        result = self.call("recipe_validate", {"recipe": {"schema": 1, "ops": []}})
        self.assertTrue(result.is_error)
        self.assertIn("Рецепт не принят", result.text())

    def test_broken_json_is_reported(self):
        result = self.call("recipe_validate", {"recipe": "{oops"})
        self.assertTrue(result.is_error)
        self.assertIn("неверный JSON", result.text())

    def test_unknown_top_level_key_is_reported(self):
        recipe = make_recipe()
        recipe["bogus"] = 1
        result = self.call("recipe_validate", {"recipe": recipe})
        self.assertTrue(result.is_error)
        self.assertIn("Рецепт не принят", result.text())

    def test_kompas_is_not_needed(self):
        env = self.make_env(lambda: self.fail("recipe_validate не должен подключаться к КОМПАСу"))
        self.assertFalse(self.call("recipe_validate", {"recipe": make_recipe()}, env=env).is_error)

    def test_recipe_parameter_is_required_and_typed(self):
        with self.assertRaises(ToolInputError):
            self.call("recipe_validate", {})
        with self.assertRaises(ToolInputError):
            self.call("recipe_validate", {"recipe": 5})


if __name__ == "__main__":
    unittest.main()
