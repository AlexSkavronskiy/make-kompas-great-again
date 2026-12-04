"""Тесты настроек провайдеров ИИ: presets.json, mkga/ai/config.py."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from mkga.ai.config import (
    Config,
    ConfigError,
    Provider,
    consent_state,
    consent_text,
    is_local,
    load_presets,
    needs_consent,
    provider_from_preset,
    set_consent,
    validate_provider,
)

#: id -> (тип, адрес) из таблицы задачи
PRESET_TABLE = {
    "anthropic": ("anthropic", "https://api.anthropic.com"),
    "openai": ("openai_compatible", "https://api.openai.com/v1"),
    "gemini": ("openai_compatible", "https://generativelanguage.googleapis.com/v1beta/openai"),
    "deepseek": ("openai_compatible", "https://api.deepseek.com"),
    "qwen-intl": ("openai_compatible", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
    "qwen-cn": ("openai_compatible", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    "openrouter": ("openai_compatible", "https://openrouter.ai/api/v1"),
    "ollama-cloud": ("openai_compatible", "https://ollama.com/v1"),
    "ollama": ("openai_compatible", "http://localhost:11434/v1"),
    "lmstudio": ("openai_compatible", "http://localhost:1234/v1"),
}

PRESET_FIELDS = (
    "id", "title", "kind", "base_url", "models", "model",
    "context_window", "needs_key", "country", "account", "notes",
)


class TempHomeCase(unittest.TestCase):
    """Подменяет MKGA_HOME на временную папку, чтобы не трогать настоящие настройки."""

    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="mkga_ai_cfg_"))
        self._old_home = os.environ.get("MKGA_HOME")
        os.environ["MKGA_HOME"] = str(self.home)
        self.addCleanup(self._cleanup)

    def _cleanup(self) -> None:
        if self._old_home is None:
            os.environ.pop("MKGA_HOME", None)
        else:
            os.environ["MKGA_HOME"] = self._old_home
        shutil.rmtree(self.home, ignore_errors=True)

    @property
    def data_dir(self) -> Path:
        return self.home / "data" / "chat"

    def write_config(self, payload, name: str = "providers.json") -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path = self.data_dir / name
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        path.write_text(text, encoding="utf-8")
        return path


class PresetsTest(unittest.TestCase):
    def test_all_presets_present(self) -> None:
        presets = {item["id"]: item for item in load_presets()}
        self.assertEqual(set(presets), set(PRESET_TABLE))
        for preset_id, (kind, base_url) in PRESET_TABLE.items():
            preset = presets[preset_id]
            self.assertEqual(preset["kind"], kind, preset_id)
            self.assertEqual(preset["base_url"], base_url, preset_id)
            self.assertFalse(preset["base_url"].endswith("/"), preset_id)
            for name in PRESET_FIELDS:
                self.assertIn(name, preset)
            self.assertTrue(str(preset["title"]).strip())
            self.assertIsInstance(preset["needs_key"], bool)
            self.assertIsInstance(preset["notes"], str)
            self.assertTrue(preset["notes"])

    def test_presets_link_to_key_and_setup_pages(self) -> None:
        """Окно провайдеров ведёт человека на страницу ключа (облако) или установки (локально)."""
        for preset in load_presets():
            if preset["needs_key"]:
                self.assertTrue(str(preset.get("key_url") or "").startswith("https://"), preset["id"])
                self.assertTrue(str(preset.get("pricing_url") or "").startswith("https://"), preset["id"])
            else:
                self.assertTrue(str(preset.get("setup_url") or "").startswith("https://"), preset["id"])

    def test_request_path_has_no_double_slash(self) -> None:
        for preset in load_presets():
            if preset["kind"] != "openai_compatible":
                continue
            url = preset["base_url"] + "/chat/completions"
            tail = url.split("://", 1)[1]
            self.assertNotIn("//", tail, preset["id"])

    def test_context_window(self) -> None:
        presets = {item["id"]: item for item in load_presets()}
        self.assertEqual(presets["anthropic"]["context_window"], 200000)
        for preset_id, preset in presets.items():
            if preset_id != "anthropic":
                self.assertIsNone(preset["context_window"], preset_id)

    def test_local_presets_need_no_key(self) -> None:
        presets = {item["id"]: item for item in load_presets()}
        for preset_id in ("ollama", "lmstudio"):
            preset = presets[preset_id]
            self.assertFalse(preset["needs_key"])
            self.assertIsNone(preset["country"])
            self.assertTrue(is_local(preset["base_url"]))
            self.assertFalse(needs_consent(provider_from_preset(preset_id)))

    def test_countries_and_accounts(self) -> None:
        presets = {item["id"]: item for item in load_presets()}
        self.assertEqual(presets["anthropic"]["country"], "США")
        self.assertEqual(presets["openai"]["country"], "США")
        self.assertEqual(presets["gemini"]["country"], "США")
        self.assertEqual(presets["openrouter"]["country"], "США")
        self.assertEqual(presets["deepseek"]["country"], "Китай")
        self.assertEqual(presets["qwen-cn"]["country"], "Китай")
        self.assertEqual(presets["qwen-intl"]["country"], "Сингапур")
        self.assertEqual(presets["deepseek"]["account"], "deepseek_balance")
        self.assertEqual(presets["openrouter"]["account"], "openrouter_key")
        self.assertTrue(presets["deepseek"]["models"])

    def test_provider_from_preset(self) -> None:
        provider = provider_from_preset("deepseek")
        self.assertEqual(provider.name, "DeepSeek")
        self.assertEqual(provider.kind, "openai_compatible")
        self.assertEqual(provider.base_url, "https://api.deepseek.com")
        self.assertEqual(provider.preset, "deepseek")
        self.assertEqual(provider.models, ["deepseek-v4-flash", "deepseek-v4-pro"])
        self.assertEqual(provider.model, "deepseek-v4-flash")

        renamed = provider_from_preset("deepseek", name="Мой DeepSeek")
        self.assertEqual(renamed.name, "Мой DeepSeek")
        self.assertEqual(renamed.base_url, "https://api.deepseek.com")

        with self.assertRaises(ConfigError):
            provider_from_preset("нет-такого")


class ConsentTextTest(unittest.TestCase):
    def test_china_for_deepseek_and_qwen_cn(self) -> None:
        for preset_id in ("deepseek", "qwen-cn"):
            text = consent_text(provider_from_preset(preset_id))
            self.assertIn("Китай", text, preset_id)
            self.assertIn("Серверы провайдера", text, preset_id)

    def test_country_for_others(self) -> None:
        self.assertIn("Сингапур", consent_text(provider_from_preset("qwen-intl")))
        self.assertIn("США", consent_text(provider_from_preset("openai")))
        self.assertIn("США", consent_text(provider_from_preset("anthropic")))

    def test_what_goes_to_provider(self) -> None:
        text = consent_text(provider_from_preset("openai"))
        self.assertIn("сообщения чата", text)
        self.assertIn("сводки и картинки деталей", text)
        self.assertIn("диспетчере учётных данных", text)
        self.assertIn("api.openai.com", text)
        self.assertNotIn("США\n", text.replace("Серверы провайдера: США\n", ""))

    def test_local_provider_no_consent(self) -> None:
        self.assertFalse(needs_consent(provider_from_preset("ollama")))
        self.assertFalse(needs_consent(provider_from_preset("lmstudio")))
        self.assertTrue(needs_consent(provider_from_preset("deepseek")))

    def test_ollama_cloud_model_needs_consent(self) -> None:
        """Облачная модель через локальное приложение Ollama уходит в сеть: нужно согласие для ollama.com."""
        from mkga.ai.config import consent_address, is_cloud_model
        self.assertTrue(is_cloud_model("gemma4:cloud"))
        self.assertTrue(is_cloud_model("gpt-oss:120b-cloud"))
        self.assertFalse(is_cloud_model("qwen3:8b"))
        self.assertFalse(is_cloud_model("cloud"))
        provider = provider_from_preset("ollama")
        provider.model = "deepseek-v4.1-flash:cloud"
        self.assertTrue(needs_consent(provider))
        self.assertEqual(consent_address(provider), "https://ollama.com")
        provider.model = "qwen3:8b"
        self.assertFalse(needs_consent(provider))
        self.assertEqual(consent_address(provider), "http://localhost:11434/v1")

    def test_without_preset_country(self) -> None:
        provider = Provider(
            name="Свой сервер", kind="openai_compatible", base_url="https://example.com/v1"
        )
        text = consent_text(provider)
        self.assertNotIn("Серверы провайдера", text)
        self.assertIn("example.com", text)
        self.assertIn("Свой сервер", text)


class ValidateTest(TempHomeCase):
    def test_trailing_slash_removed(self) -> None:
        provider = validate_provider(
            {"name": "X", "kind": "openai_compatible", "base_url": "https://api.example.com/v1/"}
        )
        self.assertEqual(provider.base_url, "https://api.example.com/v1")
        self.assertFalse(provider.base_url.endswith("/"))

    def test_unknown_kind(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            validate_provider(
                {"name": "X", "kind": "gigachat", "base_url": "https://api.example.com"}
            )
        self.assertIn("gigachat", str(ctx.exception))

    def test_bad_fields(self) -> None:
        base = {"name": "X", "kind": "openai_compatible", "base_url": "https://a.example.com"}
        with self.assertRaises(ConfigError):  # пустое имя
            validate_provider({**base, "name": "   "})
        with self.assertRaises(ConfigError):  # слишком длинное имя
            validate_provider({**base, "name": "Я" * 101})
        with self.assertRaises(ConfigError):  # без схемы
            validate_provider({**base, "base_url": "api.example.com"})
        with self.assertRaises(ConfigError):  # http не для локального сервера
            validate_provider({**base, "base_url": "http://api.example.com"})
        with self.assertRaises(ConfigError):  # контекстное окно <= 0
            validate_provider({**base, "context_window": 0})
        with self.assertRaises(ConfigError):  # отрицательная цена
            validate_provider({**base, "price_in": -1})

    def test_local_http_allowed(self) -> None:
        provider = validate_provider(
            {"name": "L", "kind": "openai_compatible", "base_url": "http://127.0.0.1:8080/v1/"}
        )
        self.assertEqual(provider.base_url, "http://127.0.0.1:8080/v1")
        self.assertTrue(is_local("http://localhost:1234/v1"))
        self.assertTrue(is_local("http://[::1]:8080/v1"))
        self.assertTrue(is_local("http://my.localhost/v1"))
        self.assertFalse(is_local("https://api.example.com/v1"))

    def test_secret_dropped(self) -> None:
        data = {
            "name": "X",
            "kind": "openai_compatible",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-secret-1",
            "key": "sk-secret-1",
            "token": "sk-secret-1",
            "model": "m-1",
        }
        provider = validate_provider(data)
        self.assertNotIn("sk-secret-1", repr(provider))
        self.assertNotIn("sk-secret-1", json.dumps(provider.to_dict(), ensure_ascii=False))

    def test_extra_keys_ignored(self) -> None:
        provider = validate_provider(
            {
                "name": "X",
                "kind": "openai_compatible",
                "base_url": "https://a.example.com",
                "что_то_своё": 1,
                "show_usage": False,
            }
        )
        self.assertFalse(provider.show_usage)

    def test_dict_roundtrip(self) -> None:
        provider = Provider(
            name="A",
            kind="openai_compatible",
            base_url="https://a.example.com",
            model="m",
            models=["m"],
            context_window=1000,
            preset="openai",
            price_in=1.5,
            price_out=2.0,
            show_usage=False,
        )
        self.assertEqual(Provider.from_dict(provider.to_dict()), provider)


class ConfigTest(TempHomeCase):
    def test_missing_file_is_empty(self) -> None:
        config = Config().load()
        self.assertEqual(config.providers, [])
        self.assertEqual(config.active, "")
        self.assertEqual(config.problems, [])
        self.assertIsNone(config.active_provider())
        self.assertEqual(config.path, self.data_dir / "providers.json")

    def test_save_and_load_roundtrip(self) -> None:
        config = Config()
        config.add(provider_from_preset("deepseek", name="DeepSeek"))
        config.add(
            Provider(name="Мой локальный", kind="openai_compatible",
                     base_url="http://localhost:11434/v1", show_usage=False)
        )
        config.active = "DeepSeek"
        path = config.save()
        self.assertTrue(path.exists())

        text = path.read_text(encoding="utf-8")
        self.assertIn('\n "schema": 1', text)  # отступ 1 и схема
        self.assertIn("Мой локальный", text)   # без \u-экранирования

        other = Config().load(path)
        self.assertEqual(other.problems, [])
        self.assertEqual([p.name for p in other.providers], ["DeepSeek", "Мой локальный"])
        self.assertEqual(other.active, "DeepSeek")
        self.assertEqual(other.active_provider().name, "DeepSeek")

        deepseek = other.get("DeepSeek")
        self.assertEqual(deepseek.base_url, "https://api.deepseek.com")
        self.assertEqual(deepseek.models, ["deepseek-v4-flash", "deepseek-v4-pro"])
        self.assertEqual(deepseek.model, "deepseek-v4-flash")
        self.assertEqual(deepseek.preset, "deepseek")
        self.assertFalse(other.get("Мой локальный").show_usage)

    def test_default_path_is_data_dir(self) -> None:
        config = Config()
        config.add(provider_from_preset("openai", name="OpenAI"))
        path = config.save()
        self.assertEqual(path, self.data_dir / "providers.json")
        reloaded = Config().load()
        self.assertIsNotNone(reloaded.get("OpenAI"))

    def test_api_key_not_saved(self) -> None:
        config = Config()
        config.add(
            {
                "name": "С ключом",
                "kind": "openai_compatible",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-secret-2",
                "key": "sk-secret-2",
                "token": "sk-secret-2",
            }
        )
        path = config.save()
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("sk-secret-2", text)
        self.assertNotIn("api_key", text)
        self.assertNotIn("token", text)

    def test_broken_json(self) -> None:
        path = self.write_config("{ это не json")
        with self.assertRaises(ConfigError):
            Config().load(path)

    def test_schema_newer(self) -> None:
        path = self.write_config({"schema": 2, "active": "", "providers": []})
        with self.assertRaises(ConfigError) as ctx:
            Config().load(path)
        self.assertIn("более новой версией", str(ctx.exception))

    def test_broken_provider_skipped(self) -> None:
        path = self.write_config(
            {
                "schema": 1,
                "active": "Good",
                "providers": [
                    {"name": "Good", "kind": "openai_compatible",
                     "base_url": "https://api.example.com/v1"},
                    {"name": "Плохой", "kind": "gigachat", "base_url": "https://bad.example.com"},
                    {"name": "Good", "kind": "openai_compatible",
                     "base_url": "https://dup.example.com"},
                ],
            }
        )
        config = Config().load(path)
        self.assertEqual([p.name for p in config.providers], ["Good"])
        self.assertEqual(len(config.problems), 2)
        self.assertTrue(any("gigachat" in problem for problem in config.problems))
        self.assertTrue(any("уже занято" in problem for problem in config.problems))
        self.assertEqual(config.active, "Good")

    def test_unknown_active(self) -> None:
        path = self.write_config(
            {
                "schema": 1,
                "active": "Нет такого",
                "providers": [
                    {"name": "A", "kind": "openai_compatible", "base_url": "https://a.example.com"}
                ],
            }
        )
        config = Config().load(path)
        self.assertTrue(config.problems)
        self.assertEqual(config.active, "")
        self.assertEqual(config.active_provider().name, "A")

    def test_add_remove_replace(self) -> None:
        config = Config()
        config.add(Provider(name="A", kind="openai_compatible", base_url="https://a.example.com"))
        with self.assertRaises(ConfigError):
            config.add(Provider(name="A", kind="openai_compatible", base_url="https://b.example.com"))
        config.add(Provider(name="B", kind="openai_compatible", base_url="https://b.example.com"))
        self.assertEqual(config.active, "A")

        config.replace("A", Provider(name="A2", kind="openai_compatible", base_url="https://a.example.com"))
        self.assertEqual([p.name for p in config.providers], ["A2", "B"])
        self.assertEqual(config.active, "A2")

        with self.assertRaises(ConfigError):
            config.replace("A2", Provider(name="B", kind="openai_compatible", base_url="https://c.example.com"))

        self.assertTrue(config.remove("B"))
        self.assertFalse(config.remove("B"))
        self.assertEqual([p.name for p in config.providers], ["A2"])
        self.assertEqual(config.active_provider().name, "A2")

        self.assertTrue(config.remove("A2"))
        self.assertEqual(config.active, "")
        self.assertIsNone(config.active_provider())
        self.assertIsNone(Config().active_provider())


class ConsentStoreTest(TempHomeCase):
    def test_remembered_per_host(self) -> None:
        self.assertIsNone(consent_state("https://api.deepseek.com"))

        set_consent("https://api.deepseek.com", True)
        self.assertIs(consent_state("https://api.deepseek.com"), True)
        self.assertIs(consent_state("https://api.deepseek.com/v1"), True)
        self.assertIsNone(consent_state("https://api.openai.com"))

        set_consent("https://api.openai.com", False)
        self.assertIs(consent_state("https://api.openai.com"), False)

        set_consent("https://api.deepseek.com/", False)
        self.assertIs(consent_state("https://api.deepseek.com"), False)

        path = self.data_dir / "consent.json"
        self.assertTrue(path.exists())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], 1)
        self.assertIs(data["hosts"]["https://api.deepseek.com"], False)
        self.assertIs(data["hosts"]["https://api.openai.com"], False)

    def test_broken_consent_file(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "consent.json").write_text("не json", encoding="utf-8")
        self.assertIsNone(consent_state("https://api.deepseek.com"))
        set_consent("https://api.deepseek.com", True)
        self.assertIs(consent_state("https://api.deepseek.com"), True)


if __name__ == "__main__":
    unittest.main()
