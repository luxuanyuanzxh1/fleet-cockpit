"""Model discovery through the same handlers used by the cockpit and Gemini CLI."""
import http.client
import io
import json
import pathlib
import socket
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import magpie_control as ccs
import fandai_upload_guard as guard
import gateway_proxy_engine as gateway
import model_failover


def http_call(handler, method, target, body=b"", headers=None):
    client, service = socket.socketpair()
    server = SimpleNamespace(server_address=("127.0.0.1", 21002))
    def run():
        with service:
            handler(service, ("127.0.0.1", 0), server)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    with client:
        client.settimeout(4)
        fields = {"Host": "localhost", "Connection": "close", "Content-Length": str(len(body)), **(headers or {})}
        if method == "POST" and not any(key.lower() == "content-type" for key in fields):
            fields["Content-Type"] = "application/json"
        head = [f"{method} {target} HTTP/1.1", *(f"{k}: {v}" for k, v in fields.items()), "", ""]
        client.sendall("\r\n".join(head).encode() + body)
        response = http.client.HTTPResponse(client)
        response.begin()
        result = response.status, response.read()
        response.close()
    thread.join(2)
    return result


class Reply(io.BytesIO):
    def __init__(self, status, obj):
        data = json.dumps(obj).encode()
        super().__init__(data)
        self.status, self.reason = status, str(status)
        self.headers = {"Content-Type": "application/json", "Content-Length": str(len(data))}
    def getheaders(self):
        return list(self.headers.items())
    def getheader(self, name, default=None):
        return self.headers.get(name, default)


