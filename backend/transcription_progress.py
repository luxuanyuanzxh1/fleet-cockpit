"""Read the Mini native transcription runner's minimal lifecycle receipts."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time

PROGRESS_DIR = Path.home() / 'Desktop/Workspace/projects/project-0039-BiliNote知识采集与笔记系统/runtime/fleet-progress'
TASK_ID = re.compile(r'^[0-9a-f]{32}$')
STATES = {'running', 'completed', 'failed'}
STAGES = {'starting', 'preparing', 'transcribing', 'archiving', 'finished'}
ERROR_TYPES = {'HTTPError', 'URLError', 'TimeoutError', 'RuntimeError', 'ValueError'}


def read_progress(path=PROGRESS_DIR, now=None):
    now = time.time() if now is None else now
    path = Path(path)
    if not path.is_dir():
        return {'source': 'missing', 'tasks': []}
    try:
        files = sorted(path.glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)[:100]
    except OSError:
        return {'source': 'unreadable', 'tasks': []}
    tasks = []
    for file in files:
        try:
            if not TASK_ID.fullmatch(file.stem) or file.stat().st_size > 4096:
                continue
            row = json.loads(file.read_text(encoding='utf-8'))
            if not isinstance(row, dict) or row.get('task') != file.stem or row.get('status') not in STATES or row.get('stage') not in STAGES:
                continue
            at = row.get('updated_at')
            pid = row.get('pid')
            if type(at) not in (int, float) or not 0 <= now - at <= 86400 or type(pid) is not int or pid <= 0:
                continue
            status = row['status']
            if status == 'running':
                try:
                    os.kill(pid, 0)
                except OSError:
                    status = 'unknown'
                if now - at > 120:
                    status = 'unknown'
            task = {'task': file.stem, 'status': status, 'stage': row['stage'], 'updated_at': at}
            for key in ('completed', 'total', 'batch_index', 'batch_total'):
                value = row.get(key)
                if type(value) is int and 0 <= value <= 100000:
                    task[key] = value
            if row.get('error_type') in ERROR_TYPES:
                task['error_type'] = row['error_type']
            tasks.append(task)
        except (OSError, ValueError, TypeError):
            continue
    return {'source': 'ok', 'tasks': tasks}
