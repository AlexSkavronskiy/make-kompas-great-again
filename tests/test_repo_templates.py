"""Целостность шаблонов GitHub и ссылок в документации (без внешних библиотек YAML)."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORMS = sorted((ROOT / ".github" / "ISSUE_TEMPLATE").glob("*.yml"))
FORMS = [f for f in FORMS if f.name != "config.yml"]
ALLOWED_TYPES = {"markdown", "textarea", "input", "dropdown", "checkboxes"}


def label_names() -> set[str]:
    text = (ROOT / ".github" / "labels.yml").read_text(encoding="utf-8")
    return set(re.findall(r"^- name: (.+)$", text, re.M))


class IssueFormTests(unittest.TestCase):
    def test_forms_exist(self):
        self.assertGreaterEqual(len(FORMS), 4)
        self.assertTrue((ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml").exists())

    def test_each_form_is_structurally_valid(self):
        for f in FORMS:
            text = f.read_text(encoding="utf-8")
            with self.subTest(form=f.name):
                for key in ("name:", "description:", "body:"):
                    self.assertRegex(text, rf"(?m)^{key}", f"{f.name}: нет верхнего ключа {key}")
                types = re.findall(r"(?m)^  - type: (\w+)", text)
                self.assertTrue(types)
                self.assertTrue(set(types) <= ALLOWED_TYPES, f"{f.name}: неизвестный тип поля {set(types) - ALLOWED_TYPES}")
                ids = re.findall(r"(?m)^    id: (\w+)", text)
                self.assertEqual(len(ids), len(set(ids)), f"{f.name}: повторяющиеся id полей")
                blocks = re.split(r"(?m)^  - type: ", text)[1:]
                for block in blocks:
                    kind = block.split("\n", 1)[0].strip()
                    if kind != "markdown":
                        self.assertIn("label:", block, f"{f.name}: у поля типа {kind} нет label")
                        self.assertRegex(block, r"(?m)^    id: ", f"{f.name}: у поля типа {kind} нет id")
                self.assertNotIn("\t", text, f"{f.name}: табуляции недопустимы в YAML")

    def test_labels_used_by_forms_are_defined(self):
        defined = label_names()
        self.assertIn("bug", defined)
        for f in FORMS:
            m = re.search(r'(?m)^labels: \[(.*)\]', f.read_text(encoding="utf-8"))
            self.assertIsNotNone(m, f"{f.name}: нет labels")
            used = {x.strip().strip('"') for x in m.group(1).split(",")}
            self.assertTrue(used <= defined, f"{f.name}: метки {used - defined} не описаны в .github/labels.yml")

    def test_config_has_no_blank_issues_and_links_exist(self):
        text = (ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml").read_text(encoding="utf-8")
        self.assertIn("blank_issues_enabled: false", text)
        for rel in re.findall(r"/blob/main/(\S+)", text):
            self.assertTrue((ROOT / rel).exists(), f"config.yml ссылается на отсутствующий файл {rel}")


class PullRequestTemplateTests(unittest.TestCase):
    def test_checklist_covers_the_principles(self):
        text = (ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
        for needle in ("Не убий", "Стабильность", "Открытость", "Проверяемость", "ctx.session", "mkga check",
                       "unittest", "MKGA_LIVE_KOMPAS", "verify-registry", "АСКОН"):
            self.assertIn(needle, text)
        self.assertGreaterEqual(text.count("- [ ]"), 12)


class DocumentationLinkTests(unittest.TestCase):
    def test_relative_markdown_links_resolve(self):
        files = [ROOT / n for n in ("README.md", "CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md", "SECURITY.md")]
        files += sorted((ROOT / "docs").glob("*.md"))
        files += [ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md", ROOT / "mods" / "_template" / "README.md"]
        broken = []
        for f in files:
            if not f.exists():
                continue
            for target in re.findall(r"\]\(([^)\s]+)\)", f.read_text(encoding="utf-8")):
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                path = target.split("#", 1)[0]
                if path and not (f.parent / path).resolve().exists():
                    broken.append(f"{f.relative_to(ROOT)} -> {target}")
        self.assertEqual(broken, [])

    def test_new_docs_exist_and_are_linked_from_the_entry_points(self):
        for name in ("VERIFICATION.md", "COMPATIBILITY.md", "WRITING_MODS.md", "MODEL3D.md", "UI_STYLE.md"):
            self.assertTrue((ROOT / "docs" / name).exists(), name)
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for name in ("CLAUDE.md", "PRINCIPLES.md", "WRITING_MODS.md", "MODEL3D.md", "UI_STYLE.md", "VERIFICATION.md"):
            self.assertIn(name, agents)


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class DocumentConsistencyTests(unittest.TestCase):
    """Документы не должны противоречить друг другу и коду (версии, индекс задач, матрица совместимости)."""

    def test_readme_and_changelog_name_the_current_hub_version(self):
        import mkga
        self.assertIn(f"Версия {mkga.__version__} Beta", read("README.md"))
        self.assertRegex(read("CHANGELOG.md"), rf"(?m)^## {re.escape(mkga.__version__)} Beta")
        self.assertRegex(read("pyproject.toml"), rf'(?m)^version = "{re.escape(mkga.__version__)}"')

    def test_readme_and_roadmap_name_the_current_mod_version(self):
        import json
        version = json.loads(read("mods/components/mkga-mod.json"))["version"]
        self.assertIn(version, read("README.md"))
        self.assertIn(f"версия {version})", read("docs/ROADMAP.md"))

    def test_every_task_file_is_listed_in_the_task_index_and_every_listed_file_exists(self):
        index = read("docs/tasks/README.md")
        files = sorted(p.name for p in (ROOT / "docs" / "tasks").glob("*.md") if p.name != "README.md")
        for name in files:
            self.assertIn(name, index, f"{name} не указан в docs/tasks/README.md")
        for target in re.findall(r"\]\(([A-Z]\d+[^)#]*\.md)\)", index):
            self.assertTrue((ROOT / "docs" / "tasks" / target).exists(), target)

    def test_compatibility_matrix_mentions_every_kompas_version_the_mod_declares(self):
        import json
        versions = json.loads(read("mods/components/mkga-mod.json"))["kompas_versions"]
        matrix = read("docs/COMPATIBILITY.md")
        for v in versions:
            self.assertIn(f"v{v}", matrix, f"версия {v} заявлена модом, но её нет в COMPATIBILITY.md")

    def test_decisions_in_the_ai_document_are_not_left_open(self):
        text = read("docs/AI_AND_VERSIONS.md")
        self.assertIn("Решения владельца (приняты", text)
        for phrase in ("к обсуждению", "нужны от владельца", "Рекомендация:", "Своё простое хранилище", "своё простое хранилище"):
            self.assertNotIn(phrase, text)
        for phrase in ("git-репозиторий", "MinGit", "Gemini", "DeepSeek", "Qwen", "GigaChat", "api.giga.chat"):
            self.assertIn(phrase, text, f"в решениях пропало: {phrase}")
        for n in range(2, 11):                                       # каждая задача серии A описана и связана с документом
            files = list((ROOT / "docs" / "tasks").glob(f"A{n:02d}-*.md"))
            self.assertEqual(len(files), 1, f"A{n:02d}")
            self.assertIn(files[0].name, text, files[0].name)
            self.assertIn("AI_AND_VERSIONS.md", files[0].read_text(encoding="utf-8"))

    def test_no_stale_statements_that_were_true_only_before(self):
        stale = {
            "docs/PRINCIPLES.md": ("(в планах", "(план: PyInstaller)"),
            "docs/DISTRIBUTION.md": ("автообновление хаба в планах",),
            "docs/ROADMAP.md": ("На GitHub не прогонялся",),
            "docs/UI_STYLE.md": ("(неофициальный)»",),
        }
        for path, phrases in stale.items():
            for phrase in phrases:
                self.assertNotIn(phrase, read(path), f"{path}: устаревшая фраза «{phrase}»")


if __name__ == "__main__":
    unittest.main()
