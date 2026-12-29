import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import topology_registry


class TopologyRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_state = topology_registry.STATE_DIR
        self._orig_file = topology_registry.REGISTRY_FILE
        topology_registry.STATE_DIR = pathlib.Path(self._tmp.name)
        topology_registry.REGISTRY_FILE = topology_registry.STATE_DIR / "topology_registry.json"

    def tearDown(self) -> None:
        topology_registry.STATE_DIR = self._orig_state
        topology_registry.REGISTRY_FILE = self._orig_file
        self._tmp.cleanup()

    def test_add_delete_and_restore_builtin(self) -> None:
        res = topology_registry.add_item({
            "lane": "lane-msg",
            "col": 0,
            "kind": "source",
            "label": "TikTok 收藏",
            "sub": "视频自动转写",
            "target": "pipe-bilinote",
        })
        self.assertTrue(res["ok"])
        item_id = res["item"]["id"]
        self.assertEqual(len(topology_registry.get_registry()["items"]), 1)

        del_custom = topology_registry.delete_item(item_id)
        self.assertTrue(del_custom["ok"])
        self.assertTrue(del_custom["removed_custom"])
        self.assertEqual(len(topology_registry.get_registry()["items"]), 0)

        del_builtin = topology_registry.delete_item("in-x")
        self.assertTrue(del_builtin["ok"])
        self.assertFalse(del_builtin["removed_custom"])
        self.assertIn("in-x", topology_registry.get_registry()["hidden_ids"])

        restored = topology_registry.restore_hidden("in-x")
        self.assertTrue(restored["ok"])
        self.assertNotIn("in-x", topology_registry.get_registry()["hidden_ids"])


if __name__ == "__main__":
    unittest.main()
