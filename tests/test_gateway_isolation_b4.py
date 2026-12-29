"""Offline isolated tests for Batch 4 gateway isolation, rollback, intake redaction, and zero-token probes."""

from __future__ import annotations

import ast
import errno
import http.client
import json
import pathlib
import socket
import sys
import threading
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import backend_contracts
import dual_mac_self_heal
import gateway_proxy_engine
import hardware_history
import server
import v2_runtime


def test_gateway_engine_has_no_mutable_dependency_on_management_server() -> None:
    source = (BACKEND / "gateway_proxy_engine.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "server" not in imported
    assert "v2_runtime" not in imported
    assert "v2_operations" not in imported


def test_resolve_gateway_mode_and_port_3425_protection() -> None:
    assert gateway_proxy_engine.resolve_gateway_mode(None, {}) == "embedded"
    assert gateway_proxy_engine.resolve_gateway_mode(None, {"FLEET_GATEWAY_MODE": "standalone"}) == "standalone"
    assert gateway_proxy_engine.resolve_gateway_mode("disabled", {"FLEET_GATEWAY_MODE": "standalone"}) == "disabled"
    with pytest.raises(ValueError, match="invalid_gateway_mode"):
        gateway_proxy_engine.resolve_gateway_mode("invalid-mode", {})

    with pytest.raises(ValueError, match="3425"):
        gateway_proxy_engine.start_gateway_with_ownership("embedded", "127.0.0.1", 3425)

    assert gateway_proxy_engine.main(["--check-bind", "--port", "21003"]) == 0
    with pytest.raises(SystemExit) as exc_info:
        gateway_proxy_engine.main(["--check-bind", "--port", "3425"])
    assert exc_info.value.code == 2


def test_ownership_modes_port_occupied_and_no_silent_fallback(monkeypatch, capsys) -> None:
    # 1. Disabled mode starts nothing.
    disabled = gateway_proxy_engine.start_gateway_with_ownership("disabled", "127.0.0.1", 21003)
    assert disabled["ok"] is True
    assert disabled["ownership"] == "disabled"
    assert disabled["owned"] is False
    assert disabled["server"] is None

    # 2. Standalone mode with healthy external gateway attaches read-only (owned=False) and never starts embedded.
    embedded_binds = 0

    class FakeGatewayServer:
        def __init__(self, addr, _handler):
            nonlocal embedded_binds
            embedded_binds += 1
            self.server_address = addr
            self.shutdown_called = False
            self.closed = False

        def serve_forever(self) -> None:
            return

        def shutdown(self) -> None:
            self.shutdown_called = True

        def server_close(self) -> None:
            self.closed = True

    monkeypatch.setattr(gateway_proxy_engine, "ThreadingGatewayServer", FakeGatewayServer)
    monkeypatch.setattr(
        gateway_proxy_engine,
        "probe_gateway_health",
        lambda host, port, timeout=1.5: {
            "reachable": True,
            "service_match": True,
            "pid": 42424,
            "ownership": "standalone",
            "reason": "ok",
        },
    )
    st_ok = gateway_proxy_engine.start_gateway_with_ownership("standalone", "127.0.0.1", 21003)
    assert st_ok["ok"] is True
    assert st_ok["ownership"] == "external_standalone"
    assert st_ok["owned"] is False
    assert st_ok["external_pid"] == 42424
    assert embedded_binds == 0
    assert gateway_proxy_engine.stop_owned_gateway(st_ok) is False

    # 3. Standalone mode with unavailable external gateway MUST NOT silently fall back to embedded.
    monkeypatch.setattr(
        gateway_proxy_engine,
        "probe_gateway_health",
        lambda host, port, timeout=1.5: {"reachable": False, "service_match": False, "reason": "ConnectionRefusedError"},
    )
    st_fail = gateway_proxy_engine.start_gateway_with_ownership("standalone", "127.0.0.1", 21003)
    assert st_fail["ok"] is False
    assert st_fail["ownership"] == "external_unavailable"
    assert st_fail["reason"] == "standalone_gateway_unavailable"
    assert st_fail["owned"] is False
    assert embedded_binds == 0

    # 4. Embedded mode when port is already occupied reports port_in_use cleanly without killing or stealing.
    def raise_in_use(_addr, _handler):
        raise OSError(errno.EADDRINUSE, "Address already in use")

    monkeypatch.setattr(gateway_proxy_engine, "ThreadingGatewayServer", raise_in_use)
    occ = gateway_proxy_engine.start_gateway_with_ownership("embedded", "127.0.0.1", 21003)
    assert occ["ok"] is False
    assert occ["ownership"] == "port_occupied"
    assert occ["port_occupied"] is True
    assert occ["reason"] == "port_in_use"
    assert occ["owned"] is False

    # Standalone main() also refuses cleanly with exit code 2 on EADDRINUSE.
    rc = gateway_proxy_engine.main(["--host", "127.0.0.1", "--port", "21003"])
    assert rc == 2
    assert "port_in_use" in capsys.readouterr().err

    # 5. Clean rollback to embedded binds & owns instance, and stop_owned_gateway shuts down ONLY owned server.
    monkeypatch.setattr(gateway_proxy_engine, "ThreadingGatewayServer", FakeGatewayServer)
    emb = gateway_proxy_engine.start_gateway_with_ownership("embedded", "127.0.0.1", 21003)
    assert emb["ok"] is True
    assert emb["ownership"] == "embedded"
    assert emb["owned"] is True
    assert getattr(emb["server"], "_fleet_ownership") == "embedded"
    assert gateway_proxy_engine.stop_owned_gateway(emb) is True
    assert emb["server"].shutdown_called is True
    assert emb["server"].closed is True


def test_120_chunk_stream_survives_3_management_restarts_and_chunked_intake(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Checklist 4.1: 120 numbered SSE chunks + 1 end event survive 3 consecutive management restarts."""
    # Prepare isolated fake upstream returning 120 numbered SSE chunks + single [DONE] event.
    restart_events: list[dict[str, bool]] = []
    standalone_handle = {
        "ok": True,
        "mode": "standalone",
        "ownership": "external_standalone",
        "owned": False,
        "server": object(),
        "thread": None,
        "host": "127.0.0.1",
        "port": 21003,
    }

    class FakeUpstreamResponse:
        def __init__(self, on_midstream):
            self.status = 200
            self.reason = "OK"
            self._chunks = [f'data: {{"seq": {idx}}}\n\n'.encode("utf-8") for idx in range(1, 121)]
            self._chunks.append(b"data: [DONE]\n\n")
            self._pos = 0
            self._on_midstream = on_midstream

        def getheaders(self):
            return [("Content-Type", "text/event-stream; charset=utf-8")]

        def getheader(self, name: str, default=None):
            for key, val in self.getheaders():
                if key.lower() == name.lower():
                    return val
            return default

        def read(self, _size: int = 4096) -> bytes:
            if self._pos == 60 and self._on_midstream is not None:
                cb = self._on_midstream
                self._on_midstream = None
                cb()
            if self._pos >= len(self._chunks):
                return b""
            out = self._chunks[self._pos]
            self._pos += 1
            return out

        read1 = read

    class FakeHTTPConn:
        def __init__(self, host, port, timeout=None, context=None):
            self.host = host
            self.port = port
            self.sock = None

        def request(self, method, path, body=None, headers=None):
            self.body = body

        def getresponse(self):
            return FakeUpstreamResponse(on_midstream=_simulate_management_restart)

        def close(self):
            return

    def _simulate_management_restart() -> None:
        # Simulate full management process shutdown + drain + restart while standalone gateway stays untouched.
        db_file = tmp_path / f"hist_{len(restart_events)}.sqlite3"
        writer = hardware_history.HardwareHistoryWriter(db_path=db_file)
        rt = v2_runtime.CockpitV2Runtime(history_writer=writer)
        rt.start()
        monkeypatch.setattr(server.v2_runtime, "RUNTIME", rt)
        monkeypatch.setattr(server.hardware_history, "WRITER", writer)
        fake_srv = types.SimpleNamespace(closed=False, server_close=lambda: setattr(fake_srv, "closed", True))
        res = server._shutdown_cockpit_services(fake_srv, standalone_handle, drain_timeout=2.0)
        assert fake_srv.closed is True
        assert res["drained_runtime"] is True
        assert res["drained_history"] is True
        assert res["stopped_gateway"] is False
        restart_events.append(res)

    monkeypatch.setattr(
        gateway_proxy_engine,
        "resolve_upstream_candidates",
        lambda model, app_type="codex": [
            {
                "id": "isolated-local-upstream",
                "base_url": "http://127.0.0.1:19999",
                "api_key": "dummy-local-key",
                "model": model or "test-model",
                "wire_api": "openai",
            }
        ],
    )
    monkeypatch.setattr(gateway_proxy_engine, "magpie_optimizer", None)
    monkeypatch.setattr(gateway_proxy_engine, "load_cache_optimizer_config", lambda: {})
    monkeypatch.setattr(gateway_proxy_engine.http.client, "HTTPConnection", FakeHTTPConn)
    monkeypatch.setattr(gateway_proxy_engine.proxy_request_logger, "log_request", lambda **_kw: None)

    # Run 3 consecutive streaming rounds (one management restart during each 120-chunk stream).
    for round_idx in range(3):
        payload = json.dumps({"model": "test-model", "stream": True, "messages": [{"role": "user", "content": f"r{round_idx}"}]}).encode("utf-8")
        # Also exercise Transfer-Encoding: chunked fragmented request intake on round 1.
        if round_idx == 1:
            half = len(payload) // 2
            p1, p2 = payload[:half], payload[half:]
            body_wire = (
                f"{len(p1):x}\r\n".encode("ascii") + p1 + b"\r\n"
                + f"{len(p2):x}\r\n".encode("ascii") + p2 + b"\r\n"
                + b"0\r\n\r\n"
            )
            req_headers = (
                b"POST /v1/chat/completions HTTP/1.1\r\n"
                b"Host: 127.0.0.1:21003\r\n"
                b"Content-Type: application/json\r\n"
                b"Transfer-Encoding: chunked\r\n"
                b"Connection: close\r\n\r\n"
            )
        else:
            body_wire = payload
            req_headers = (
                b"POST /v1/chat/completions HTTP/1.1\r\n"
                b"Host: 127.0.0.1:21003\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body_wire)}\r\n".encode("ascii")
                + b"Connection: close\r\n\r\n"
            )

        client, handler_sock = socket.socketpair()
        try:
            client.settimeout(5.0)
            handler_sock.settimeout(5.0)
            srv_stub = types.SimpleNamespace(server_address=("127.0.0.1", 21003), _fleet_ownership="standalone")
            worker = threading.Thread(
                target=gateway_proxy_engine.GatewayEngineHandler,
                args=(handler_sock, ("127.0.0.1", 0), srv_stub),
                daemon=True,
            )
            worker.start()
            client.sendall(req_headers + body_wire)
            client.shutdown(socket.SHUT_WR)
            with http.client.HTTPResponse(client) as resp:
                resp.begin()
                assert resp.status == 200
                stream_text = resp.read().decode("utf-8")
            worker.join(timeout=5.0)
        finally:
            client.close()
            handler_sock.close()

        seqs: list[int] = []
        done_count = 0
        for line in stream_text.splitlines():
            if not line.startswith("data: "):
                continue
            val = line[len("data: ") :].strip()
            if val == "[DONE]":
                done_count += 1
            else:
                seqs.append(json.loads(val)["seq"])
        assert seqs == list(range(1, 121))
        assert done_count == 1

    assert len(restart_events) == 3


def test_log_intake_strips_query_and_redacts_secrets(capsys) -> None:
    handler = types.SimpleNamespace(
        path="/v1beta/models/gemini:generateContent?key=AIzaSySecretKeyValue1234567890&token=secret_tok_999",
        headers={
            "Content-Length": "42",
            "Transfer-Encoding": None,
            "Content-Encoding": None,
        },
    )
    gateway_proxy_engine._log_intake(
        "bad_payload bearer lowercase_secret_token_9999",
        handler,  # type: ignore[arg-type]
        received=12,
        authorization="Bearer SuperSecretToken12345",
        cookie="session=abc",
        password="my-password",
        prompt="private user prompt",
        raw_body="raw-body-data",
        otp="654321",
        note="failed with sk-live-secret123456789",
    )
    err = capsys.readouterr().err
    assert "path=/v1beta/models/gemini:generateContent " in err
    assert "received=12" in err
    assert "[REDACTED]" in err
    for leaked in (
        "AIzaSySecretKeyValue1234567890",
        "secret_tok_999",
        "lowercase_secret_token_9999",
        "SuperSecretToken12345",
        "session=abc",
        "my-password",
        "private user prompt",
        "raw-body-data",
        "654321",
        "sk-live-secret123456789",
    ):
        assert leaked not in err


def test_zero_token_v2_and_port_probe_skip_and_fault_detection(monkeypatch) -> None:
    now = 1765640000.0
    fresh_iso = "2025-12-13T15:33:10+00:00"
    stale_iso = "2025-12-13T15:00:00+00:00"

    def healthy_ports(port: int) -> dict:
        mapping = {
            20002: [{"pid": 1001, "command": "Python"}],
            21003: [{"pid": 1002, "command": "Python"}],
            3425: [{"pid": 1003, "command": "Magpie"}],
        }
        return {"ok": True, "listeners": mapping.get(port, [])}

    # 1. Legacy unupgraded server (404 on /api/v2/summary) skips cleanly without false alarm.
    def legacy_reader(port: int, path: str, timeout: float = 4):
        raise ValueError("http_404")

    skipped = backend_contracts.check_v2_runtime_and_ports_contract(
        reader=legacy_reader,
        port_inspector=healthy_ports,
        now_ts=now,
    )
    assert skipped["ok"] is True
    assert skipped["skipped"] is True
    assert skipped["status"] == "skipped_unupgraded"
    assert skipped["issues"] == []
    assert skipped["gateway_ownership"] == "standalone"

    # 2. Healthy upgraded v2 server passes with 0 issues.
    def _make_summary(*, stale_book: bool = False, hist_gap: bool = False, lat_ms: float = 12.0, event_gaps: int = 0) -> dict:
        sig = lambda val: {  # noqa: E731
            "value": val,
            "unit": "%",
            "source": "book:hardware",
            "sampled_at": fresh_iso,
            "fresh_until": "2025-12-13T15:35:00+00:00",
            "state": "fresh",
        }
        return {
            "ok": True,
            "epoch": "ep-1",
            "cursor": 10,
            "generated_at": fresh_iso,
            "devices": {
                "book": {
                    "host": "book",
                    "reachability": {"device_online": True, "probe_readable": True, "ssh_available": True, "links": {}},
                    "metrics": {"cpu_pct": sig(20.0)},
                    "last_success_at": stale_iso if stale_book else fresh_iso,
                },
                "mini": {
                    "host": "mini",
                    "reachability": {"device_online": True, "probe_readable": True, "ssh_available": True, "links": {}},
                    "metrics": {"cpu_pct": sig(15.0)},
                    "last_success_at": fresh_iso,
                },
            },
            "tasks": {"running_count": 0},
            "gateway": {"in_flight_requests": 0, "today_cost_usd": sig(0.0)},
            "incidents": [],
            "recent_actions": [],
            "history_health": {
                "has_gap": hist_gap,
                "write_failures": 1 if hist_gap else 0,
                "dropped_samples": 0,
                "last_write_latency_ms": lat_ms,
            },
            "event_gaps": event_gaps,
        }

    def healthy_reader(port: int, path: str, timeout: float = 4):
        if path == "/api/v2/summary":
            return _make_summary()
        if path == "/api/v2/operations":
            return {
                "ok": True,
                "revisions": {"book:sleepless": 1},
                "operations": [
                    {
                        "op_id": "op-ok-1",
                        "action": "/api/sleepless/enable",
                        "target": "book",
                        "status": "confirmed",
                        "resource_revision": 1,
                        "observed_at": fresh_iso,
                    }
                ],
            }
        raise ValueError("http_404")

    ok_res = backend_contracts.check_v2_runtime_and_ports_contract(
        reader=healthy_reader,
        port_inspector=healthy_ports,
        now_ts=now,
    )
    assert ok_res["ok"] is True
    assert ok_res["issues"] == []
    assert ok_res["summary_checked"] is True
    assert ok_res["operations_checked"] is True

    # 3. Faults: stale heartbeat, history gap, high latency, event gap, duplicate op_id, stale pending op, multi-listener & 3425 conflict.
    def faulty_ports(port: int) -> dict:
        if port == 21003:
            return {"ok": True, "listeners": [{"pid": 2001, "command": "Python"}, {"pid": 2002, "command": "Python"}]}
        if port == 3425:
            return {"ok": True, "listeners": [{"pid": 2001, "command": "Python"}, {"pid": 2002, "command": "Python"}]}
        return {"ok": True, "listeners": [{"pid": 1001, "command": "Python"}]}

    def faulty_reader(port: int, path: str, timeout: float = 4):
        if path == "/api/v2/summary":
            return _make_summary(stale_book=True, hist_gap=True, lat_ms=3500.0, event_gaps=2)
        if path == "/api/v2/operations":
            return {
                "ok": True,
                "revisions": {},
                "operations": [
                    {
                        "op_id": "op-dup",
                        "action": "/api/sleepless/enable",
                        "target": "book",
                        "status": "unknown",
                        "observed_at": stale_iso,
                        "updated_at": stale_iso,
                    },
                    {
                        "op_id": "op-dup",
                        "action": "/api/sleepless/enable",
                        "target": "book",
                        "status": "confirmed",
                        "observed_at": fresh_iso,
                    },
                ],
            }
        raise ValueError("http_404")

    bad_res = backend_contracts.check_v2_runtime_and_ports_contract(
        reader=faulty_reader,
        port_inspector=faulty_ports,
        now_ts=now,
    )
    assert bad_res["ok"] is False
    expected_issues = {
        "port_multiple_listeners:21003",
        "port_3425_shared_with_gateway",
        "sampling_heartbeat_stale:book",
        "history_write_gap",
        "history_write_latency_high",
        "event_stream_gap",
        "duplicate_operation_id",
        "stale_pending_operations",
    }
    assert expected_issues.issubset(set(bad_res["issues"]))

    # Verify dual_mac_self_heal.check_v2_ops_and_ports delegates cleanly.
    monkeypatch.setattr(backend_contracts, "check_v2_runtime_and_ports_contract", lambda **_kw: ok_res)
    assert dual_mac_self_heal.check_v2_ops_and_ports()["ok"] is True

@pytest.mark.parametrize("name", ["gateway", "guard"])
def test_owned_server_close_waits_for_a_live_stream(name):
    """Deliver the last bytes before shutdown, with no upstream calls or listening ports."""
    import fandai_upload_guard

    started = threading.Event()
    final = threading.Event()
    closing = threading.Event()
    finished = threading.Event()
    server_type = (gateway_proxy_engine.ThreadingGatewayServer if name == "gateway"
                   else fandai_upload_guard.ThreadingGuardServer)

    class Stream:
        def __init__(self, request, address, srv):
            request.sendall(b"first")
            started.set()
            assert final.wait(timeout=4)
            request.sendall(b"last")

    srv = server_type(("127.0.0.1", 0), Stream, bind_and_activate=False)
    peer, accepted = socket.socketpair()
    peer.settimeout(5)

    def close_owned():
        closing.set()
        srv.server_close()
        finished.set()

    try:
        srv.process_request(accepted, ("127.0.0.1", 0))
        assert started.wait(timeout=4)
        assert peer.recv(5) == b"first"
        worker = threading.Thread(target=close_owned)
        worker.start()
        assert closing.wait(timeout=4)
        try:
            assert not finished.wait(timeout=0.12)
        finally:
            final.set()
            worker.join(timeout=4)
        assert finished.is_set()
        assert peer.recv(4) == b"last"
        assert peer.recv(1) == b""
    finally:
        final.set()
        peer.close()
        srv.server_close()
