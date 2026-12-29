import json
import pathlib
import tempfile
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import workbench_status as workbench


SAMPLE = """===launchd===
PID	Status	Label
83	0	local.example.web
-	1	local.example.archive
===listeners===
p83
n127.0.0.1:20002
n[::1]:20002
===processes===
83 1-02:10:20
===clock===
1795966200
"""


class WorkbenchStatusTests(unittest.TestCase):
    def setUp(self):
        self.checked_at = 1795966201
        self.sample = workbench.parse_sample(SAMPLE)

    def test_disabled_timers_are_distinct_from_missing_failed_and_running_services(self):
        service = next(s for s in workbench.SERVICES if s.id == "task-intake-book")
        def read(line):
            parsed = workbench.parse_sample(SAMPLE.replace("===listeners===", line + "\n===listeners==="))
            return workbench.build_service_row(service, parsed, self.checked_at, "local")
        off = '"local.hermes.task-intake" => disabled'
        self.assertEqual(read(off)["status"], "disabled")
        self.assertEqual(read("")["status"], "abnormal")
        self.assertEqual(read(off + "\n-\t1\tlocal.hermes.task-intake")["status"], "abnormal")
        self.assertEqual(read(off + "\n83\t0\tlocal.hermes.task-intake")["status"], "running")
        self.assertEqual(read('"local.hermes.task-intake" => enabled')["status"], "abnormal")

    def test_listening_service_uses_the_listener_process_start(self):
        service = workbench.Service("web", "assistant", "示例工作台", "book", "", "overview", port=20002)
        row = workbench.build_service_row(service, self.sample, self.checked_at, "local")
        seconds = 86400 + 2 * 3600 + 10 * 60 + 20
        self.assertEqual(row["status"], "running")
        self.assertEqual(row["pid"], 83)
        self.assertEqual(row["checked_at"], self.checked_at)
        self.assertEqual((row["started_at"], row["uptime_seconds"]), (1795966200 - seconds, seconds))

    def test_only_registered_stockdb_wrapper_can_own_the_reader_child(self):
        stock = next(item for item in workbench.SERVICES if item.id == 'stockdb')
        raw = (SAMPLE.replace('local.example.web', stock.label).replace('n[::1]:20002\n', '').replace('20002', '17989')
               .replace('p83\n', 'p84\ncstockdb-server\n').replace('83 1-02:10:20', '83 1 12:01\n84 83 11:57'))
        def read(text, service=stock):
            return workbench.build_service_row(service, workbench.parse_sample(text), self.checked_at, 'thunderbolt')
        row = read(raw)
        self.assertEqual((row['status'], row['pid'], row['uptime_seconds']), ('running', 84, 717))
        for changed in (raw.replace("84 83", "84 99"), raw.replace("84 83", "89 83 12:00\n84 89"),
                        raw.replace("83 1 12:01\n", ""), raw.replace("cstockdb-server", "cother"),
                        raw.replace("127.0.0.1:17989", "*:17989"),
                        raw.replace("84 83 11:57", "84 83 12:05"), raw.replace("84 83 11:57", ""),
                        raw.replace("===processes===", "p91\ncother\nn127.0.0.1:17989\n===processes===")):
            with self.subTest(text=changed):
                self.assertEqual(read(changed)['status'], 'unknown')
        guard = next(item for item in workbench.SERVICES if item.id == 'quota-guard')
        self.assertEqual(read(raw.replace(stock.label, guard.label).replace('17989', str(guard.port)), guard)['status'], 'unknown')

    def test_current_state_distinguishes_outage_ondemand_and_schedule(self):
        resident = workbench.Service("api", "system", "常驻", "mini", "", "agents", port=21003)
        ondemand = workbench.Service("api", "system", "按需", "mini", "", "agents", port=21003, mode="on-demand")
        scheduled = workbench.Service("archive", "content", "归档", "mini", "", "automations",
                                      label="local.example.archive", mode="scheduled")
        failure_row = workbench.build_service_row(scheduled, self.sample, self.checked_at, "thunderbolt")
        self.assertEqual((failure_row["status"], failure_row["last_exit"]), ("abnormal", 1))
        healthy = workbench.parse_sample(SAMPLE.replace("-\t1\t", "-\t0\t"))
        cases = [(resident, "abnormal"), (ondemand, "idle"), (scheduled, "scheduled")]
        for service, status in cases:
            with self.subTest(status=status):
                row = workbench.build_service_row(service, healthy, self.checked_at, "thunderbolt")
                self.assertEqual(row["status"], status)
                self.assertIsNone(row["started_at"])
                missed = workbench.build_service_row(service, None, self.checked_at, "")
                self.assertEqual(missed["status"], "unknown")
                self.assertIsNone(missed["uptime_seconds"])

    def test_does_not_guess_a_process_start_when_a_port_has_multiple_owners(self):
        sample = workbench.parse_sample(SAMPLE.replace("===processes===", "p84\nn*:20002\n===processes==="))
        service = workbench.Service("web", "assistant", "网页", "book", "", "overview", port=20002)
        row = workbench.build_service_row(service, sample, self.checked_at, "local")
        self.assertEqual(row["status"], "running")
        self.assertIsNone(row["pid"])
        self.assertIsNone(row["started_at"])

    def test_remote_failure_retains_book_and_labels_mini_unknown(self):
        local = subprocess.CompletedProcess([], 0, SAMPLE, "")
        with patch.object(workbench.subprocess, "run", return_value=local), \
             patch.object(workbench.MINI, "read_command", side_effect=ConnectionError):
            result = workbench.collect_runtime()
        book = next(row for row in result["items"] if row["id"] == "cockpit")
        self.assertEqual(book["status"], "running")
        mini = [row for row in result["items"] if row["host"] == "mini"]
        self.assertTrue(mini)
        self.assertTrue(all(row["status"] == "unknown" and row["pid"] is None for row in mini))

    def test_runtime_inventory_tracks_real_hosts_modes_and_valid_links(self):
        by_id = {service.id: service for service in workbench.SERVICES}
        self.assertEqual(len(by_id), len(workbench.SERVICES))
        self.assertNotIn("dsh", by_id)
        self.assertNotIn(7781, {item.port for item in by_id.values()})
        for service in by_id.values():
            self.assertIn(service.tab, {"overview", "agents", "automations", "projects", "fleet",
                                        "gw-providers", "gw-logs", "gw-usage"})
            self.assertIn(service.group, {g[0] for g in workbench.GROUPS})
        self.assertEqual(("book", 21000), (by_id["quant-bridge"].host, by_id["quant-bridge"].port))
        self.assertEqual(("mini", 21000), (by_id["weflow-mini"].host, by_id["weflow-mini"].port))
        self.assertEqual(("mini", 8789), (by_id["quant-data"].host, by_id["quant-data"].port))
        for key in ("orra", "kaoyan-mobile", "mude"):
            self.assertEqual(by_id[key].mode, "on-demand")
        for key in ("evolve-book", "evolve-mini", "task-intake-mini", "content-harvester"):
            self.assertEqual(by_id[key].mode, "scheduled")
        self.assertEqual(by_id["quota-guard"].port, 21005)
        self.assertEqual(by_id["magpie-mini"].host, "mini")
        self.assertEqual(by_id["stockdb"].mode, "resident")

    def test_missing_listener_or_job_output_cannot_report_a_fleet_outage(self):
        api = workbench.Service("web", "assistant", "服务", "book", "", "overview", port=20002)
        job = workbench.Service("job", "content", "定时", "book", "", "automations",
                                label="local.example.archive", mode="scheduled")
        clock, agents, listeners, ages = self.sample
        sparse = (clock, agents, {}, ages)
        self.assertEqual(workbench.build_service_row(api, sparse, self.checked_at, "local")["status"], "unknown")
        self.assertEqual(workbench.build_service_row(job, sparse, self.checked_at, "local")["status"], "abnormal")
        missing_job_table = (clock, {}, listeners, ages)
        self.assertEqual(workbench.build_service_row(job, missing_job_table, self.checked_at, "local")["status"], "unknown")
        self.assertEqual(workbench.build_service_row(api, missing_job_table, self.checked_at, "local")["status"], "running")
        exited_during_poll = (clock, {"local.example.archive": (999, 0)}, listeners, ages)
        self.assertEqual(workbench.build_service_row(job, exited_during_poll, self.checked_at, "local")["status"], "unknown")

    def test_port_alone_cannot_confirm_the_wrong_guard(self):
        service = workbench.Service("quota-guard", "system", "额度保护", "book", "", "gw-usage",
                                    port=20002, label="local.other")
        row = workbench.build_service_row(service, self.sample, self.checked_at, "local")
        self.assertEqual(row["status"], "unknown")
        self.assertIsNone(row["pid"])
        matched = workbench.Service("quota-guard", "system", "额度保护", "book", "", "gw-usage",
                                    port=20002, label="local.example.web")
        self.assertEqual(workbench.build_service_row(matched, self.sample, self.checked_at, "local")["pid"], 83)

    def test_quota_minimal_fields_and_independent_timestamps(self):
        now = self.checked_at
        sample = {"remaining_percent": 0, "resets_at": now + 480, "observed_at": now - 300,
                  "source": "private-source", "bucket_id": "private-id"}
        source = {"enabled": True, "tripped": True, "updated_at": now - 10,
                  "other": "private-context", "windows": {"five_hour": sample, "weekly": sample,
                                                           "extra": sample}}
        with tempfile.TemporaryDirectory() as root:
            path = pathlib.Path(root) / "sample.json"
            self.assertIsNone(workbench.quota_sample(now, path))
            for invalid in ("{", "[]", "null", '{"windows":1}', "x" * 262145):
                path.write_text(invalid)
                self.assertIsNone(workbench.quota_sample(now, path))
            path.write_text(json.dumps(source))
            out = workbench.quota_sample(now, path)
            self.assertEqual(set(out), {"updated_at", "enabled", "tripped", "windows"})
            self.assertEqual(set(out["windows"]), {"five_hour", "weekly"})
            self.assertNotIn("private", json.dumps(out))
            self.assertEqual(out["windows"]["five_hour"]["remaining_percent"], 0)
            self.assertEqual(out["windows"]["five_hour"]["observed_at"], now - 300)
            for field, value in (("remaining_percent", False), ("remaining_percent", -1),
                                 ("remaining_percent", 101), ("remaining_percent", float("nan")),
                                 ("resets_at", now), ("resets_at", None), ("observed_at", now + 120),
                                 ("observed_at", now - 7200)):
                source["windows"]["weekly"] = {**sample, field: value}
                path.write_text(json.dumps(source))
                self.assertEqual(set(workbench.quota_sample(now, path)["windows"]), {"five_hour"})
            for key, bad in (("updated_at", now - 800), ("updated_at", now + 80), ("enabled", 1), ("tripped", "0")):
                path.write_text(json.dumps({**source, key: bad}))
                self.assertIsNone(workbench.quota_sample(now, path))

    def test_bad_catalogue_never_replaces_a_valid_sample(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(workbench, "LOG_FILE", pathlib.Path(folder) / "snapshot.log"), \
                patch.object(workbench, "quota_sample", return_value=None), \
                patch.object(workbench.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, SAMPLE, "")), \
                patch.object(workbench.MINI, "read_command", return_value=(SAMPLE, "thunderbolt")):
            published = workbench.write_runtime_snapshot()
            self.assertEqual(json.loads(workbench.LOG_FILE.read_text()), published)
            self.assertEqual(workbench.LOG_FILE.stat().st_mode & 0o077, 0)
            for change in ({"id": "orra"}, {"name": ""}, {"host": "other"}, {"group": "missing"},
                           {"status": "unobserved"}, {"checked_at": True}):
                invalid = json.loads(workbench.LOG_FILE.read_text())
                invalid["items"][0].update(change)
                with self.subTest(change=change), patch.object(workbench, "collect_runtime", return_value=invalid):
                    with self.assertRaises(ValueError):
                        workbench.write_runtime_snapshot()
                    self.assertEqual(json.loads(workbench.LOG_FILE.read_text()), published)
            self.assertEqual(list(pathlib.Path(folder).iterdir()), [workbench.LOG_FILE])

    def test_time_formats_and_incomplete_probe(self):
        self.assertEqual(workbench.elapsed_seconds("00:04"), 4)
        self.assertEqual(workbench.elapsed_seconds("03:20:05"), 12005)
        self.assertIsNone(workbench.elapsed_seconds("03:60:05"))
        with self.assertRaises(ValueError):
            workbench.parse_sample(SAMPLE.split("===clock===")[0])
