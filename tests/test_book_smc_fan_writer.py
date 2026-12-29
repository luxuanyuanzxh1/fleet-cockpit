import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import book_smc_fan_writer


class FakeSMCPort:
    def __init__(self, readings):
        self._readings = iter(readings)

    def read(self, _key):
        return next(self._readings)


class FanReadbackTests(unittest.TestCase):
    def test_waits_for_async_manual_target_readback(self):
        port = FakeSMCPort([1, 4138, 1, 6550])
        book_smc_fan_writer.wait_for_fan_state(port, 1, 6550, timeout=0.02)

    def test_waits_for_async_auto_readback(self):
        port = FakeSMCPort([1, 6550, 0, 0])
        book_smc_fan_writer.wait_for_fan_state(port, 0, None, timeout=0.02)

    def test_auto_readback_allows_retained_last_target(self):
        port = FakeSMCPort([1, 6550, 0, 6550])
        book_smc_fan_writer.wait_for_fan_state(port, 0, None, timeout=0.02)

    def test_reports_mismatch_after_timeout(self):
        port = FakeSMCPort([1, 4138] * 20)
        with self.assertRaisesRegex(RuntimeError, "manual_readback_mismatch"):
            book_smc_fan_writer.wait_for_fan_state(port, 1, 6550, timeout=0)


if __name__ == "__main__":
    unittest.main()
