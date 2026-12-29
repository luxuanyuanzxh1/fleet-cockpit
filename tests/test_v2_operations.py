"""Offline isolated tests for Batch 3 unified control coordinator and operation receipts."""

from __future__ import annotations

import http.client
import json
import pathlib
import socket
import sqlite3
import sys
import threading
import types
from contextlib import closing

ROOT = pathlib.Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import backend_contracts
import v2_operations
import v2_runtime
from mini_transport import ProbeUnavailable, UnconfirmedWrite


def _sleepless_ok(active: bool = True, lid: bool = True) -> dict:
    return {
        "ok": True,
        "status": {
            "ok": True,
            "active": active,
            "prefs": {"prevent_lid_sleep": lid, "keep_display": False},
            "power": {"sleep_disabled": lid},
            "mode_label": "合盖防休眠已开" if active else "防休眠已关",
        },
    }


def test_idempotency_conflict_revision_and_concurrent_coalescing(tmp_path: pathlib.Path) -> None:
    rt = v2_runtime.CockpitV2Runtime()
    coord = v2_operations.OperationCoordinator(tmp_path / "ops.sqlite3", on_receipt=rt.record_action_receipt)

    calls: list[dict] = []

    def exec_sleepless(clean_body: dict) -> dict:
        calls.append(dict(clean_body))
        return _sleepless_ok(active=True, lid=True)

    # 1. First execution succeeds with readback verification.
    status, res1 = coord.execute(
        "/api/sleepless/enable",
        {"prevent_lid_sleep": True, "keep_display": False, "source": "v2"},
        exec_sleepless,
        op_id="op-sl-001",
        expected_revision=0,
    )
    assert status == 200
    assert res1["ok"] is True
    assert res1["operation"]["status"] == "confirmed"
    assert res1["operation"]["resource_revision"] == 1
    assert res1["operation"]["verification_basis"] == "causal_receipt_and_fresh_readback"
    assert len(calls) == 1
    assert backend_contracts.validate_v2_operation_receipt(res1)["ok"] is True

    # 2. Same op_id + same params -> idempotent replay without second send.
    status2, res2 = coord.execute(
        "/api/sleepless/enable",
        {"prevent_lid_sleep": True, "keep_display": False, "source": "v2"},
        exec_sleepless,
        op_id="op-sl-001",
        expected_revision=0,
    )
    assert status2 == 200
    assert res2["operation"]["idempotent_replay"] is True
    assert res2["operation"]["status"] == "confirmed"
    assert len(calls) == 1

    # 3. Same op_id + different params -> explicit 409 rejection, zero extra send.
    status3, res3 = coord.execute(
        "/api/sleepless/enable",
        {"prevent_lid_sleep": False, "keep_display": True, "source": "v2"},
        exec_sleepless,
        op_id="op-sl-001",
        expected_revision=1,
    )
    assert status3 == 409
    assert res3["ok"] is False
    assert res3["reason"] == "op_id_conflict"
    assert res3["operation"]["status"] == "rejected"
    assert len(calls) == 1

    # 4. Stale expected_revision -> explicit 409 revision_conflict, zero extra send.
    status4, res4 = coord.execute(
        "/api/sleepless/disable",
        {"reason": "关闭"},
        lambda _b: _sleepless_ok(active=False, lid=False),
        op_id="op-sl-stale",
        expected_revision=0,
    )
    assert status4 == 409
    assert res4["ok"] is False
    assert res4["reason"] == "revision_conflict"
    assert res4["current_revision"] == 1
    assert len(calls) == 1

    # 5. Concurrent dual-window same intent coalesces to a single execution.
    entered = threading.Event()
    release = threading.Event()
    coal_calls = 0

    def slow_disable(_body: dict) -> dict:
        nonlocal coal_calls
        coal_calls += 1
        entered.set()
        release.wait(timeout=3.0)
        return _sleepless_ok(active=False, lid=False)

    results: list[tuple[int, dict]] = []

    def run_win(oid: str) -> None:
        results.append(
            coord.execute(
                "/api/sleepless/disable",
                {"force_lid": True},
                slow_disable,
                op_id=oid,
                expected_revision=1,
            )
        )

    t1 = threading.Thread(target=run_win, args=("op-win-a",))
    t1.start()
    assert entered.wait(timeout=2.0)
    t2 = threading.Thread(target=run_win, args=("op-win-b",))
    t2.start()
    # Wait briefly so t2 registers coalescing before releasing leader.
    threading.Event().wait(0.08)
    release.set()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)
    assert coal_calls == 1
    assert len(results) == 2
    assert all(st == 200 and payload["operation"]["status"] == "confirmed" for st, payload in results)
    coalesced_ops = [payload["operation"] for _, payload in results if payload["operation"].get("coalesced")]
    assert len(coalesced_ops) == 1
    assert coalesced_ops[0]["coalesced_into"] == "op-win-a"

    # 6. Summary recent_actions & SSE contract valid without duplicate op_id rows.
    summary = rt.get_summary()
    assert backend_contracts.validate_v2_summary_contract(summary)["ok"] is True
    op_ids = [item["op_id"] for item in summary["recent_actions"]]
    assert len(op_ids) == len(set(op_ids))
    assert summary["resource_revisions"]["book:sleepless"] == 2


