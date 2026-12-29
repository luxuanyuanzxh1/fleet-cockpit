import http.client
import json
import pathlib
import sys
import unittest
from email.message import Message
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))

import model_failover as gateway


class OAuthTransportErrors(unittest.TestCase):
    def test_rejected_proxy_connect_is_reopened_on_same_target_before_post(self):
        first, second = Mock(), Mock()
        first.connect.side_effect = OSError("Tunnel connection failed: 503 Service Unavailable")
        second.getresponse.return_value.status = 429
        second.getresponse.return_value.getheaders.return_value = []
        second.getresponse.return_value.read1.return_value = b""
        handler = Mock(headers=Message())
        with patch.object(gateway, "getproxies", return_value={"https": "http://127.0.0.1:1082"}), \
             patch.object(gateway.http.client, "HTTPSConnection", side_effect=[first, second]) as opener, \
             patch.object(gateway.time, "sleep"), \
             patch.object(gateway.chatgpt_oauth_pool, "select_account",
                          return_value={"access_token": "fixture", "account_id": "test"}) as select, \
             patch.object(gateway.chatgpt_oauth_pool, "record_outcome"), \
             patch.object(gateway.proxy_request_logger, "log_request"):
            result = gateway._proxy_via_chatgpt_oauth_pool(handler, {}, "gpt-6.2-sol", "probe")
        self.assertEqual(result, (True, 429, b""))
        self.assertEqual([call.args for call in opener.call_args_list], [("127.0.0.1", 1082)] * 2)
        for connection in (first, second):
            connection.set_tunnel.assert_called_once_with("chatgpt.com", 443)
            connection.close.assert_called_once()
        first.request.assert_not_called()
        second.request.assert_called_once()
        select.assert_called_once()

    def test_proxy_connect_does_not_reopen_when_proxy_returns_407(self):
        proxy = Mock()
        proxy.connect.side_effect = OSError("Tunnel connection failed: 407 Proxy Authentication Required")
        with patch.object(gateway, "getproxies", return_value={"https": "http://127.0.0.1:1082"}), \
             patch.object(gateway.http.client, "HTTPSConnection", return_value=proxy) as opener:
            with self.assertRaises(OSError):
                gateway._connect_external_https("chatgpt.com")
        opener.assert_called_once()
        proxy.close.assert_called_once()

    def test_persistent_proxy_connect_503_records_status_with_no_model_send(self):
        connections = [Mock(), Mock(), Mock()]
        for connection in connections:
            connection.connect.side_effect = OSError("Tunnel connection failed: 503 Service Unavailable")
        handler = Mock(headers=Message())
        with patch.object(gateway, "getproxies", return_value={"https": "http://127.0.0.1:1082"}), \
             patch.object(gateway.http.client, "HTTPSConnection", side_effect=connections) as opener, \
             patch.object(gateway.time, "sleep"), \
             patch.object(gateway.chatgpt_oauth_pool, "select_account",
                          return_value={"access_token": "fixture", "account_id": "test"}), \
             patch.object(gateway.proxy_request_logger, "log_request") as log:
            sent, status, body = gateway._proxy_via_chatgpt_oauth_pool(handler, {}, "gpt-6.2-sol", "probe")
        self.assertFalse(sent)
        self.assertEqual(status, 502)
        self.assertIn("proxy_connect_http_503", json.loads(body)["error"]["message"])
        self.assertIn("proxy_connect_http_503", log.call_args.kwargs["error_message"])
        self.assertEqual(opener.call_count, 3)
        for connection in connections:
            connection.request.assert_not_called()
            connection.close.assert_called_once()

    def test_connect_failure_and_unknown_delivery_get_distinct_receipts(self):
        for phase, failure, status, code in (
            ("connect", ConnectionRefusedError, 502, "transport_connection_failed"),
            ("request", BrokenPipeError, 502, "delivery_unknown"),
            ("getresponse", TimeoutError, 504, "delivery_unknown"),
        ):
            with self.subTest(phase=phase):
                connection = Mock(sock=None)
                getattr(connection, phase).side_effect = failure("raw detail")
                handler = SimpleNamespace(headers=Message())
                account = {"access_token": "fixture", "account_id": "test"}
                with patch.object(gateway, "DIRECT_ROUTE_ONLY", True), \
                     patch.object(gateway.chatgpt_oauth_pool, "select_account", return_value=account), \
                     patch.object(gateway, "_connect_external_https", return_value=connection) as opener, \
                     patch.object(gateway.proxy_request_logger, "log_request") as log:
                    if phase == "connect":
                        opener.side_effect = failure("raw detail")
                    sent, response_status, body = gateway._proxy_via_chatgpt_oauth_pool(
                        handler, {"model": "gpt-6.2-sol"}, "gpt-6.2-sol", "session-fixture"
                    )
                self.assertFalse(sent)
                self.assertEqual(response_status, status)
                self.assertEqual(json.loads(body)["error"]["code"], code)
                self.assertEqual(opener.call_count, 1)
                self.assertEqual(connection.request.call_count, int(phase != "connect"))
                self.assertEqual(log.call_count, 1)
                self.assertEqual(log.call_args.kwargs["session_id"], "session-fixture")
                self.assertIn(code, log.call_args.kwargs["error_message"])
                self.assertNotIn("raw detail", log.call_args.kwargs["error_message"])

    def test_headers_already_sent_and_stream_closes_without_resubmission(self):
        connection = Mock(sock=None)
        upstream = connection.getresponse.return_value
        upstream.status = 200
        upstream.getheaders.return_value = []
        upstream.read1.side_effect = http.client.IncompleteRead(b"", 5)
        handler = Mock(headers=Message())
        with patch.object(gateway, "DIRECT_ROUTE_ONLY", True), \
             patch.object(gateway.chatgpt_oauth_pool, "select_account",
                          return_value={"access_token": "fixture", "account_id": "test"}), \
             patch.object(gateway, "_connect_external_https", return_value=connection) as opener, \
             patch.object(gateway.proxy_request_logger, "log_request") as log:
            result = gateway._proxy_via_chatgpt_oauth_pool(
                handler, {"model": "gpt-6.2-sol"}, "gpt-6.2-sol", "session-fixture"
            )
        self.assertEqual(result, (False, 502, b""))
        self.assertTrue(handler.close_connection)
        self.assertEqual(opener.call_count, 1)
        self.assertEqual(connection.request.call_count, 1)
        self.assertIn("stream_interrupted:read_body", log.call_args.kwargs["error_message"])
