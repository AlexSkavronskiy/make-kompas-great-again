"""Знания ИИ-агента (A18): руководство, библиотека образцов, MCP-инструменты, `--guide`.

Без КОМПАСа: рецепты строятся на фейковом КОМПАСе, копии сверяются с docs/recipes, инструменты
вызываются через `call_tool`. Живой класс пропускается без `MKGA_LIVE_KOMPAS=1`; новые образцы
на живом КОМПАСе не проверены.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from mkga.ai import knowledge
from mkga.core.fake import make_fake_kompas
from mkga.core.recipe import build, evaluate, parse, validate
from mkga.mcp import knowledge_tools, server
from mkga.mcp.tools import ToolEnv, ToolInputError, call_tool

ROOT = Path(__file__).resolve().parent.parent
RECIPES = ROOT / "mkga" / "ai" / "recipes"
BENCH_PATH = ROOT / "tools" / "bench_recipes.py"
SPEC_PATH = ROOT / "tools" / "mkga.spec"

#: Имена в библиотеке -> исходные образцы docs/recipes (копии должны быть побайтово теми же).
COPIES = {
    "bushing": "01-bushing.mkga.json",
    "washer": "02-washer.mkga.json",
    "plate": "03-plate.mkga.json",
    "hex-nut": "04-hex-nut.mkga.json",
    "stepped-shaft": "05-stepped-shaft.mkga.json",
    "angle": "06-angle.mkga.json",
}

NEW_EXAMPLES = {"flange", "bracket", "cup", "slot-plate", "rounded-plate"}


def load_bench():
    spec = importlib.util.spec_from_file_location("bench_recipes", BENCH_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sections(text: str) -> list[tuple[str, str]]:
    """Разделы `## ...` руководства (для проверки строк «Источник:»)."""
    text = text.replace(knowledge.SHORT_START, "").replace(knowledge.SHORT_END, "")
    matches = list(re.finditer(r"(?m)^##(?!#)\s+(.+?)\s*$", text))
    result = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        result.append((match.group(1), text[match.start():end]))
    return result


class GuideTests(unittest.TestCase):
    def test_full_guide_has_required_sections_and_sources(self):
        text = knowledge.guide_text()
        titles = [title for title, _body in sections(text)]
        for required in ("Кратко", "Плоскости и знаки осей", "Порядок построения",
                         "Проверка через expect", "Частые ошибки", "Образцы"):
            self.assertIn(required, titles)
        for title, body in sections(text):
            with self.subTest(section=title):
                self.assertIn("Источник: docs/", body)

    def test_short_guide_is_between_markers_and_fits_prompt(self):
        short = knowledge.guide_short()
        self.assertLessEqual(len(short), 1500)
        self.assertIn("## Кратко", short)
        self.assertNotIn(knowledge.SHORT_START, short)
        self.assertNotIn(knowledge.SHORT_END, short)
        self.assertIn("XOZ", short)
        self.assertIn("recipe_validate", short)

    def test_guide_section_is_case_insensitive_substring_and_unknown_is_none(self):
        section = knowledge.guide_section("пЛоСкОсТи")
        self.assertIsNotNone(section)
        self.assertTrue(section.startswith("## Плоскости и знаки осей"))
        self.assertIn("−Z", section)
        expect = knowledge.guide_section("EXPECT")
        self.assertIsNotNone(expect)
        self.assertIn("volume_mm3", expect)
        self.assertIsNone(knowledge.guide_section("такого раздела нет"))
        self.assertIsNone(knowledge.guide_section(""))


class LibraryTests(unittest.TestCase):
    def test_index_lists_exactly_recipe_files_and_unique_names(self):
        records = json.loads((RECIPES / "index.json").read_text(encoding="utf-8"))["examples"]
        files = {path.name for path in RECIPES.glob("*.mkga.json")}
        self.assertEqual({record["file"] for record in records}, files)
        self.assertEqual(len({record["name"] for record in records}), len(records))
        self.assertEqual({record["name"] for record in records},
                         set(COPIES) | NEW_EXAMPLES)

    def test_copies_are_byte_identical_to_docs_recipes(self):
        for name, source in COPIES.items():
            with self.subTest(recipe=name):
                self.assertEqual((RECIPES / f"{name}.mkga.json").read_bytes(),
                                 (ROOT / "docs" / "recipes" / source).read_bytes())

    def test_verified_live_flags_match_docs(self):
        by_name = {example.name: example for example in knowledge.examples()}
        for name in COPIES:
            self.assertTrue(by_name[name].verified_live, name)       # A02: шесть образцов на v25
        for name in NEW_EXAMPLES:
            self.assertFalse(by_name[name].verified_live, name)
            self.assertIn("на живом КОМПАС не проверено", by_name[name].description)

    def test_search_by_words_and_empty_query(self):
        self.assertEqual([example.name for example in knowledge.search_examples("", limit=20)],
                         [example.name for example in knowledge.examples()])
        self.assertEqual(knowledge.search_examples("", limit=0), [])
        flange = knowledge.search_examples("ФЛАнец")
        self.assertEqual([example.name for example in flange], ["flange"])
        self.assertIn("flange", [example.name for example in knowledge.search_examples("отверстия окружность")])
        self.assertIn("cup", [example.name for example in knowledge.search_examples("стакан вращение")])
        self.assertEqual(knowledge.search_examples("нет такого слова"), [])

    def test_example_recipe_and_unknown_name(self):
        recipe = knowledge.example_recipe("bushing")
        self.assertEqual(recipe["schema"], 1)
        self.assertIn("ops", recipe)
        with self.assertRaises(KeyError):
            knowledge.example_recipe("unknown")

    def test_every_recipe_parses_validates_and_builds_on_fake_with_expected_values(self):
        for example in knowledge.examples():
            with self.subTest(recipe=example.name):
                recipe = parse((RECIPES / example.file).read_text(encoding="utf-8"))
                validate(recipe)
                evaluated = evaluate(recipe)
                kompas = make_fake_kompas()
                with build(recipe, kompas) as result:
                    expect = evaluated["expect"]
                    volume_tol = float(expect.get("volume_tol", 1e-3))
                    self.assertAlmostEqual(
                        result.volume_mm3, float(expect["volume_mm3"]),
                        delta=abs(float(expect["volume_mm3"])) * volume_tol)
                    if "bbox_mm" in expect:
                        self.assertIsNotNone(result.bbox_mm)
                        for got, want in zip(result.bbox_mm, expect["bbox_mm"]):
                            self.assertAlmostEqual(got, float(want),
                                                   delta=float(expect.get("bbox_tol_mm", 1e-3)))
                self.assertEqual(kompas.app7.Documents.Count, 0)


class KnowledgeToolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.env = ToolEnv(kompas=lambda: None, work_dir=Path(self._tmp.name),
                           output_dir=Path(self._tmp.name), log=lambda _text: None)

    def tearDown(self):
        self._tmp.cleanup()

    def call(self, name, arguments):
        return call_tool(self.env, knowledge_tools.TOOLS, name, arguments)

    def test_tools_are_read_only_and_have_closed_schemas(self):
        self.assertEqual([tool.name for tool in knowledge_tools.TOOLS],
                         ["modeling_guide", "recipe_examples", "recipe_example"])
        for tool in knowledge_tools.TOOLS:
            self.assertFalse(tool.writes)
            self.assertIs(tool.input_schema["additionalProperties"], False)
            self.assertGreater(len(tool.description), 80)

    def test_modeling_guide_full_and_section(self):
        full = self.call("modeling_guide", {})
        self.assertFalse(full.is_error)
        self.assertEqual(full.text(), knowledge.guide_text())
        section = self.call("modeling_guide", {"section": "частые"})
        self.assertFalse(section.is_error)
        self.assertIn("## Частые ошибки", section.text())
        missing = self.call("modeling_guide", {"section": "нет такого"})
        self.assertTrue(missing.is_error)

    def test_recipe_examples_list_and_limits(self):
        all_examples = self.call("recipe_examples", {"limit": 20})
        self.assertFalse(all_examples.is_error)
        self.assertIn("bushing", all_examples.text())
        self.assertIn("slot-plate", all_examples.text())
        one = self.call("recipe_examples", {"query": "фланец", "limit": 1})
        self.assertIn("flange", one.text())
        with self.assertRaises(ToolInputError):
            self.call("recipe_examples", {"limit": 0})
        with self.assertRaises(ToolInputError):
            self.call("recipe_examples", {"unknown": 1})

    def test_recipe_example_json_and_unknown_name_lists_available(self):
        result = self.call("recipe_example", {"name": "flange"})
        self.assertFalse(result.is_error)
        recipe = json.loads(result.text())
        self.assertEqual(recipe["schema"], 1)
        self.assertIn("expect", recipe)
        missing = self.call("recipe_example", {"name": "нет"})
        self.assertTrue(missing.is_error)
        self.assertIn("bushing", missing.text())
        self.assertIn("slot-plate", missing.text())


class GuideIntegrationTests(unittest.TestCase):
    def test_chat_prompt_contains_short_guide_and_tool_names_and_stays_small(self):
        from mkga.ai.chat import SYSTEM_PROMPT, _RULES
        self.assertLess(len(_RULES), 2000)
        self.assertLess(len(SYSTEM_PROMPT), 8000)
        self.assertIn(knowledge.guide_short(), _RULES)
        for name in ("modeling_guide", "recipe_examples", "recipe_example"):
            self.assertIn(name, SYSTEM_PROMPT)
        self.assertIn("XOZ", SYSTEM_PROMPT)

    def test_mcp_instructions_append_short_guide_and_survive_missing_file(self):
        self.assertIn(knowledge.guide_short(), server.INSTRUCTIONS)
        with mock.patch("mkga.ai.knowledge.guide_short", side_effect=OSError("нет файла")):
            self.assertEqual(server._short_guide(), "")

    def test_bench_prompt_guide_flag_and_default_unchanged(self):
        bench = load_bench()
        task = bench.load_tasks()[0]
        section, example = bench.recipe_format_section(), bench.example_recipe_text()
        plain = bench.format_prompt(task, section, example)
        self.assertNotIn(bench.GUIDE_HEADING, plain)

        guide = knowledge.guide_text()
        with_guide = bench.format_prompt(task, section, example, guide=guide)
        self.assertTrue(with_guide.startswith(plain))
        self.assertIn(bench.GUIDE_HEADING, with_guide)
        self.assertTrue(with_guide.endswith(guide))

        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(bench.main(["prompt", "1"]), 0)
        self.assertEqual(out.getvalue(), plain + "\n")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(bench.main(["prompt", "1", "--guide"]), 0)
        self.assertIn(guide, out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(bench.main(["prompts", "--guide"]), 0)
        self.assertEqual(out.getvalue().count(bench.GUIDE_HEADING), 12)
        self.assertIn(guide, out.getvalue())

    def test_spec_ships_guide_and_recipes(self):
        text = SPEC_PATH.read_text(encoding="utf-8")
        self.assertIn("modeling_guide.md", text)
        self.assertIn('"mkga/ai/recipes"', text)
        self.assertIn('glob("*")', text)


@unittest.skipUnless(os.environ.get("MKGA_LIVE_KOMPAS") == "1",
                     "живая проверка: MKGA_LIVE_KOMPAS=1 и запущенный КОМПАС")
class LiveLibraryTests(unittest.TestCase):
    """Живая проверка всех образцов; новые помечены verified_live=false, пока она не выполнена."""

    @classmethod
    def setUpClass(cls):
        from mkga.core.kompas import connect
        cls.kompas = connect()

    def test_every_recipe_builds_with_expected_volume_and_bbox(self):
        for example in knowledge.examples():
            with self.subTest(recipe=example.name):
                recipe = evaluate(parse((RECIPES / example.file).read_text(encoding="utf-8")))
                with build(recipe, self.kompas) as result:
                    expect = recipe["expect"]
                    expected_volume = float(expect["volume_mm3"])
                    self.assertAlmostEqual(
                        result.volume_mm3, expected_volume,
                        delta=expected_volume * float(expect.get("volume_tol", 1e-3)))
                    if "bbox_mm" in expect:
                        self.assertIsNotNone(result.bbox_mm)
                        for got, want in zip(result.bbox_mm, expect["bbox_mm"]):
                            self.assertAlmostEqual(
                                got, float(want), delta=float(expect.get("bbox_tol_mm", 1e-3)))


class SkillTests(unittest.TestCase):
    """Скилл для Claude (A18, п. 4) ссылается только на существующие инструменты и не копирует факты руководства."""

    def test_skill_names_existing_tools(self):
        import re
        from mkga.mcp.tools import all_tools
        root = Path(__file__).resolve().parent.parent
        text = (root / "skills" / "kompas-modeling" / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: kompas-modeling\n"))
        names = {tool.name for tool in all_tools()}
        used = set(re.findall(r"`([a-z]+_[a-z_]+)`", text))
        self.assertTrue(used, "скилл должен называть инструменты MKGA")
        self.assertLessEqual(used - {"bbox_mm"}, names)
        self.assertNotIn("−Z", text, "факты об осях берутся из modeling_guide, а не копируются")


if __name__ == "__main__":
    unittest.main()