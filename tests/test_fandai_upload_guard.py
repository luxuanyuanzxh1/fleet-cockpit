import base64
import io
import json
import pathlib
import random
import sys
import unittest
from unittest import mock

from PIL import Image

BACKEND = pathlib.Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

import fandai_upload_guard as guard


def _make_big_png_b64(width: int = 1800, height: int = 1400, seed: int = 1) -> str:
    # Realistic high-entropy RGB PNG (~250-500 KB) that compresses ~8-15x smaller as JPEG
    rng = random.Random(seed)
    raw = bytes(rng.getrandbits(8) for _ in range(width * height * 3 // 16))
    small = Image.frombytes("RGB", (width // 4, height // 4), raw)
    im = small.resize((width, height), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class FandaiUploadGuardTests(unittest.TestCase):
    def test_small_payload_is_byte_identical_passthrough(self) -> None:
        raw = json.dumps(
            {
                "model": "gemini-4-hydrogen",
                "messages": [{"role": "user", "content": "hello world"}],
                "stream": True,
            }
        ).encode("utf-8")
        out, m = guard.optimize_request_body(raw, aggressive=False)
        self.assertEqual(out, raw)
        self.assertEqual(m["changed"], 0)

    def test_large_multi_image_payload_compacts_dramatically_and_preserves_recent_images(self) -> None:
        png_b64 = _make_big_png_b64(1800, 1400, seed=7)
        # Build an oversized OpenAI chat/completions payload with 12 large PNG screenshots (> 2.5 MB)
        msgs = []
        for i in range(12):
            msgs.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"turn {i}"},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{png_b64}"}},
                    ],
                }
            )
        raw = json.dumps({"model": "gemini-4-hydrogen", "messages": msgs}).encode("utf-8")
        # Force compaction even if synthetic PNG is slightly under 1.5MB by temporarily lowering threshold
        with mock.patch.object(guard, "COMPACT_THRESHOLD_BYTES", 100_000), mock.patch.object(
            guard, "TARGET_NORMAL_BYTES", 350_000
        ), mock.patch.object(guard, "SINGLE_IMG_REENCODE_BYTES", 10_000):
            out, m = guard.optimize_request_body(raw, aggressive=False)
        self.assertEqual(m["changed"], 1)
        self.assertLess(len(out), len(raw) * 0.5)
        self.assertGreater(m["reencoded"], 0)
        parsed = json.loads(out.decode("utf-8"))
        # Latest image MUST still be a valid base64 JPEG data URL (not pruned!)
        last_part = parsed["messages"][-1]["content"][1]
        self.assertEqual(last_part["type"], "image_url")
        self.assertTrue(last_part["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    def test_aggressive_408_retry_compaction_prunes_oldest_images(self) -> None:
        png_b64 = _make_big_png_b64(1200, 900, seed=3)
        msgs = [
            {
                "role": "user",
                "content": [{"type": "input_image", "image_url": f"data:image/png;base64,{png_b64}"}],
            }
            for _ in range(8)
        ]
        raw = json.dumps({"model": "gemini-4-hydrogen", "input": msgs}).encode("utf-8")
        with mock.patch.object(guard, "TARGET_AGGRESSIVE_BYTES", 120_000):
            out, m = guard.optimize_request_body(raw, aggressive=True)
        self.assertEqual(m["changed"], 1)
        self.assertGreater(m["pruned"], 0)
        parsed = json.loads(out.decode("utf-8"))
        # Earliest pruned into input_text note, latest preserved as image
        self.assertEqual(parsed["input"][0]["content"][0]["type"], "input_text")
        self.assertEqual(parsed["input"][-1]["content"][0]["type"], "input_image")


if __name__ == "__main__":
    unittest.main()
