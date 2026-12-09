"""A22: политика разрешений ИИ-агента без окон (реестр MCP, правила Claude Code, режим ACP)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mkga.ai import accounts, permission_policy
from mkga.ai.acp import ToolInfo
from mkga.mcp.tools import all_tools


class RegistryClassificationTests(unittest.TestCase):
    """Новый инструмент реестра обязан получить явную классификацию в permission_policy."""

    def test_every_registered_tool_is_classified(self):
        names = {tool.name for tool in all_tools()}
        self.assertEqual(names, set(permission_policy.READ_ONLY_TOOLS) | set(permission_policy.WRITING_TOOLS))
        self.assertFalse(set(permission_policy.READ_ONLY_TOOLS) & set(permission_policy.WRITING_TOOLS))

    def test_writes_attribute_matches_explicit_writers(self):
        self.assertEqual({tool.name for tool in all_tools() if tool.writes},
                         set(permission_policy.WRITING_TOOLS))
        self.assertEqual(permission_policy.writing_tool_names(), permission_policy.WRITING_TOOLS)

    def test_read_only_tools_come_from_registry(self):
        self.assertEqual(set(permission_policy.read_only_tool_names()),
                         {tool.name for tool in all_tools() if not tool.writes})
        for name in ("kompas_status", "part_inspect", "recipe_preview", "assembly_preview",
                     "modeling_guide", "recipe_examples", "recipe_example", "vcs_status", "vcs_log"):
            self.assertIn(name, permission_policy.read_only_tool_names())
        for name in ("recipe_create", "part_create_from_standard", "assembly_create",
                     "vcs_commit", "vcs_restore"):
            self.assertNotIn(name, permission_policy.read_only_tool_names())


class DefaultRulesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.project = self.base / "project"
        self.home = self.base / "home"
        patcher = mock.patch.dict(os.environ, {"MKGA_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_claude_rules_have_reads_but_no_write_or_shell(self):
        rules = permission_policy.default_rules("claude-code", self.project)
        for name in permission_policy.read_only_tool_names():
            self.assertIn(f"mcp__mkga__{name}", rules)
        for name in permission_policy.WRITING_TOOLS:
            self.assertNotIn(f"mcp__mkga__{name}", rules)
        self.assertIn(permission_policy.read_rule(self.project), rules)
        self.assertIn(permission_policy.read_rule(self.home / "data"), rules)
        self.assertTrue(all(not rule.startswith(("Bash", "Write", "Edit")) for rule in rules))

    def test_data_rule_without_project_and_other_agents(self):
        rules = permission_policy.default_rules("claude-code", None)
        self.assertIn(permission_policy.read_rule(self.home / "data"), rules)
        self.assertEqual(permission_policy.default_rules("codex", self.project), [])
        self.assertEqual(permission_policy.default_rules("antigravity", self.project), [])

    def test_read_rule_format(self):
        self.assertEqual(permission_policy.read_rule(Path("/tmp/project")), "Read(/tmp/project/**)")
        self.assertEqual(permission_policy.read_rule("/tmp/project/"), "Read(/tmp/project/**)")

    def test_accounts_read_only_rules_are_wider_but_compatible(self):
        rules = accounts.read_only_rules()
        self.assertIn("mcp__mkga__recipe_preview", rules)
        self.assertIn("mcp__mkga__assembly_preview", rules)
        self.assertIn("mcp__mkga__modeling_guide", rules)
        self.assertIn("mcp__mkga__recipe_examples", rules)
        self.assertIn("mcp__mkga__recipe_example", rules)
        self.assertTrue(all(rule.startswith("mcp__mkga__") for rule in rules))
        for name in accounts.READ_ONLY_TOOLS:             # старый набор A14 остался подмножеством
            self.assertIn(f"mcp__mkga__{name}", rules)
        with_project = accounts.read_only_rules(self.project)
        self.assertIn(permission_policy.read_rule(self.project), with_project)
        self.assertIn(permission_policy.read_rule(self.home / "data"), with_project)


class AllowReadOnlyTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.safe_io import BackupStore

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.path = base / "acp" / ".claude" / "settings.local.json"
        self.project = base / "project"
        self.home = base / "home"
        self.store = BackupStore(base / "backups", trash=lambda p: p.unlink())
        self.begin = lambda title: self.store.begin("agent", title)
        patcher = mock.patch.dict(os.environ, {"MKGA_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_project_rules_are_written_and_detected(self):
        session = accounts.allow_read_only(self.path, self.begin, project_dir=self.project)
        self.assertIsNotNone(session)
        allow = accounts.saved_rules(self.path)["allow"]
        self.assertIn(permission_policy.read_rule(self.project), allow)
        self.assertIn(permission_policy.read_rule(self.home / "data"), allow)
        self.assertNotIn("mcp__mkga__recipe_create", allow)
        self.assertTrue(accounts.has_read_only_preset(self.path, self.project))
        self.assertIsNone(accounts.allow_read_only(self.path, self.begin, project_dir=self.project))

    def test_legacy_call_keeps_only_mcp_rules(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"permissions": {"allow": ["Bash(dir)"]}}), encoding="utf-8")
        accounts.allow_read_only(self.path, self.begin)
        allow = accounts.saved_rules(self.path)["allow"]
        self.assertIn("Bash(dir)", allow)
        self.assertEqual([rule for rule in allow if rule.startswith("mcp__mkga__")],
                         accounts.read_only_rules())
        self.assertTrue(all(not rule.startswith("Read(") for rule in allow))
        self.assertTrue(accounts.has_read_only_preset(self.path))


class AutoDecisionTests(unittest.TestCase):
    OPTIONS = [
        {"optionId": "once", "name": "Разрешить", "kind": "allow_once"},
        {"optionId": "always", "name": "Всегда", "kind": "allow_always"},
        {"optionId": "no", "name": "Нет", "kind": "reject_once"},
    ]

    def test_mkga_read_tools_are_allowed_without_question(self):
        for title in ("mcp__mkga__kompas_status", "MKGA: recipe_preview", "mkga__modeling_guide",
                      "recipe_examples", "vcs_status (MKGA)"):
            tool = ToolInfo("t", title, "other", {})
            self.assertEqual(permission_policy.auto_decision(tool, self.OPTIONS, set()), "once", title)
            self.assertEqual(permission_policy.group_key(tool), "mkga_read", title)

    def test_writers_unknown_and_other_tools_still_ask(self):
        for title in ("mcp__mkga__recipe_create", "MKGA: assembly_create", "mcp__mkga__vcs_commit",
                      "mcp__mkga__future_tool", "Bash", "Read"):
            tool = ToolInfo("t", title, "other", {})
            self.assertIsNone(permission_policy.auto_decision(tool, self.OPTIONS, set()), title)
            self.assertIsNone(permission_policy.group_key(tool), title)
        writer = ToolInfo("t", "mcp__mkga__recipe_create", "edit", {})
        self.assertIsNone(permission_policy.auto_decision(writer, self.OPTIONS, {"mkga_read"}))

    def test_session_group_allows_read_kind_but_not_changes(self):
        read = ToolInfo("t", "Read", "read", {"path": "x"})
        self.assertEqual(permission_policy.auto_decision(read, self.OPTIONS, {"mkga_read"}), "once")
        edit = ToolInfo("t", "Edit", "edit", {"path": "x"})
        self.assertIsNone(permission_policy.auto_decision(edit, self.OPTIONS, {"mkga_read"}))
        self.assertIsNone(permission_policy.auto_decision(read, self.OPTIONS, set()))

    def test_option_kind_fallback(self):
        only_always = [{"optionId": "always-id", "kind": "allow_always"}]
        tool = ToolInfo("t", "mcp__mkga__recipe_preview", "other", {})
        self.assertEqual(permission_policy.auto_decision(tool, only_always, set()), "always-id")
        self.assertIsNone(permission_policy.auto_decision(tool, [{"optionId": "no", "kind": "reject_once"}], set()))
        self.assertIsNone(permission_policy.auto_decision(tool, [], set()))


class PickDefaultModeTests(unittest.TestCase):
    def test_prefers_default_and_never_bypass(self):
        modes = [{"id": "bypassPermissions"}, {"id": "acceptEdits"}, {"id": "default"}, {"id": "plan"}]
        self.assertEqual(permission_policy.pick_default_mode(modes), "default")
        self.assertEqual(permission_policy.pick_default_mode({"availableModes": modes}), "default")

    def test_fallback_order(self):
        self.assertEqual(permission_policy.pick_default_mode([{"id": "plan"}, {"id": "acceptEdits"}]),
                         "acceptEdits")
        self.assertEqual(permission_policy.pick_default_mode(["plan"]), "plan")
        self.assertEqual(permission_policy.pick_default_mode(["default", "bypassPermissions"]), "default")

    def test_only_bypass_or_unknown_gives_none(self):
        self.assertIsNone(permission_policy.pick_default_mode([{"id": "bypassPermissions"}]))
        self.assertIsNone(permission_policy.pick_default_mode([{"id": "yolo"}]))
        self.assertIsNone(permission_policy.pick_default_mode([{"id": "default-yolo"}, {"id": "Yolo mode"}]))
        self.assertIsNone(permission_policy.pick_default_mode([{"id": "auto"}, {"id": "read-only"}]))
        self.assertIsNone(permission_policy.pick_default_mode([]))
        self.assertIsNone(permission_policy.pick_default_mode(None))
        self.assertIsNone(permission_policy.pick_default_mode("default"))


if __name__ == "__main__":
    unittest.main()