def test_concurrent_different_intent_serializes_and_rejects_stale(tmp_path: pathlib.Path) -> None:
    coord = v2_operations.OperationCoordinator(tmp_path / "ops.sqlite3")
    entered = threading.Event()
    release = threading.Event()
    sent: list[str] = []

    def run_enable(_b: dict) -> dict:
        sent.append("enable")
        entered.set()
        release.wait(timeout=3.0)
        return _sleepless_ok(active=True, lid=True)

    def run_disable(_b: dict) -> dict:
        sent.append("disable")
        return _sleepless_ok(active=False, lid=False)

    out: dict[str, tuple[int, dict]] = {}
    t1 = threading.Thread(
        target=lambda: out.__setitem__(
            "a", coord.execute("/api/sleepless/enable", {"prevent_lid_sleep": True}, run_enable, op_id="op-a", expected_revision=0)
        )
    )
    t1.start()
    assert entered.wait(timeout=2.0)
    t2 = threading.Thread(
        target=lambda: out.__setitem__(
            "b", coord.execute("/api/sleepless/disable", {"force_lid": True}, run_disable, op_id="op-b", expected_revision=0)
        )
    )
    t2.start()
    threading.Event().wait(0.05)
    release.set()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)

    assert sent == ["enable"]
    assert out["a"][0] == 200 and out["a"][1]["operation"]["status"] == "confirmed"
    assert out["b"][0] == 409 and out["b"][1]["reason"] == "revision_conflict"


def test_persistence_failure_blocks_send_completely(tmp_path: pathlib.Path) -> None:
    # Create a regular file where a parent directory would be needed, forcing SQLite connect failure.
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    coord = v2_operations.OperationCoordinator(db_path=None)
    coord._db_path = blocker / "ops.sqlite3"
    coord._configured = True
    coord._schema_ready = False

    called = 0

    def executor(_b: dict) -> dict:
        nonlocal called
        called += 1
        return _sleepless_ok()

    status, res = coord.execute("/api/sleepless/enable", {"prevent_lid_sleep": True}, executor, op_id="op-fail-db")
    assert status == 503
    assert res["ok"] is False
    assert res["reason"] == "persistence_unavailable"
    assert res["operation"]["status"] == "rejected"
    assert res["operation"]["send_attempted"] is False
    assert called == 0


