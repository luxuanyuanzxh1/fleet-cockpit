import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))

from codex_catalog_policy import ensure_gemini_catalog_policy


class GeminiCataloguePolicy(unittest.TestCase):
    def test_removes_only_unattested_gemini_hashes_and_backs_up_before_repair(self):
        with tempfile.TemporaryDirectory() as temp:
            home = pathlib.Path(temp)
            catalogue = home / ".codex/cc-switch-model-catalog.json"
            catalogue.parent.mkdir()
            (catalogue.parent / "config.toml").write_text(f'model_catalog_json = "{catalogue}"\n')
            models = [
                {"slug": "gpt-6.2-sol", "comp_hash": "official"},
                {"slug": "ccs-gemini/gemini-4-hydrogen", "comp_hash": "cc-switch", "context_window": 524288},
                {"slug": "ccs-gemini-2/gemini-4-hydrogen", "comp_hash": "cc-switch", "input_modalities": ["text", "image"]},
            ]
            original = json.dumps({"models": models}, indent=2)
            catalogue.write_text(original)

            self.assertEqual(ensure_gemini_catalog_policy(home), 2)
            self.assertEqual(ensure_gemini_catalog_policy(home), 0)
            for model in models[1:]:
                del model["comp_hash"]
            self.assertEqual(json.loads(catalogue.read_text())["models"], models)
            backups = list(home.glob("Library/Application Support/DualMacAgents/catalog-policy-backups/*.json"))
            self.assertEqual([entry.read_text() for entry in backups], [original])

            catalogue.write_text(original)
            self.assertEqual(ensure_gemini_catalog_policy(home), 2)
            self.assertEqual(len(list(backups[0].parent.glob("*.json"))), 1)
