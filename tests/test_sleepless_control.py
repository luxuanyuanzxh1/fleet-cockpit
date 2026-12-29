"""Exercise the public controller with a temporary home and synthetic macOS commands."""

import importlib.util
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


class MacPower:
    def __init__(self):
        self.setting = 0
        self.fail_setting = None
        self.ignore_setting = None
        self.unreadable = False
        self.battery = "AC Power; 82%"
        self.low_power = 0
        self.writes = []
        self.launches = []

    def output(self, args, **kwargs):
        if args == ["/usr/bin/pmset", "-g", "batt"]:
            return self.battery
        if args != ["/usr/bin/pmset", "-g"]:
            raise AssertionError(args)
        if self.unreadable:
            raise subprocess.TimeoutExpired(args, 2)
        setting = "" if self.setting is None else f" SleepDisabled       {self.setting}\n"
        return f"System-wide power settings:\n{setting}Currently in use:\n lowpowermode  {self.low_power}\n"

    def run(self, args, **kwargs):
        if args == ["/usr/bin/pgrep", "-x", "Sleepless"]:
            return subprocess.CompletedProcess(args, 1)
        if args[:-1] != ["/usr/bin/sudo", "-n", "/usr/bin/pmset", "-a", "disablesleep"]:
            raise AssertionError(args)
        value = int(args[-1])
        self.writes.append(value)
        if self.fail_setting == value:
            return subprocess.CompletedProcess(args, 1)
        if self.ignore_setting != value:
            self.setting = value
        return subprocess.CompletedProcess(args, 0)

    def launch(self, args, **kwargs):
        if args[0] != "/usr/bin/caffeinate":
            raise AssertionError(args)
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = lambda **kw: setattr(proc.poll, "return_value", 0) or 0
        self.launches.append((args, proc))
        return proc


def isolated_module(home, mac):
    with (patch.object(Path, "home", return_value=home), patch.object(threading.Thread, "start"),
          patch.object(subprocess, "check_output", mac.output), patch.object(subprocess, "run", mac.run),
          patch.object(subprocess, "Popen", mac.launch)):
        spec = importlib.util.spec_from_file_location("isolated_sleepless", ROOT / "backend/sleepless_control.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.subprocess = SimpleNamespace(check_output=mac.output, run=mac.run, Popen=mac.launch,
                                            DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired,
                                            SubprocessError=subprocess.SubprocessError)
        return module


class SleeplessTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="sleepless-test-")))
        self.mac = MacPower()
        stack.enter_context(patch.object(threading.Thread, "start"))
        self.module = isolated_module(self.home, self.mac)
        self.ctrl = self.module.CONTROLLER

    def test_legacy_inactive_preferences_do_not_hide_or_claim_system_state(self):
        self.mac.setting = 1
        self.ctrl.update_prefs({"prevent_lid_sleep": False})
        status = self.ctrl.status()
        self.assertFalse(status["active"])
        self.assertIs(status["power"]["sleep_disabled"], True)
        self.assertNotIn("正常休眠", status["mode_label"])
        self.assertIn("来源未确认", status["mode_label"])
        self.ctrl.enable(prevent_lid_sleep=True)
        self.ctrl.disable()
        self.assertEqual(self.mac.writes, [])
        self.assertEqual(self.mac.setting, 1)

    def test_missing_unreadable_or_invalid_setting_stays_unknown(self):
        for value, unreadable in [(None, False), (0, True), (2, False)]:
            with self.subTest(value=value, unreadable=unreadable):
                self.mac.setting, self.mac.unreadable = value, unreadable
                self.assertIsNone(self.ctrl.status()["power"]["sleep_disabled"])
                res = self.ctrl.enable()
                self.assertTrue(res["ok"])
                self.assertIn("未知", res["status"]["mode_label"])
                self.assertTrue(res.get("warning"))
                self.ctrl.disable()
                self.assertEqual(self.mac.writes, [])

    def test_running_lid_switch_releases_only_lid_and_can_reenable(self):
        start = self.ctrl.enable(duration_minutes=30)["status"]
        stopped = self.ctrl.update_prefs({"prevent_lid_sleep": False})
        self.assertEqual(self.mac.writes, [1, 0])
        self.assertTrue(stopped["active"])
        self.assertIs(stopped["power"]["sleep_disabled"], False)
        self.assertFalse(stopped["lid_pmset_applied"])
        self.assertEqual(stopped["expires_at"], start["expires_at"])
        self.assertTrue(self.ctrl.update_prefs({"prevent_lid_sleep": True})["lid_pmset_applied"])
        self.assertEqual(len(self.mac.launches), 1)
        self.ctrl.disable()
        self.assertEqual(self.mac.writes, [1, 0, 1, 0])

    def test_failed_release_is_visible_and_retried_while_inactive(self):
        self.ctrl.enable()
        self.mac.fail_setting = 0
        failed = self.ctrl.disable()
        self.assertFalse(failed["ok"])
        self.assertFalse(failed["status"]["active"])
        self.assertTrue(failed["status"]["lid_pmset_applied"])
        self.assertTrue(failed["status"]["lid_restore_pending"])
        self.assertIn("待恢复", failed["status"]["mode_label"])
        self.mac.fail_setting = None
        self.ctrl._watchdog_tick()
        status = self.ctrl.status()
        self.assertFalse(status["lid_restore_pending"])
        self.assertFalse(status["power"]["sleep_disabled"])
        self.assertEqual(status["stats"]["sessions_count"], 1)

    def test_success_exit_without_system_change_does_not_confirm_rollback(self):
        self.ctrl.enable()
        self.mac.ignore_setting = 0
        self.assertFalse(self.ctrl.disable()["ok"])
        self.assertTrue(self.ctrl.status()["lid_restore_pending"])
        self.mac.ignore_setting = None
        self.assertTrue(self.ctrl.disable()["ok"])
        self.assertFalse(self.ctrl.status()["lid_pmset_applied"])

    def test_unreadable_owned_state_defers_rollback_until_readable(self):
        self.ctrl.enable()
        self.mac.unreadable = True
        self.assertFalse(self.ctrl.disable()["ok"])
        self.assertEqual(self.mac.writes, [1])
        self.mac.unreadable = False
        self.assertTrue(self.ctrl.disable()["ok"])
        self.assertEqual(self.mac.writes, [1, 0])

    def test_live_switch_rollback_failure_retries_during_same_session(self):
        self.ctrl.enable()
        self.mac.fail_setting = 0
        res = self.ctrl.update_prefs({"prevent_lid_sleep": False})
        self.assertFalse(res["ok"])
        self.assertTrue(res["active"])
        self.assertFalse(res["prefs"]["prevent_lid_sleep"])
        self.mac.fail_setting = None
        self.ctrl._watchdog_tick()
        self.assertTrue(self.ctrl.status()["active"])
        self.assertFalse(self.ctrl.status()["lid_pmset_applied"])
        self.ctrl.disable()
        self.assertEqual(self.mac.writes, [1, 0, 0])

    def test_observed_external_off_expires_ownership_before_external_reenable(self):
        self.ctrl.enable()
        self.mac.setting = 0
        self.assertFalse(self.ctrl.status()["lid_pmset_applied"])
        self.mac.setting = 1
        self.ctrl.disable()
        self.assertEqual(self.mac.writes, [1])
        self.assertEqual(self.mac.setting, 1)

    def test_caffeinate_lifetime_is_bound_to_backend_for_timers_and_indefinite(self):
        for minutes in (None, 30):
            self.ctrl.enable(duration_minutes=minutes, keep_display=True, prevent_lid_sleep=False)
            args, proc = self.mac.launches[-1]
            self.assertIn("-w", args)
            self.assertEqual(args[args.index("-w") + 1], str(os.getpid()))
            self.assertIn("-d", args)
            if minutes:
                self.assertEqual(args[args.index("-t") + 1], "1800")
            self.ctrl.disable()
            proc.wait.assert_called()

    def test_inactive_old_preferences_and_history_cannot_authorize_restore(self):
        self.module.STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.module.PREFS_FILE.write_text(json.dumps({"prevent_lid_sleep": True, "lid_pmset_applied": True}))
        self.module.HISTORY_FILE.write_text(json.dumps([{"mode": "合盖防休眠", "duration_sec": 7}]))
        self.mac.setting = 1
        ctrl = self.module.SleeplessController()
        self.assertFalse(ctrl.status()["lid_pmset_applied"])
        ctrl.disable()
        self.assertEqual(self.mac.writes, [])

    def test_enable_and_stop_never_reset_preexisting_flag(self):
        self.mac.setting = 1
        self.ctrl.enable()
        self.ctrl.disable()
        self.assertEqual(self.mac.writes, [])
        self.assertEqual(self.mac.setting, 1)

    def run_crashing_controller(self, operation):
        setup = """
import os, sys
sys.path.insert(0, sys.argv[1])
from test_sleepless_control import MacPower, Path, isolated_module
power = MacPower()
module = isolated_module(Path(sys.argv[2]), power)
"""
        subprocess.run([sys.executable, "-I", "-B", "-c", setup + operation,
                        str(ROOT / "tests"), str(self.home)], check=True)

    def test_restarted_process_recovers_confirmed_owner_and_retries(self):
        self.run_crashing_controller("""
assert module.CONTROLLER.enable()["ok"] and power.writes == [1]
os._exit(0)
""")
        self.mac.setting = 1
        self.mac.fail_setting = 0
        recovered = self.module.SleeplessController()
        self.assertEqual(self.mac.writes, [0])
        self.assertTrue(recovered.status()["lid_restore_pending"])
        self.mac.fail_setting = None
        recovered._watchdog_tick()
        self.assertEqual(self.mac.writes, [0, 0])
        self.assertFalse(recovered.status()["lid_pmset_applied"])

    def test_failed_rollback_receipt_survives_process_exit(self):
        self.run_crashing_controller("""
assert module.CONTROLLER.enable()["status"]["lid_pmset_applied"]
power.fail_setting = 0
assert not module.CONTROLLER.disable()["ok"] and power.setting == 1
os._exit(0)
""")
        self.mac.setting = 1
        recovered = self.module.SleeplessController()
        self.assertEqual(self.mac.writes, [0])
        self.assertFalse(recovered.status()["lid_restore_pending"])
        self.assertTrue(recovered.disable()["ok"])
        self.assertEqual(self.mac.writes, [0])

    def test_crash_after_reset_does_not_authorize_resetting_a_subsequent_external_flag(self):
        self.run_crashing_controller("""
assert module.CONTROLLER.enable()["status"]["lid_pmset_applied"]
def reset_then_die(args, **kwargs):
    result = power.run(args, **kwargs)
    if power.writes == [1, 0] and power.setting == 0:
        os._exit(0)
    return result
module.subprocess.run = reset_then_die
module.CONTROLLER.disable()
raise AssertionError("expected an interrupted reset")
""")
        self.mac.setting = 1
        recovered = self.module.SleeplessController()
        recovered.disable()
        self.assertEqual(self.mac.writes, [])

    def test_crash_during_enable_before_confirmation_leaves_unknown_flag_alone(self):
        self.run_crashing_controller("""
def set_then_die(args, **kwargs):
    result = power.run(args, **kwargs)
    if power.writes == [1] and power.setting == 1:
        os._exit(0)
    return result
module.subprocess.run = set_then_die
module.CONTROLLER.enable()
raise AssertionError("expected an interrupted enable")
""")
        self.mac.setting = 1
        recovered = self.module.SleeplessController()
        self.assertIn("来源未确认", recovered.status()["mode_label"])
        self.assertEqual(self.mac.writes, [])

    def test_unknown_reset_readback_cannot_later_clear_an_external_enable(self):
        self.ctrl.enable()
        def restore_then_lose_readback(args, **kwargs):
            res = self.mac.run(args, **kwargs)
            if args[-1] == "0":
                self.mac.unreadable = True
            return res
        with patch.object(self.module.subprocess, "run", restore_then_lose_readback):
            result = self.ctrl.disable()
        self.assertFalse(result["ok"])
        self.assertTrue(result["status"]["lid_restore_pending"])
        self.mac.unreadable = False
        self.mac.setting = 1
        self.ctrl._watchdog_tick()
        self.assertEqual(self.mac.writes, [1, 0])
        self.assertIn("来源未确认", self.ctrl.status()["mode_label"])

    def test_no_journal_or_invalid_journal_never_permits_untracked_apply(self):
        self.module.STATE_DIR.mkdir(parents=True)
        record = self.module.STATE_DIR / "sleepless_lid.owner"
        for contents in (b"legacy", b"1extra"):
            record.write_bytes(contents)
            res = self.ctrl.enable()
            self.assertTrue(res["warning"])
            self.ctrl.disable()
            self.assertEqual(record.read_bytes(), contents)
        record.unlink()
        with patch.object(self.module.os, "fsync", side_effect=OSError):
            self.assertTrue(self.ctrl.enable()["warning"])
        self.ctrl.disable()
        self.assertEqual(self.mac.writes, [])

    def test_replacement_timer_waits_for_failed_rollback(self):
        self.ctrl.enable(duration_minutes=30)
        self.mac.fail_setting = 0
        self.assertFalse(self.ctrl.enable(duration_minutes=60)["ok"])
        self.assertEqual(len(self.mac.launches), 1)
        self.mac.fail_setting = None
        self.assertTrue(self.ctrl.enable(duration_minutes=60)["ok"])
        self.assertEqual(len(self.mac.launches), 2)
        self.ctrl.disable()

    def test_failed_ownership_confirmation_restores_the_setting(self):
        write = self.ctrl._write_lid_record
        def fail_confirm(marker):
            if marker == self.module.LID_OWNED:
                raise OSError("synthetic unavailable storage")
            write(marker)
        with patch.object(self.ctrl, "_write_lid_record", fail_confirm):
            res = self.ctrl.enable()
        self.assertTrue(res["warning"])
        self.assertTrue(res["status"]["active"])
        self.assertFalse(res["status"]["lid_pmset_applied"])
        self.assertEqual(self.mac.writes, [1, 0])
        self.ctrl.disable()

    def test_caffeinate_termination_error_keeps_process_for_retry(self):
        self.ctrl.enable()
        proc = self.mac.launches[0][1]
        proc.terminate.side_effect = OSError("synthetic termination failure")
        res = self.ctrl.disable()
        self.assertFalse(res["ok"])
        self.assertTrue(res["status"]["active"])
        self.assertEqual(self.mac.writes, [1, 0])
        proc.terminate.side_effect = None
        self.ctrl._watchdog_tick()
        self.assertFalse(self.ctrl.status()["active"])
        self.assertEqual(len(self.mac.launches), 1)
        self.assertEqual(self.ctrl.status()["stats"]["sessions_count"], 1)

    def test_unchanged_low_battery_and_timeout_protection(self):
        self.mac.battery = "Battery Power; 15%"
        self.assertFalse(self.ctrl.enable()["ok"])
        self.mac.battery = "AC Power; 15%"
        self.ctrl.enable(duration_minutes=30)
        self.mac.battery = "Battery Power; 15%"
        self.ctrl._watchdog_tick()
        self.assertFalse(self.ctrl.status()["active"])
        self.mac.battery = "AC Power; 82%"
        status = self.ctrl.enable(duration_minutes=30)["status"]
        with patch.object(self.module.time, "time", return_value=self.ctrl._expires_at + 1):
            self.ctrl._watchdog_tick()
        self.assertIsNotNone(status["expires_at"])
        self.assertFalse(self.ctrl.status()["active"])
        self.assertEqual(self.mac.writes, [1, 0, 1, 0])

    def test_cannot_save_lid_preference_reports_error_and_still_releases_owned_setting(self):
        self.ctrl.enable()
        with patch.object(self.module, "PREFS_FILE", self.module.STATE_DIR):
            res = self.ctrl.update_prefs({"prevent_lid_sleep": False})
        self.assertFalse(res["ok"])
        self.assertIs(res["power"]["sleep_disabled"], False)
        self.assertEqual(self.mac.writes, [1, 0])
        self.ctrl.disable()

    def test_second_controller_cannot_restore_live_owners_flag(self):
        self.ctrl.enable()
        second = self.module.SleeplessController()
        second.disable()
        self.assertEqual(self.mac.writes, [1])
        self.ctrl.disable()
        self.assertEqual(self.mac.writes, [1, 0])

    def test_explicit_force_lid_clears_unowned_system_sleep_disabled(self):
        self.mac.setting = 1
        # Default disable preserves unowned external SleepDisabled=1
        self.assertTrue(self.ctrl.disable()["ok"])
        self.assertEqual(self.mac.setting, 1)
        self.assertEqual(self.mac.writes, [])
        # Explicit user force_lid=True clears it and verifies readback
        res = self.ctrl.disable(reason="侧栏快捷关闭", force_lid=True)
        self.assertTrue(res["ok"])
        self.assertEqual(self.mac.writes, [0])
        self.assertIs(res["status"]["power"]["sleep_disabled"], False)
        self.assertIn("已关", res["status"]["lid_label"])
        # Failure to clear reports error honestly
        self.mac.setting = 1
        self.mac.fail_setting = 0
        failed = self.ctrl.disable(reason="侧栏快捷关闭", force_lid=True)
        self.assertFalse(failed["ok"])
        self.assertIn("拒绝关闭", failed["error"])
        self.assertIs(failed["status"]["power"]["sleep_disabled"], True)


if __name__ == "__main__":
    unittest.main()