def test_unconfigured_coordinator_never_touches_default_db_and_blocks_send(tmp_path: pathlib.Path, monkeypatch) -> None:
    import server

    fake_default = tmp_path / "must_not_exist" / "v2-operations.sqlite3"
    monkeypatch.setattr(v2_operations, "DEFAULT_DB_PATH", fake_default)
    unconfigured = v2_operations.OperationCoordinator(db_path=None)
    assert unconfigured.is_configured is False
    assert unconfigured.get_all_revisions() == {}
    assert unconfigured.list_recent_operations() == []
    assert unconfigured.get_operation("op-any") is None
    assert unconfigured.reconcile_readonly("op-any") is None
    assert unconfigured.get_resource_revision("book:sleepless") == 0
    assert not fake_default.exists()

    sent = 0

    def should_not_run(_b: dict) -> dict:
        nonlocal sent
        sent += 1
        return _sleepless_ok()

    st, res = unconfigured.execute("/api/sleepless/enable", {"prevent_lid_sleep": True}, should_not_run, op_id="op-unconf")
    assert st == 503
    assert res["ok"] is False
    assert res["reason"] == "persistence_unavailable"
    assert res["operation"]["send_attempted"] is False
    assert sent == 0
    assert not fake_default.exists()

    # Verify server GET /api/v2/operations & /api/v2/operations/{op_id} also respect is_configured=False.
    monkeypatch.setattr(server.v2_operations, "COORDINATOR", unconfigured)

    def _get(path: str) -> tuple[int, dict]:
        head = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:20002\r\nConnection: close\r\n\r\n"
        client, handler_sock = socket.socketpair()
        try:
            client.settimeout(2.0)
            handler_sock.settimeout(2.0)
            client.sendall(head.encode("ascii"))
            client.shutdown(socket.SHUT_WR)
            server.CockpitHandler(handler_sock, ("127.0.0.1", 0), types.SimpleNamespace())
            with http.client.HTTPResponse(client) as resp:
                resp.begin()
                return resp.status, json.loads(resp.read())
        finally:
            client.close()
            handler_sock.close()

    st_list, data_list = _get("/api/v2/operations")
    assert st_list == 200 and data_list == {"ok": True, "revisions": {}, "operations": []}
    st_one, data_one = _get("/api/v2/operations/op-unconf")
    assert st_one == 404 and data_one["reason"] == "operation_not_found"
    assert not fake_default.exists()


def test_case_insensitive_bearer_and_expanded_forbidden_keys_redaction(tmp_path: pathlib.Path) -> None:
    rt = v2_runtime.CockpitV2Runtime()
    db_path = tmp_path / "redact.sqlite3"
    coord = v2_operations.OperationCoordinator(db_path, on_receipt=rt.record_action_receipt)
    secret_lower = "bearer my_lowercase_secret_token_98765"
    st, res = coord.execute(
        "/api/actions/fan-control",
        {"host": "book", "action": "auto_curve"},
        lambda _b: {
            "ok": False,
            "status": "rejected",
            "reason": "unauthorized",
            "message": f"upstream rejected {secret_lower}",
        },
        op_id="op-redact-case",
    )
    assert st == 200
    assert "my_lowercase_secret_token_98765" not in json.dumps(res, ensure_ascii=False)
    assert "[REDACTED]" in res["operation"]["message"]
    rec = coord.get_operation("op-redact-case")
    assert rec is not None
    assert "my_lowercase_secret_token_98765" not in json.dumps(rec, ensure_ascii=False)
    assert b"my_lowercase_secret_token_98765" not in db_path.read_bytes()

    # Directly test v2_runtime.record_action_receipt redacts lowercase bearer + expanded forbidden keys.
    rt.record_action_receipt(
        {
            "op_id": "op-direct-rt",
            "target": "book",
            "status": "failed",
            "message": f"auth header {secret_lower}",
            "otp": "123456",
            "raw_body": "secret-raw-body",
            "session_cookie": "sid=abc",
            "headers": {"Authorization": secret_lower},
            "prompt": "private user prompt",
            "messages": [{"role": "user", "content": "private"}],
            "transcript": "full voice transcript",
            "devices": {
                "book": {
                    "status": "failed",
                    "message": f"err {secret_lower}",
                    "otp": "999999",
                    "prompt": "nested prompt",
                    "transcript": "nested transcript",
                }
            },
        }
    )
    summary = rt.get_summary()
    assert backend_contracts.validate_v2_summary_contract(summary)["ok"] is True
    s_text = json.dumps(summary, ensure_ascii=False)
    for leak in (
        "my_lowercase_secret_token_98765",
        "123456",
        "secret-raw-body",
        "sid=abc",
        "private user prompt",
        "full voice transcript",
        "nested prompt",
        "nested transcript",
    ):
        assert leak not in s_text


