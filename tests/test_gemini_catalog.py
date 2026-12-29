"""Model-list fallback contracts for authorized GetModel requests."""
from __future__ import annotations

import json
import pathlib
import sys
import unittest
from urllib.parse import parse_qs, urlsplit

BACKEND = pathlib.Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
import gemini_catalog


def reply(status, value):
    return status, {"Content-Type": "application/json"}, json.dumps(value).encode()


def decode(result):
    status, headers, body = result
    return status, headers, json.loads(body)


class GeminiCatalogTests(unittest.TestCase):
    def test_openai_style_empty_list_is_filled_from_candidate_details(self):
        calls = []
        def fetch(path):
            calls.append(path)
            if path.startswith("/v1/models?"):
                return reply(200, {"data": []})
            model = path.rsplit("/", 1)[-1].split("?", 1)[0]
            return reply(200, {"id": model, "owned_by": "fixture"})

        result = decode(gemini_catalog.discover(
            "https://gateway.example/v1/models?key=local-key&alt=json",
            fetch,
            lambda: ["model-a", "model-b"],
        ))
        self.assertEqual(result[0], 200)
        self.assertEqual([row["id"] for row in result[2]["data"]], ["model-a", "model-b"])
        detail_calls = calls[1:]
        self.assertEqual(len(detail_calls), 2)
        for path in detail_calls:
            self.assertEqual(parse_qs(urlsplit(path).query), {"key": ["local-key"]})

    def test_empty_candidate_list_returns_an_empty_success_document(self):
        result = decode(gemini_catalog.discover(
            "https://gateway.example/v1/models",
            lambda _path: reply(200, {"data": [], "object": "list"}),
            lambda: [],
        ))
        self.assertEqual(result[0], 200)
        self.assertEqual(result[2]["data"], [])

    def test_unknown_filters_keep_the_original_upstream_reply(self):
        upstream = reply(200, {"data": []})
        result = gemini_catalog.discover(
            "https://gateway.example/v1/models?filter=owner%3Dfixture",
            lambda _path: upstream,
            lambda: ["model-a"],
        )
        self.assertIs(result, upstream)

    def test_candidate_validation_rejects_unsafe_identifiers_before_fetching(self):
        calls = []
        def fetch(path):
            calls.append(path)
            if path == "/v1/models":
                return reply(200, {"data": []})
            model = path.rsplit("/", 1)[-1]
            return reply(200, {"id": model})

        result = decode(gemini_catalog.discover(
            "https://gateway.example/v1/models",
            fetch,
            lambda: ["safe-model", "../unsafe", "", "with spaces", "safe.model_2"],
        ))
        self.assertEqual(result[0], 200)
        self.assertEqual([row["id"] for row in result[2]["data"]], ["safe-model", "safe.model_2"])
        self.assertEqual(len(calls), 3)

    def test_forbidden_and_missing_candidates_are_skipped(self):
        def fetch(path):
            if path == "/v1/models":
                return reply(200, {"data": []})
            if path.startswith("/v1/models/forbidden"):
                return reply(403, {"error": "forbidden"})
            if path.startswith("/v1/models/missing"):
                return reply(404, {"error": "missing"})
            return reply(200, {"id": "available"})

        result = decode(gemini_catalog.discover(
            "https://gateway.example/v1/models",
            fetch,
            lambda: ["forbidden", "missing", "available"],
        ))
        self.assertEqual(result[0], 200)
        self.assertEqual(result[2]["data"], [{"id": "available"}])

    def test_upstream_server_error_is_propagated_unchanged(self):
        upstream = reply(503, {"error": {"message": "overloaded"}})
        def fetch(path):
            if path.startswith("/v1/models?"):
                return reply(200, {"data": []})
            return upstream

        result = gemini_catalog.discover(
            "https://gateway.example/v1/models",
            fetch,
            lambda: ["model-a"],
        )
        self.assertIs(result, upstream)

    def test_identifier_mismatch_is_reported_as_bad_gateway(self):
        def fetch(path):
            if path == "/v1/models":
                return reply(200, {"data": []})
            return reply(200, {"id": "different-model"})

        result = decode(gemini_catalog.discover(
            "https://gateway.example/v1/models",
            fetch,
            lambda: ["requested-model"],
        ))
        self.assertEqual(result[0], 502)
        self.assertIn("identifier mismatch", result[2]["error"]["message"])

    def test_native_list_is_paginated_with_local_page_tokens(self):
        calls = []
        def fetch(path):
            calls.append(path)
            if path.startswith("/agy/v1beta/models?"):
                return reply(200, {"models": []})
            model = path.rsplit("/", 1)[-1].split("?", 1)[0]
            return reply(200, {"name": "models/" + model})

        first = decode(gemini_catalog.discover(
            "https://gateway.example/agy/v1beta/models?pageSize=2&key=local-key",
            fetch,
            lambda: ["model-a", "model-b", "model-c"],
        ))
        self.assertEqual(first[0], 200)
        self.assertEqual([row["name"] for row in first[2]["models"]], [
            "models/model-a",
            "models/model-b",
        ])
        token = first[2]["nextPageToken"]
        self.assertEqual(token, "fleet-models-2")

        second = decode(gemini_catalog.discover(
            f"https://gateway.example/agy/v1beta/models?pageSize=2&key=local-key&pageToken={token}",
            fetch,
            lambda: ["model-a", "model-b", "model-c"],
        ))
        self.assertEqual(second[0], 200)
        self.assertEqual([row["name"] for row in second[2]["models"]], ["models/model-c"])
        self.assertNotIn("nextPageToken", second[2])
        self.assertFalse(any("pageToken" in path for path in calls))
        self.assertTrue(all("key=local-key" in path for path in calls[1:]))

    def test_invalid_native_pagination_and_changed_list_are_rejected(self):
        invalid_size = decode(gemini_catalog.discover(
            "https://gateway.example/agy/v1beta/models?pageSize=zero",
            lambda _path: reply(200, {"models": []}),
            lambda: ["model-a"],
        ))
        self.assertEqual(invalid_size[0], 400)

        changed_list = decode(gemini_catalog.discover(
            "https://gateway.example/agy/v1beta/models?pageToken=fleet-models-1",
            lambda _path: reply(200, {"models": [{"name": "models/new"}]}),
            lambda: ["model-a"],
        ))
        self.assertEqual(changed_list[0], 400)
        self.assertIn("request the first page", changed_list[2]["error"]["message"])

    def test_non_empty_upstream_list_is_not_replaced(self):
        upstream = reply(200, {"data": [{"id": "existing"}], "nextPageToken": "upstream-token"})
        result = gemini_catalog.discover(
            "https://gateway.example/v1/models",
            lambda _path: upstream,
            lambda: ["model-a"],
        )
        self.assertIs(result, upstream)


if __name__ == "__main__":
    unittest.main()
