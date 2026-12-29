import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from transcription_progress import read_progress


def test_receipts_are_minimal_and_stale_work_is_unknown(tmp_path):
    task = 'a' * 32
    row = {'version': 1, 'task': task, 'pid': os.getpid(), 'updated_at': 1000.0,
           'status': 'running', 'stage': 'transcribing', 'completed': 2, 'total': 4,
           'url': 'private-url', 'text': 'private-text'}
    (tmp_path / f'{task}.json').write_text(json.dumps(row))
    live = read_progress(tmp_path, now=1010)
    assert live['tasks'][0]['status'] == 'running'
    assert live['tasks'][0]['completed'] == 2
    assert 'private' not in json.dumps(live)
    assert read_progress(tmp_path, now=1121)['tasks'][0]['status'] == 'unknown'
    with patch('transcription_progress.os.kill', side_effect=ProcessLookupError):
        assert read_progress(tmp_path, now=1010)['tasks'][0]['status'] == 'unknown'
    row.update(status='completed', stage='finished')
    (tmp_path / f'{task}.json').write_text(json.dumps(row))
    assert read_progress(tmp_path, now=1010)['tasks'][0]['status'] == 'completed'


def test_missing_invalid_and_outdated_receipts_are_not_invented(tmp_path):
    assert read_progress(tmp_path / 'missing')['source'] == 'missing'
    (tmp_path / ('b' * 32 + '.json')).write_text('{bad')
    (tmp_path / ('c' * 32 + '.json')).write_text(json.dumps({'status': 'completed'}))
    assert read_progress(tmp_path, now=1000) == {'source': 'ok', 'tasks': []}