def test_inflight_update_failure_does_not_register_coalesce_leader(tmp_path: pathlib.Path, monkeypatch) -> None:
    coord = v2_operations.OperationCoordinator(tmp_path / "race.sqlite3")
    orig_connect = coord._connect
    connect_calls = 0
    observed_registered_before_commit: list[bool] = []

    def flaky_connect():
        nonlocal connect_calls
        connect_calls += 1
        # Call 1: pre-check existing op_id; Call 2: insert accepted; Call 3: update in_flight -> fail!
        if connect_calls == 3:
            observed_registered_before_commit.append(
                "op-fail-inflight" in coord._in_flight_by_op
                or "book:sleepless" in coord._in_flight_by_resource
            )
            raise sqlite3.OperationalError("simulated disk full on in_flight update")
        return orig_connect()

    monkeypatch.setattr(coord, "_connect", flaky_connect)
    sent = 0

    def should_not_send(_b: dict) -> dict:
        nonlocal sent
        sent += 1
        return _sleepless_ok()

    st, res = coord.execute("/api/sleepless/enable", {"prevent_lid_sleep": True}, should_not_send, op_id="op-fail-inflight")
    assert st == 503
    assert res["reason"] == "persistence_unavailable"
    assert sent == 0
    assert observed_registered_before_commit == [False]
    assert "op-fail-inflight" not in coord._in_flight_by_op
    assert "book:sleepless" not in coord._in_flight_by_resource


def test_privacy_redaction_and_whitelist_guard(tmp_path: pathlib.Path) -> None:
    rt = v2_runtime.CockpitV2Runtime()
    db_path = tmp_path / "ops.sqlite3"
    coord = v2_operations.OperationCoordinator(db_path, on_receipt=rt.record_action_receipt)
    sub, _ = rt.broker.subscribe()
    try:
        # Wi-Fi switch receives a password + extraneous secret fields; none may leak into DB, receipt, summary, or SSE.
        status, res = coord.execute(
            "/api/network/switch-wifi",
            {
                "host": "book",
                "ssid": "Office-5G",
                "password": "TopSecretWifiPassword!99",
                "token": "sk-secret-live-token-1234567890",
                "otp_code": "654321",
                "request_body": "private-conversation-content",
            },
            lambda _b: {"ok": True, "host": "book", "ssid": "Office-5G", "verified": True},
            op_id="op-wifi-sec",
        )
        assert status == 200
        assert res["operation"]["status"] == "confirmed"
        assert backend_contracts.validate_v2_operation_receipt(res)["ok"] is True

        summary = rt.get_summary()
        assert backend_contracts.validate_v2_summary_contract(summary)["ok"] is True
        serialized = json.dumps({"receipt": res["operation"], "summary": summary}, ensure_ascii=False)
        for secret in ("TopSecretWifiPassword!99", "sk-secret-live-token", "654321", "private-conversation-content"):
            assert secret not in serialized

        db_raw = db_path.read_bytes()
        for secret_b in (b"TopSecretWifiPassword", b"sk-secret-live-token", b"654321", b"private-conversation-content"):
            assert secret_b not in db_raw

        # Drain SSE action events and assert zero secret leakage.
        events = []
        while True:
            env = sub.next_event(timeout=0.02)
            if env is None:
                break
            events.append(env.format_sse().decode("utf-8"))
        sse_text = "\n".join(events)
        assert "op-wifi-sec" in sse_text
        assert "TopSecretWifiPassword" not in sse_text
        assert "sk-secret-live-token" not in sse_text

        # Non-whitelisted generic command / sensitive OTP route must be explicitly rejected without execution.
        called = 0
        for forbidden_path in ("/api/actions/run-shell", "/api/otp/copy", "/api/bitwarden/unlock"):
            st, rej = coord.execute(forbidden_path, {"cmd": "echo hi"}, lambda _b: {"ok": True})
            assert st == 400
            assert rej["ok"] is False
            assert rej["reason"] == "unsupported_operation"
        assert called == 0
    finally:
        rt.broker.unsubscribe(sub)


