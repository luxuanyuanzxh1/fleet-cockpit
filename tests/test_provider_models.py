"""Provider model discovery contracts with synthetic client formats."""
from __future__ import annotations

import json
import pathlib
import sqlite3
import sys
import tempfile
import unittest

BACKEND = pathlib.Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
import provider_models


class ObjectDocTests(unittest.TestCase):
    def test_object_doc_accepts_objects_and_valid_json_only(self):
        self.assertEqual(provider_models.object_doc({"env": {}}), {"env": {}})
        self.assertEqual(provider_models.object_doc('{"env":{"OPENAI_MODEL":"gpt-6"}}'), {
            "env": {"OPENAI_MODEL": "gpt-6"},
        })
        self.assertEqual(provider_models.object_doc("{not-json"), {})
        self.assertEqual(provider_models.object_doc(["not", "an", "object"]), {})


class EndpointDefaultTests(unittest.TestCase):
    def test_environment_values_win_over_profile_and_option_values(self):
        cfg = {
            "env": {
                "OPENAI_BASE_URL": " https://env.example/v1 ",
                "OPENAI_MODEL": " gpt-env ",
            },
            "base_url": "https://profile.example/v1",
            "model": "gpt-profile",
            "options": {"baseURL": "https://option.example/v1"},
        }
        self.assertEqual(
            provider_models.endpoint_default(cfg),
            ("https://env.example/v1", "gpt-env"),
        )

    def test_codex_toml_selects_the_active_provider_and_top_level_model(self):
        cfg = {
            "config": """
model = "gpt-active"
model_provider = "selected"
[model_providers.selected]
base_url = "https://selected.example/v1"
[model_providers.other]
base_url = "https://other.example/v1"
""",
        }
        self.assertEqual(
            provider_models.endpoint_default(cfg),
            ("https://selected.example/v1", "gpt-active"),
        )

    def test_invalid_toml_and_non_string_values_are_ignored(self):
        cfg = {
            "config": "model = [",
            "base_url": 42,
            "model": ["not", "a", "model"],
            "options": {"baseURL": None},
        }
        self.assertEqual(provider_models.endpoint_default(cfg), ("", ""))


class ConfiguredModelsTests(unittest.TestCase):
    def test_models_are_collected_in_precedence_order_and_deduplicated(self):
        cfg = {
            "env": {
                "GEMINI_MODEL": "gemini-primary",
                "OPENAI_MODEL": "openai-env",
                "OPENAI_EXTRA_MODEL": "openai-extra",
            },
            "models": [
                "list-model",
                {"id": "list-id"},
                {"model": "list-model-name"},
                "gemini-primary",
            ],
            "modelCatalog": {"models": {"catalog-id": {"name": "catalog"}}},
        }
        meta = {"stackModels": [{"id": "meta-id"}, "openai-env"]}
        self.assertEqual(provider_models.configured_models(cfg, meta), [
            "gemini-primary",
            "openai-env",
            "openai-extra",
            "list-model",
            "list-id",
            "list-model-name",
            "catalog-id",
            "meta-id",
        ])

    def test_secret_like_and_invalid_model_ids_are_rejected(self):
        cfg = {
            "env": {"OPENAI_MODEL": "sk-secret"},
            "models": [
                "AIzaSecret",
                "model with spaces",
                "",
                "valid:model/2026-12",
                "ghp_token",
            ],
        }
        self.assertEqual(
            provider_models.configured_models(cfg),
            ["valid:model/2026-12"],
        )

    def test_non_object_metadata_is_tolerated(self):
        cfg = {"models": ["model-a"]}
        self.assertEqual(provider_models.configured_models(cfg, "bad-meta"), ["model-a"])


class EndpointIdentityTests(unittest.TestCase):
    def test_wire_protocol_suffixes_share_an_identity_with_default_ports(self):
        https_identity = provider_models.endpoint_identity("https://API.example.com/v1/chat/completions")
        self.assertEqual(
            https_identity,
            ("https", "api.example.com", 443, ""),
        )
        self.assertEqual(
            provider_models.endpoint_identity("http://api.example.com:80/v1/messages"),
            ("http", "api.example.com", 80, ""),
        )

    def test_native_model_list_suffix_normalizes_to_the_same_endpoint(self):
        self.assertEqual(
            provider_models.endpoint_identity("https://api.example.com/v1beta/models"),
            ("https", "api.example.com", 443, ""),
        )

    def test_service_prefix_is_preserved(self):
        self.assertEqual(
            provider_models.endpoint_identity("https://example.com/proxy/a/v1/responses"),
            ("https", "example.com", 443, "/proxy/a"),
        )

    def test_unsafe_or_non_http_urls_have_no_identity(self):
        for value in (
            "ftp://example.com/v1",
            "https://user:pass@example.com/v1",
            "https://example.com/v1?key=secret",
            "https://example.com/v1#fragment",
            "not-a-url",
            "",
        ):
            with self.subTest(value=value):
                self.assertIsNone(provider_models.endpoint_identity(value))


class ModelsAtEndpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = pathlib.Path(self.temp.name) / "providers.sqlite3"
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "CREATE TABLE providers (id TEXT PRIMARY KEY, settings_config TEXT, meta TEXT)"
            )
            db.executemany(
                "INSERT INTO providers (id, settings_config, meta) VALUES (?, ?, ?)",
                [
                    (
                        "selected",
                        json.dumps({
                            "env": {
                                "OPENAI_BASE_URL": "https://api.example.com/v1",
                                "OPENAI_MODEL": "model-a",
                            },
                            "models": ["model-b"],
                        }),
                        json.dumps({"stackModels": [{"id": "model-c"}]}),
                    ),
                    (
                        "other",
                        json.dumps({
                            "env": {
                                "OPENAI_BASE_URL": "https://other.example.com/v1",
                                "OPENAI_MODEL": "must-not-leak",
                            },
                        }),
                        "{}",
                    ),
                ],
            )

    def test_matching_provider_models_are_sorted_and_excluded_from_other_origins(self):
        models = provider_models.models_at_endpoint(
            self.db_path,
            "selected",
            "https://api.example.com/v1/responses",
        )
        self.assertEqual(models, ["model-a", "model-b", "model-c"])

    def test_unknown_provider_and_invalid_endpoint_return_empty_results(self):
        self.assertEqual(
            provider_models.models_at_endpoint(
                self.db_path,
                "missing",
                "https://api.example.com/v1",
            ),
            [],
        )
        self.assertEqual(
            provider_models.models_at_endpoint(
                self.db_path,
                "selected",
                "file:///tmp/database",
            ),
            [],
        )

    def test_database_is_opened_read_only(self):
        db_uri = self.db_path.as_uri() + "?mode=ro"
        with sqlite3.connect(db_uri, uri=True) as db:
            self.assertEqual(db.execute("PRAGMA query_only").fetchone(), (0,))
        self.assertEqual(
            provider_models.models_at_endpoint(
                self.db_path,
                "selected",
                "https://api.example.com",
            ),
            ["model-a", "model-b", "model-c"],
        )


if __name__ == "__main__":
    unittest.main()
