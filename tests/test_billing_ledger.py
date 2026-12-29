#!/usr/bin/env python3
import datetime as dt
import http.client
from http.server import ThreadingHTTPServer
import json
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

BACKEND = pathlib.Path(__file__).resolve().parent.parent / "backend"
P62_PS = (pathlib.Path.home() / "Desktop/Workspace/projects/project-0062-个人AI任务中心/integrations/personal-suite")
for p in (str(BACKEND), str(P62_PS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import billing_ledger
import ledger_agent


class BillingLedgerTests(unittest.TestCase):
    def test_catalog_excludes_anthropic_and_includes_grokbot_alipay_and_qinglan(self) -> None:
        ids = {it["id"] for it in billing_ledger.DEFAULT_CATALOG}
        names = " ".join(it["name"] + " " + it["url"] for it in billing_ledger.DEFAULT_CATALOG).lower()
        self.assertEqual(len(billing_ledger.DEFAULT_CATALOG), 4)
        self.assertNotIn("anthropic", ids)
        self.assertNotIn("anthropic", names)
        for removed in ("stockdb", "bitwarden", "shadowrocket-proxy", "cursor", "openai", "deepseek", "kimi", "zhipu", "minimax", "mimo", "dashscope", "google"):
            self.assertNotIn(removed, ids)
        self.assertIn("qinglan", ids)
        self.assertIn("grokbot-alipay", ids)
        self.assertIn("chatgpt-plus", ids)
        self.assertIn("workbuddy", ids)
        grok = next(it for it in billing_ledger.DEFAULT_CATALOG if it["id"] == "grokbot-alipay")
        self.assertIn("支付宝", grok["pay_methods"])
        self.assertTrue(grok["url"].startswith("https://"))

    def test_billing_hub_alerts_custom_subs_and_feishu_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            subs_f = root / "subs.json"
            cache_f = root / "cache.json"
            alert_f = root / "alert.json"
            exp_soon = (dt.date.today() + dt.timedelta(days=2)).isoformat()

            fake_probes = {
                "updated_at": "2026-11-28T23:15:00",
                "ts": 9e9,
                "probes": {
                    "deepseek": {"ok": True, "source": "live_api", "balance": 15.76, "currency": "CNY", "note": "可用"},
                    "kimi": {"ok": True, "source": "live_api", "balance": 81.46, "currency": "CNY", "note": "可用"},
                    "qinglan": {"ok": True, "source": "live_api", "balance": 0.78, "currency": "USD", "note": "累计充值 $1219.50"},
                    "workbuddy": {"ok": True, "source": "local_snapshot", "balance": 1234.97, "currency": "积分", "note": "快照"},
                    "chatgpt_pool": {"ok": True, "source": "local_pool", "balance": None, "note": "1/1 在线"},
                },
            }
            with patch.object(billing_ledger, "SUBS_FILE", subs_f), \
                 patch.object(billing_ledger, "BALANCE_CACHE_FILE", cache_f), \
                 patch.object(billing_ledger, "ALERT_STATE_FILE", alert_f), \
                 patch.object(billing_ledger, "_run_live_probes", return_value=fake_probes):
                saved = billing_ledger.save_subscription({"id": "grokbot-alipay", "expires_at": exp_soon, "warn_days": 5})
                self.assertTrue(saved["ok"])

                bad = billing_ledger.save_subscription({"name": "Bad", "url": "http://insecure.example.com"})
                self.assertFalse(bad["ok"])
                self.assertEqual(bad["reason"], "url_must_be_https")

                custom = billing_ledger.save_subscription({
                    "name": "我的机场",
                    "url": "https://node.example.com/pay",
                    "expires_at": exp_soon,
                    "monthly_cost": 30,
                })
                self.assertTrue(custom["ok"])
                hub = custom["hub"]
                alert_ids = {a["id"] for a in hub["alerts"]}
                self.assertIn("qinglan", alert_ids)
                self.assertIn("grokbot-alipay", alert_ids)
                self.assertAlmostEqual(hub["summary"]["cny_balance_total"], 0.0, places=2)
                self.assertAlmostEqual(hub["summary"]["usd_balance_total"], 0.78, places=2)

                with patch.object(billing_ledger, "feishu_hub_push") as mock_push:
                    mock_push.load_hub_config.return_value = {"app_id": "x"}
                    mock_push.send_card.return_value = {"ok": True, "message_id": "m1"}
                    r1 = billing_ledger.check_and_notify_alerts(force=False)
                    self.assertTrue(r1["sent"])
                    r2 = billing_ledger.check_and_notify_alerts(force=False)
                    self.assertFalse(r2["sent"])
                    self.assertEqual(r2["reason"], "cooldown")

                d = billing_ledger.delete_subscription(custom["id"])
                self.assertTrue(d["ok"])
                self.assertTrue(d["deleted"])

    def test_ledger_add_analytics_csv_dedup_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            db_path = root / "ledger.sqlite3"
            obs_dir = root / "obsidian_ledger"

            with patch.object(ledger_agent, "DEFAULT_DB", db_path), \
                 patch.object(ledger_agent.cl, "get_km_dir", return_value=obs_dir):
                r1 = billing_ledger.add_ledger_entry({"text": "午饭牛肉面 28 微信", "tx_date": "2026-11-28"})
                self.assertTrue(r1["ok"])
                self.assertEqual(r1["amount"], 28.0)
                self.assertEqual(r1["method"], "微信")
                self.assertEqual(r1["category"], "餐饮")

                r2 = billing_ledger.add_ledger_entry({
                    "amount": 200,
                    "direction": "expense",
                    "method": "支付宝",
                    "category": "订阅与AI",
                    "tx_date": "2026-11-28",
                    "note": "青蓝API充值",
                })
                self.assertTrue(r2["ok"])

                csv_sample = "\n".join([
                    "交易时间,交易对方,商品说明,收/支,金额(元),交易单号,支付方式",
                    "2026-11-27 12:10:00,瑞幸咖啡,生椰拿铁,支出,19.90,TX001,花呗",
                    "2026-11-27 18:00:00,公司报销,差旅补贴,收入,120.00,TX002,余额宝",
                    "2026-11-27 12:10:00,瑞幸咖啡,生椰拿铁,支出,19.90,TX001,花呗",
                ])
                imp = billing_ledger.import_ledger_csv(csv_sample, filename="alipay.csv")
                self.assertTrue(imp["ok"])
                self.assertEqual(imp["added"], 2)
                self.assertEqual(imp["deduped"], 1)

                snap = billing_ledger.get_ledger_snapshot(month="2026-11")
                self.assertAlmostEqual(snap["expense_total"], 247.90, places=2)
                self.assertAlmostEqual(snap["income_total"], 120.00, places=2)
                self.assertEqual(snap["count"], 4)
                self.assertEqual(len(snap["daily_series"]), 30)
                self.assertTrue(any(c["category"] == "订阅与AI" for c in snap["by_category"]))
                self.assertTrue(any(m["method"] == "支付宝" for m in snap["by_method"]))
                self.assertTrue((obs_dir / "2026-11.md").is_file())

                first_id = snap["entries"][0]["id"]
                del_res = billing_ledger.delete_ledger_entry(first_id)
                self.assertTrue(del_res["ok"])
                self.assertEqual(del_res["snapshot"]["count"], 3)

    def test_http_get_ledger_route(self) -> None:
        import server
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            db_path = root / "ledger.sqlite3"
            obs_dir = root / "obsidian_ledger"
            with patch.object(ledger_agent, "DEFAULT_DB", db_path), \
                 patch.object(ledger_agent.cl, "get_km_dir", return_value=obs_dir):
                srv = ThreadingHTTPServer(("127.0.0.1", 0), server.CockpitHandler)
                port = srv.server_address[1]
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    conn.request("GET", "/api/ledger")
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(data["ok"])
                    self.assertIn("daily_series", data)
                    conn.close()
                finally:
                    srv.shutdown()
                    srv.server_close()


if __name__ == "__main__":
    unittest.main()