def test_unknown_rejection_expired_receipt_and_no_retry(tmp_path: pathlib.Path) -> None:
    now = [2000.0]
    coord = v2_operations.OperationCoordinator(tmp_path / "ops.sqlite3", wall_clock=lambda: now[0])

    # 1. UnconfirmedWrite -> unknown, send count == 1 (never retry/reroute)
    uc_calls = 0

    def raise_unconfirmed(_b: dict) -> dict:
        nonlocal uc_calls
        uc_calls += 1
        raise UnconfirmedWrite("Mini 已尝试下发，结果未知")

    st, res = coord.execute("/api/actions/fan-control", {"host": "mini", "action": "auto_curve"}, raise_unconfirmed, op_id="op-uc")
    assert st == 200
    assert res["ok"] is False
    assert res["operation"]["status"] == "unknown"
    assert uc_calls == 1

    # 2. TimeoutError -> unknown, send count == 1
    to_calls = 0

    def raise_timeout(_b: dict) -> dict:
        nonlocal to_calls
        to_calls += 1
        raise TimeoutError("timed out")

    st, res = coord.execute("/api/actions/fan-control", {"host": "mini", "action": "system"}, raise_timeout, op_id="op-to")
    assert st == 200
    assert res["ok"] is False
    assert res["operation"]["status"] == "unknown"
    assert to_calls == 1

    # 3. Explicit rejection / keychain locked / auth failure -> rejected, no retry, does not bump revision
    rev_before = coord.get_resource_revision("book:sleepless")
    rej_calls = 0

    def return_rejected(_b: dict) -> dict:
        nonlocal rej_calls
        rej_calls += 1
        return {"ok": False, "status": "rejected", "reason": "keychain_locked", "error": "凭据已锁定"}

    st, res = coord.execute("/api/sleepless/enable", {"prevent_lid_sleep": True}, return_rejected, op_id="op-rej")
    assert st == 200
    assert res["ok"] is False
    assert res["operation"]["status"] == "rejected"
    assert rej_calls == 1
    assert coord.get_resource_revision("book:sleepless") == rev_before

    # Auth check failure prevents execution completely (Checklist 3.3).
    auth_exec = 0
    st, res = coord.execute(
        "/api/sleepless/enable",
        {"prevent_lid_sleep": True},
        lambda _b: {"ok": True},
        op_id="op-noauth",
        auth_check=lambda _p, _b: (False, "unauthorized", "缺少权限"),
    )
    assert st == 403
    assert res["reason"] == "unauthorized"
    assert auth_exec == 0
    assert coord.get_operation("op-noauth") is None

    # 4. ProbeUnavailable before write -> explicit failed (not unknown, not confirmed)
    st, res = coord.execute(
        "/api/actions/fan-control",
        {"host": "mini", "action": "boost"},
        lambda _b: (_ for _ in ()).throw(ProbeUnavailable("无探针链路")),
        op_id="op-probe-down",
    )
    assert st == 200
    assert res["ok"] is False
    assert res["operation"]["status"] == "failed"

    # 5. Handler returns ok=True but readback disagrees OR receipt timestamp is expired -> NOT confirmed (unknown)
    st, res = coord.execute(
        "/api/sleepless/prefs",
        {"prevent_lid_sleep": True},
        lambda _b: _sleepless_ok(active=True, lid=False),
        op_id="op-bad-rb",
    )
    assert st == 200
    assert res["ok"] is False
    assert res["operation"]["status"] == "unknown"
    assert res["operation"]["code"] == "unconfirmed_readback"

    st, res = coord.execute(
        "/api/sleepless/enable",
        {"prevent_lid_sleep": True},
        lambda _b: {**_sleepless_ok(active=True, lid=True), "observed_at": 1500.0},
        op_id="op-expired-rb",
    )
    assert st == 200
    assert res["ok"] is False
    assert res["operation"]["status"] == "unknown"
    assert res["operation"]["code"] == "expired_receipt"


