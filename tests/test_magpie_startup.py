import pathlib
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'backend'))
import magpie_control as m


class MagpieStartupTests(unittest.TestCase):
    def test_independent_snapshot_sources_run_concurrently_and_are_preserved(self):
        barrier = threading.Barrier(5)
        def source(value):
            def run():
                barrier.wait(timeout=2)
                return value
            return run
        inventory = {'rows': [], 'sources': {}}
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(m, 'MAGPIE_DIR', pathlib.Path(folder)), \
             patch.object(m, '_parse_ls', side_effect=source({})), \
             patch.object(m, '_all_providers', side_effect=source([])), \
             patch.object(m, '_quota', side_effect=source([])), \
             patch.object(m, '_load_usage', side_effect=source([])), \
             patch.object(m, '_library', side_effect=source({'mcp': [], 'skills': [], 'instructions': []})), \
             patch.object(m, '_cached', side_effect=lambda key, fn, ttl=None: fn()), \
             patch.object(m, 'collect_installed_skills', return_value=inventory), \
             patch.object(m, '_proxy_configs', return_value=[]), \
             patch.object(m, '_live_state', return_value={}), \
             patch.object(m, '_model_usage', return_value={}), \
             patch.object(m, '_daily_rollups', return_value=[]):
            result = m.get_full_snapshot()
        self.assertTrue(result['ok'])
        self.assertEqual(result['summary']['skills_total'], 0)
        self.assertEqual(result['providers'], [])

    def test_switching_data_directory_does_not_reuse_a_different_dashboard(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(m, '_CACHE', {}), \
             patch.object(m, '_compute_full_snapshot', side_effect=[
                 {'mcp_servers': ['first']}, {'mcp_servers': ['second']}, {'mcp_servers': []},
             ]) as read:
            first, second = (pathlib.Path(folder) / key for key in ('a', 'b'))
            with patch.object(m, 'MAGPIE_DIR', first):
                self.assertEqual(m.get_full_snapshot()['mcp_servers'], ['first'])
                self.assertEqual(m._cached('library', lambda: 1), 1)
            with patch.object(m, 'MAGPIE_DIR', second):
                self.assertEqual(m.get_full_snapshot()['mcp_servers'], ['second'])
                self.assertEqual(m.get_mcp_servers_snapshot(), ['second'])
                self.assertEqual(m._cached('library', lambda: 2), 2)
                self.assertEqual(read.call_count, 2)
                m.invalidate_cache('full_snapshot')
                self.assertEqual(m.get_full_snapshot()['mcp_servers'], [])
                self.assertEqual(read.call_count, 3)
                self.assertEqual(m._cached('library', lambda: 3), 2)

    def test_skills_snapshot_does_not_load_provider_or_quota(self):
        inventory = {'rows': [{'name': 'fixture', 'description': '', 'directory': 'fixture', 'sources': ['codex']}], 'sources': {'codex': 1}}
        with patch.object(m, '_library', return_value={'skills': []}), \
             patch.object(m, '_cached', side_effect=lambda key, fn, ttl=None: fn()), \
             patch.object(m, 'collect_installed_skills', return_value=inventory), \
             patch.object(m, '_all_providers', side_effect=AssertionError('not needed')), \
             patch.object(m, '_quota', side_effect=AssertionError('not needed')):
            result = m.get_skills_snapshot()
        self.assertEqual(result['skills'][0]['name'], 'fixture')
        self.assertEqual(result['skill_inventory']['installed'], 1)


if __name__ == '__main__':
    unittest.main()
