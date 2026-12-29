import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import night_quiet_mode
import otp_automator


class OtpAutomatorTests(unittest.TestCase):
    def test_extract_matches_messauto_cases(self):
        samples = [
            ("【招商银行】您的动态密码为 482910，5分钟内有效。", "482910"),
            ("Your OpenAI verification code is 739204. Do not share.", "739204"),
            ("[GitHub] Verification code: 8421-90 for login.", "8421-90"),
            ("【支付宝】校验码/验证码：195823（请勿泄露）", "195823"),
            ("普通通知短信：今天 2026-12-02 天气晴，手机号 10000000000", ""),
        ]
        for text, expected in samples:
            res = otp_automator.extract_verification_code(text)
            if expected:
                self.assertTrue(res["matched"], f"should match: {text}")
                self.assertEqual(res["code"], expected)
            else:
                self.assertFalse(res["matched"], f"should not match: {text}")

    def test_config_update_and_invalid_regex_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            with mock.patch.object(otp_automator, "STATE_DIR", tdp), \
                 mock.patch.object(otp_automator, "STATE_FILE", tdp / "otp.json"), \
                 mock.patch.object(otp_automator, "LOCK_FILE", tdp / "otp.lock"):
                ctrl = otp_automator.OtpAutomator()
                bad = ctrl.update_config({"verification_regex": "[unclosed"})
                self.assertFalse(bad["ok"])
                good = ctrl.update_config({"auto_enter": True, "verification_keywords": "验证码, OTP"})
                self.assertTrue(good["ok"])
                self.assertTrue(good["status"]["config"]["auto_enter"])
                self.assertIn("OTP", good["status"]["config"]["verification_keywords"])


class NightQuietModeTests(unittest.TestCase):
    def test_toggle_and_concurrency_policy_sync(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            shared = tdp / "shared_policy.json"
            with mock.patch.object(night_quiet_mode, "STATE_DIR", tdp), \
                 mock.patch.object(night_quiet_mode, "STATE_FILE", tdp / "nq.json"), \
                 mock.patch.object(night_quiet_mode, "LOCK_FILE", tdp / "nq.lock"), \
                 mock.patch.object(night_quiet_mode, "SHARED_POLICY_FILE", shared), \
                 mock.patch.object(night_quiet_mode, "_apply_book_quiet", return_value={"ok": True, "message": "ok"}) as m_book, \
                 mock.patch.object(night_quiet_mode, "_apply_mini_quiet", return_value={"ok": True, "concurrency_synced": True}) as m_mini:
                res = night_quiet_mode.update_and_apply({
                    "enabled": True,
                    "book_fan_max_pct": 35,
                    "max_ai_concurrency": 2,
                    "max_agent_workers": 1,
                })
                self.assertTrue(res["ok"])
                self.assertTrue(res["enabled"])
                self.assertEqual(res["config"]["book_fan_max_pct"], 35)
                self.assertEqual(res["config"]["max_ai_concurrency"], 2)
                self.assertTrue(shared.exists())
                m_book.assert_called_once()
                m_mini.assert_called_once()

                off = night_quiet_mode.update_and_apply({"enabled": False})
                self.assertTrue(off["ok"])
                self.assertFalse(off["enabled"])


if __name__ == "__main__":
    unittest.main()