def test_restart_recovery_never_replays_and_distinguishes_observed_match(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "restart.sqlite3"
    v2_operations.OperationCoordinator(db_path)
    # Simulate a crash right after write-ahead in_flight persistence before reply was saved.
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(
            """
            INSERT INTO v2_operations (
                op_id, action, domain, target, resource_key, intent_hash, desired_json,
                expected_revision, resource_revision, status, verification_basis, code,
                message, devices_json, coalesced_into, task_id, source,
                recovered_after_restart, send_attempted, created_at, updated_at, observed_at
            ) VALUES (
                'op-crashed-1', '/api/sleepless/enable', 'sleepless', 'book', 'book:sleepless',
                'hash123', '{"op":"enable","prevent_lid_sleep":true}', 0, 0, 'in_flight',
                'write_ahead_accepted', 'accepted', '已受理', NULL, NULL, NULL, 'web',
                0, 1, '2026-12-13T10:00:00+08:00', '2026-12-13T10:00:00+08:00', '2026-12-13T10:00:00+08:00'
            )
            """
        )
        conn.commit()

    # New coordinator instance simulates service restart.
    emitted: list[dict] = []
    coord2 = v2_operations.OperationCoordinator(db_path, on_receipt=emitted.append)
    rec = coord2.get_operation("op-crashed-1")
    assert rec is not None
    assert rec["status"] == "unknown"
    assert rec["recovered_after_restart"] is True
    assert rec["code"] == "recovered_after_restart"
    assert len(emitted) == 1

    # Read-only observation matches desired state -> MUST be 'observed_match' ("当前状态符合预期"), NEVER 'confirmed'!
    observed_calls = 0

    def read_only_observer(_desired: dict) -> dict:
        nonlocal observed_calls
        observed_calls += 1
        return {"ok": True, "active": True, "power": {"sleep_disabled": True}, "prefs": {"prevent_lid_sleep": True}}

    rec_after = coord2.get_operation("op-crashed-1", observe=True, observer=read_only_observer)
    assert rec_after is not None
    assert observed_calls == 1
    assert rec_after["status"] == "observed_match"
    assert rec_after["status"] != "confirmed"
    assert rec_after["verification_basis"] == "observed_state_matches_without_causal_proof"
    assert "当前状态符合预期" in rec_after["message"]

    # Plain read-only query does not trigger resend or observer again once settled.
    rec_again = coord2.get_operation("op-crashed-1", observe=True, observer=read_only_observer)
    assert rec_again["status"] == "observed_match"
    assert observed_calls == 1


def test_dual_host_partial_success_and_all_six_domains(tmp_path: pathlib.Path) -> None:
    coord = v2_operations.OperationCoordinator(tmp_path / "domains.sqlite3")

    # Dual-host fan partial success: Book confirmed, Mini unknown.
    st, res = coord.execute(
        "/api/actions/fan-control",
        {"host": "both", "action": "auto_curve"},
        lambda _b: {
            "ok": True,
            "host": "both",
            "book": {"ok": True, "message": "Book 已切至温控曲线"},
            "mini": {"ok": False, "status": "unknown", "message": "Mini 应答丢失"},
        },
        op_id="op-fan-partial",
    )
    assert st == 200
    op = res["operation"]
    assert op["status"] == "partial"
    assert op["devices"]["book"]["status"] == "confirmed"
    assert op["devices"]["mini"]["status"] == "unknown"

    # Dual-host night-quiet partial success: Book confirmed, Mini failed.
    st, res = coord.execute(
        "/api/night-quiet/apply",
        {"enabled": True, "control_book": True, "control_mini": True},
        lambda _b: {
            "ok": False,
            "enabled": True,
            "book": {"ok": True},
            "mini": {"ok": False, "error": "SSH 不可达"},
        },
        op_id="op-nq-partial",
    )
    assert st == 200
    assert res["operation"]["status"] == "partial"
    assert res["operation"]["devices"]["book"]["status"] == "confirmed"
    assert res["operation"]["devices"]["mini"]["status"] == "failed"

    # Tasks domain preserves task_id linkage.
    st, res = coord.execute(
        "/api/dispatch/approval",
        {"approval_id": "ap-42", "decision": "approve"},
        lambda _b: {"ok": True},
        op_id="op-ap-42",
    )
    assert st == 200
    assert res["operation"]["status"] == "confirmed"
    assert res["operation"]["task_id"] == "ap-42"

    st, res = coord.execute(
        "/api/actions/automation-run",
        {"host": "mini", "kind": "hermes_cron", "raw_id": "daily-check"},
        lambda _b: {"ok": True},
        op_id="op-auto-1",
    )
    assert st == 200
    assert res["operation"]["status"] == "confirmed"
    assert res["operation"]["task_id"] == "daily-check"

    # Gateway domain.
    for path, body, oid in (
        ("/api/magpie/switch-provider", {"app_type": "codex", "provider_id": "fandai"}, "op-gw-1"),
        ("/api/magpie/set-mode", {"app_type": "codex", "effective_mode": "stack", "stack_members": ["fandai"]}, "op-gw-2"),
        ("/api/magpie/profile/apply", {"id": "default"}, "op-gw-3"),
        ("/api/network/wifi-power", {"host": "book", "on": True}, "op-net-1"),
        ("/api/actions/evolution-policy", {"sensitivity": "balanced"}, "op-evo-1"),
    ):
        st, res = coord.execute(path, body, lambda _b: {"ok": True}, op_id=oid)
        assert st == 200
        assert res["operation"]["status"] == "confirmed"


def test_http_readonly_operation_query_and_post_headers(tmp_path: pathlib.Path, monkeypatch) -> None:
    import server

    rt = v2_runtime.CockpitV2Runtime()
    coord = v2_operations.OperationCoordinator(tmp_path / "http_ops.sqlite3", on_receipt=rt.record_action_receipt)
    monkeypatch.setattr(server.v2_runtime, "RUNTIME", rt)
    monkeypatch.setattr(server.v2_operations, "COORDINATOR", coord)
    monkeypatch.setattr(server.sync_evolve_bus.BUS, "emit_change", lambda *a, **kw: {})

    send_count = 0

    def fake_run_action(path: str, body: dict) -> dict:
        nonlocal send_count
        send_count += 1
        assert "op_id" not in body and "expected_revision" not in body
        return _sleepless_ok(active=True, lid=True)

    monkeypatch.setattr(server, "run_action", fake_run_action)

    def _http_req(method: str, path: str, headers: dict | None = None, body: dict | None = None) -> tuple[int, dict]:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else b""
        hdrs = {"Host": "127.0.0.1:20002", "Connection": "close", **(headers or {})}
        if method == "POST":
            hdrs["Content-Type"] = "application/json"
            hdrs["Content-Length"] = str(len(raw))
        head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
        client, handler_sock = socket.socketpair()
        try:
            client.settimeout(2.0)
            handler_sock.settimeout(2.0)
            client.sendall(head.encode("ascii") + raw)
            client.shutdown(socket.SHUT_WR)
            server.CockpitHandler(handler_sock, ("127.0.0.1", 0), types.SimpleNamespace())
            with http.client.HTTPResponse(client) as resp:
                resp.begin()
                return resp.status, json.loads(resp.read())
        finally:
            client.close()
            handler_sock.close()

    # POST with v2 control headers.
    st, data = _http_req(
        "POST",
        "/api/sleepless/enable",
        headers={"X-V2-Operation": "1", "X-Op-Id": "op-http-1", "X-Expected-Revision": "0", "X-Op-Target": "book"},
        body={"prevent_lid_sleep": True},
    )
    assert st == 200
    assert data["ok"] is True
    assert data["operation"]["op_id"] == "op-http-1"
    assert data["operation"]["status"] == "confirmed"
    assert send_count == 1

    # GET /api/v2/operations/{op_id} is strictly read-only and never triggers resend.
    st_get, data_get = _http_req("GET", "/api/v2/operations/op-http-1")
    assert st_get == 200
    assert data_get["ok"] is True
    assert data_get["operation"]["op_id"] == "op-http-1"
    assert data_get["operation"]["status"] == "confirmed"
    assert send_count == 1

    # Missing op_id returns 404.
    st_404, data_404 = _http_req("GET", "/api/v2/operations/op-does-not-exist")
    assert st_404 == 404
    assert data_404["reason"] == "operation_not_found"

    # GET /api/v2/summary includes recent_actions & resource_revisions cleanly.
    st_sum, data_sum = _http_req("GET", "/api/v2/summary")
    assert st_sum == 200
    assert data_sum["resource_revisions"]["book:sleepless"] == 1
    assert any(item["op_id"] == "op-http-1" for item in data_sum["recent_actions"])
    assert backend_contracts.validate_v2_summary_contract(data_sum)["ok"] is True