class GeminiInterfaces(unittest.TestCase):
    def test_no_account_is_a_pool_failure(self):
        error = b'{"error":{"code":"no_account"}}'
        self.assertEqual(model_failover.error_kind(503, error), "no_account")
        self.assertEqual(model_failover.error_kind(503), "upstream")

    def test_cockpit_reads_provider_host_and_models_from_magpie(self) -> None:
        """Magpie 的 providers 已是结构化数据：host 由端点 URL 决定，模型来自 models 列表。"""
        provs = ccs._all_providers()
        self.assertTrue(provs, "Magpie 未配置任何供应商")
        for p in provs:
            self.assertTrue(str(p.get("id") or ""), "每个供应商必须有 id")
            self.assertIsInstance(p.get("models") or [], list)
            for key in ("chat", "responses", "anthropic", "gemini"):
                url = p.get(key) or ""
                if url:
                    self.assertTrue(url.startswith("http"), f"{key} 端点必须是 URL：{url}")
                    self.assertNotEqual(url.rstrip("/").rsplit("/", 1)[-1], "on", "端点不能是开关值")
        with_ep = [p for p in provs if p.get("chat")]
        self.assertTrue(with_ep, "至少一个供应商有 chat 端点")
        host = with_ep[0]["chat"].split("//")[-1].split("/")[0]
        self.assertTrue(host, "chat 端点必须能解析出 host")

    def test_catalogue_fills_only_verified_models_for_authenticated_empty_list(self):
        advertised = {"gemini-alpha", "gemini-beta"}
        calls = []
        class Upstream:
            def request(self, method, target, body=None, headers=None):
                self.target, self.headers = target, {k.lower(): v for k,v in (headers or {}).items()}
                calls.append((method, target))
            def getresponse(self):
                path = urlsplit(self.target).path
                if self.headers.get("x-goog-api-key") != "fixture":
                    return Reply(401, {"error": "unauthenticated"})
                if path == "/agy/v1beta/models":
                    return Reply(200, {"models": []})
                if path == "/agy/v1/models":
                    return Reply(200, {"object": "list", "data": []})
                model = path.rsplit("/", 1)[-1]
                if model in advertised:
                    if path.startswith("/agy/v1/models/"):
                        return Reply(200, {"id":model, "object":"model"})
                    return Reply(200, {"name": "models/"+model, "supportedGenerationMethods": ["generateContent"]})
                return Reply(404, {"error":"absent"})
            def close(self):
                pass
        def listing(path, headers=None):
            status, raw = http_call(guard.make_handler(), "GET", path, headers=headers)
            return status, json.loads(raw)
        with tempfile.TemporaryDirectory() as tmp:
            db = pathlib.Path(tmp) / "providers.db"
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("CREATE TABLE providers (app_type,id,settings_config,meta)")
                for app,base,ids in [("pi","http://127.0.0.1:21002/agy/v1",["gemini-alpha","unlisted","gemini-beta"]),
                                     ("hermes","https://different.test/agy/v1",["wrong-endpoint"])]:
                    cfg={"base_url":base,"models":[{"id":m} for m in ids]}
                    conn.execute("INSERT INTO providers VALUES (?,?,?,?)",(app,"fandai",json.dumps(cfg),"{}"))
            with patch.object(guard,"_open_upstream_conn",side_effect=lambda *a,**kw:(Upstream(),False)), patch.object(guard,"CATALOG_DB",db,create=True):
                auth = {"x-goog-api-key": "fixture"}
                self.assertEqual(listing("/agy/v1beta/models")[0],401)
                self.assertEqual(len(calls),1)
                code, native = listing("/agy/v1beta/models",auth)
                self.assertEqual(code,200)
                self.assertEqual({r["name"] for r in native["models"]},{"models/"+x for x in advertised})
                self.assertNotIn("wrong-endpoint"," ".join(p for _,p in calls))
                code, standard = listing("/agy/v1/models",auth)
                self.assertEqual({r["id"] for r in standard["data"]},advertised)
                _, first = listing("/agy/v1beta/models?pageSize=1",auth)
                self.assertEqual(len(first["models"]),1)
                _, second = listing("/agy/v1beta/models?pageSize=1&pageToken="+first["nextPageToken"],auth)
                self.assertEqual(len(second["models"]),1)
                self.assertNotEqual(first["models"][0]["name"],second["models"][0]["name"])
                self.assertNotIn("nextPageToken",second)

    def test_native_gateway_uses_callers_gemini_key_and_model_in_path(self):
        sent = []
        class Conn:
            sock = None
            def request(self, method, path, body=None, headers=None):
                sent.append((method,path,{k.lower():v for k,v in (headers or {}).items()},body))
            def getresponse(self):
                return Reply(200, {"models":[]})
            def close(self):
                pass
        def routes(model,app_type):
            if app_type != "gemini":
                return []
            return [{"id":"fandai","model":model,"base_url":"https://example.test/agy","api_key":"fixture"}]
        with patch.object(gateway,"resolve_upstream_candidates",side_effect=routes), patch.object(gateway,"_open_conn",return_value=Conn()), patch.object(gateway.magpie_optimizer,"load_config",return_value={}):
            status,_ = http_call(gateway.GatewayEngineHandler,"GET","/v1beta/models")
            self.assertEqual(status,401)
            self.assertEqual(sent,[])
            status,_ = http_call(gateway.GatewayEngineHandler,"GET","/v1beta/models?pageSize=2",headers={"x-goog-api-key":"caller-fixture"})
            self.assertEqual(status,200)
            self.assertEqual(sent[-1][:2],("GET","/agy/v1beta/models?pageSize=2"))
            body=b'{"contents":[]}'
            status,_=http_call(gateway.GatewayEngineHandler,"POST","/v1beta/models/gemini-alpha:streamGenerateContent?alt=sse&key=client-placeholder",body)
            self.assertEqual(status,200)
            method,path,headers,out=sent[-1]
            self.assertEqual((method,path,out),("POST","/agy/v1beta/models/gemini-alpha:streamGenerateContent?alt=sse",body))
            self.assertEqual(headers.get("x-goog-api-key"),"client-placeholder")
            self.assertNotIn("authorization",headers)

    def test_full_completion_endpoint_is_not_appended_twice(self):
        calls = []
        class Conn:
            sock = None
            def request(self, method, path, body=None, headers=None):
                calls.append(path)
            def getresponse(self):
                return Reply(200, {"choices":[]})
            def close(self):
                pass
        row={"base_url":"https://api.example.test/agy/v1/chat/completions","api_key":"","id":"fandai","model":"gemini-alpha"}
        with patch.object(gateway,"resolve_upstream_candidates",return_value=[row]), patch.object(gateway,"_open_conn",return_value=Conn()), patch.object(gateway.magpie_optimizer,"load_config",return_value={}):
            status,_=http_call(gateway.GatewayEngineHandler,"POST","/v1/chat/completions",b'{"model":"gemini-alpha"}')
            self.assertEqual(status,200)
            self.assertEqual(calls,["/agy/v1/chat/completions"])

    def test_utf8_and_mask_restore_survive_fragmented_http_response(self):
        class Fragmented(Reply):
            def read1(self, size):
                return self.read(2)
        class Conn:
            sock = None
            def request(self, method, path, body=None, headers=None):
                self.body = json.loads(body)
            def getresponse(self):
                reply = Fragmented(200, {})
                raw = json.dumps(self.body, ensure_ascii=False).encode()
                reply.seek(0)
                reply.write(raw)
                reply.truncate()
                reply.seek(0)
                reply.headers["Content-Length"] = str(len(raw))
                return reply
            def close(self):
                pass
        config = {"privacy_masking":{"enabled":True,"mode":"mask","custom_words":["fixtureword"]}}
        candidates = [{"id":"fake","base_url":"https://example.test","api_key":"","model":"gemini-alpha"}]
        body = {"model":"gemini-alpha","content":"中文 fixtureword"}
        with patch.object(gateway,"resolve_upstream_candidates",return_value=candidates), \
             patch.object(gateway,"_open_conn",return_value=Conn()), \
             patch.object(gateway.magpie_optimizer,"_record_mask_event"), \
             patch.object(gateway.magpie_optimizer,"load_config",return_value=config):
            status,raw = http_call(gateway.GatewayEngineHandler,"POST","/v1/chat/completions",json.dumps(body,ensure_ascii=False).encode())
            self.assertEqual((status,json.loads(raw)),(200,body))
