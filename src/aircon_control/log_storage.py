"""Bounded JSONL logs and cleanup of explicitly owned, inactive sessions only."""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from . import file_lock as fcntl
import json
import math
import os
from pathlib import Path
import shutil
import threading
import time
import tempfile

MIB = 1024 * 1024
STREAMS = ('decisions', 'scheduled_events', 'adapter_events', 'transmissions')
MARKER = '.aircon-session.json'
APP = 'smart-aircon-control.logs.v1'
SNAPSHOT_BUDGET = MIB - 4096


@dataclass(frozen=True)
class LogPolicy:
    file_bytes: int = 5 * MIB
    backups: int = 2
    total_bytes: int = 200 * MIB
    retention_days: float = 7
    max_sessions: int = 20
    cleanup_seconds: float = 60

    def __post_init__(self):
        for name in ('file_bytes', 'backups', 'total_bytes', 'max_sessions'):
            if type(getattr(self, name)) is not int:
                raise ValueError(f'{name} must be an integer')
        if self.file_bytes < 1024 or not 0 <= self.backups <= 20 or self.max_sessions < 1:
            raise ValueError('Invalid file size, backup count or session count')
        if self.total_bytes < self.reserved_bytes:
            raise ValueError('Total log budget must cover one active session including snapshots')
        if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0
               for v in (self.retention_days, self.cleanup_seconds)):
            raise ValueError('Retention and cleanup intervals must be positive and finite')

    @property
    def reserved_bytes(self):
        return len(STREAMS) * self.file_bytes * (self.backups + 1) + MIB


class LogStore:
    def __init__(self, directory, policy=None):
        self.policy = policy or LogPolicy()
        self.directory = Path(directory).absolute()
        self.root = self.directory.parent
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.handles = {}
        self.closed = False
        self.snapshot_bytes = 0
        self.deleted_sessions = 0
        self.last_cleanup = None
        self.next_cleanup = 0.
        # A root lock makes admission and cleanup atomic across multiple servers.
        self.root_lock = (self.root/'.aircon-log-cleanup.lock').open('a+b')
        self.active_lock = None
        try:
            with self._root_guard():
                if self.directory.exists():
                    raise FileExistsError(self.directory)
                self._cleanup(admit=True)
                self.directory.mkdir()
                self.active_lock = (self.directory/'.active.lock').open('a+b')
                fcntl.flock(self.active_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                marker = dict(app=APP, created_at=time.time(), reserved_bytes=self.policy.reserved_bytes)
                (self.directory/MARKER).write_text(json.dumps(marker))
            for stream in STREAMS:
                self.handles[stream] = self._path(stream).open('ab', buffering=0)
            self.snapshot('log_policy_used.json', asdict(self.policy))
        except Exception:
            self.close()
            raise

    @contextmanager
    def _root_guard(self):
        fcntl.flock(self.root_lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(self.root_lock, fcntl.LOCK_UN)

    def _path(self, stream, generation=0):
        if stream not in STREAMS:
            raise ValueError('Unknown log stream')
        return self.directory/(stream+'.jsonl'+(f'.{generation}' if generation else ''))

    def snapshot(self, name, value):
        if Path(name).name != name or not name.endswith('_used.json'):
            raise ValueError('Invalid snapshot name')
        data = json.dumps(value, indent=2, allow_nan=False).encode()
        with self.lock:
            path = self.directory/name
            prior = path.stat().st_size if path.exists() else 0
            if self.snapshot_bytes-prior+len(data) > SNAPSHOT_BUDGET:
                raise ValueError('Configuration snapshots exceed the reserved budget')
            path.write_bytes(data)
            self.snapshot_bytes += len(data)-prior

    def write(self, stream, record):
        data = (json.dumps(record, allow_nan=False)+'\n').encode()
        if len(data) > self.policy.file_bytes:
            raise ValueError('Single log record exceeds configured file size')
        with self.lock:
            handle = self.handles[stream]
            if handle.tell()+len(data) > self.policy.file_bytes:
                handle.close()
                last = self._path(stream, self.policy.backups)
                if last.exists():
                    last.unlink()
                for generation in range(self.policy.backups-1, 0, -1):
                    path = self._path(stream, generation)
                    if path.exists():
                        path.rename(self._path(stream, generation+1))
                if self.policy.backups:
                    self._path(stream).rename(self._path(stream, 1))
                handle = self._path(stream).open('wb', buffering=0)
                self.handles[stream] = handle
            handle.write(data)

    @contextmanager
    def snapshot_stream(self, stream):
        """Open retained generations atomically; readers survive a later rotation."""
        files = []
        try:
            with self.lock:
                for generation in range(self.policy.backups, -1, -1):
                    path = self._path(stream, generation)
                    if path.exists():
                        if os.name == 'nt':
                            # Windows cannot unlink an open log during rotation. Snapshot a
                            # bounded generation while holding the same writer lock.
                            handle = tempfile.SpooledTemporaryFile(max_size=MIB)
                            with path.open('rb') as source:
                                shutil.copyfileobj(source, handle)
                        else:
                            handle = path.open('rb')
                        size = handle.seek(0, 2)
                        handle.seek(0)
                        files.append((handle, size))
            yield files
        finally:
            for handle, _ in files:
                handle.close()

    def transmission_page(self, total, before=None, limit=50):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('limit must be between 1 and 100')
        before = total if before is None else before
        if type(before) is not int or not 0 <= before <= total:
            raise ValueError('Invalid log cursor')
        from collections import deque
        selected = deque(maxlen=limit)
        retained, oldest = 0, None
        with self.snapshot_stream('transmissions') as files:
            for handle, size in files:
                while handle.tell() < size:
                    row = json.loads(handle.readline())
                    if row['id'] > total:
                        continue
                    retained += 1
                    oldest = row['id'] if oldest is None else oldest
                    if row['id'] <= before:
                        selected.append(row)
        rows = list(selected)[::-1]
        next_before = rows[-1]['id']-1 if rows and oldest is not None and rows[-1]['id'] > oldest else None
        return dict(items=rows, total=total, retained=retained, pruned=total-retained,
                    oldest_id=oldest, next_before=next_before)

    def cleanup_if_due(self):
        if time.monotonic() < self.next_cleanup:
            return
        with self._root_guard():
            self._cleanup()
        self.next_cleanup = time.monotonic()+self.policy.cleanup_seconds

    def _cleanup(self, admit=False):
        now = time.time()
        active_bytes = self.policy.reserved_bytes if admit else 0
        active_count = 1 if admit else 0
        inactive = []
        held = []
        try:
            for folder in self.root.iterdir():
                if folder.is_symlink() or not folder.is_dir():
                    continue
                try:
                    marker = json.loads((folder/MARKER).read_text())
                    if marker.get('app') != APP or type(marker['created_at']) not in (int, float) or type(marker['reserved_bytes']) is not int or marker['reserved_bytes'] <= 0:
                        continue
                    # Never create a missing lock file in a folder being inspected.
                    handle = (folder/'.active.lock').open('r+b')
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    active_count += 1
                    active_bytes += marker['reserved_bytes']
                    handle.close()
                    continue
                held.append(handle)
                size = sum(p.stat().st_size for p in folder.rglob('*') if p.is_file() and not p.is_symlink())
                inactive.append((marker['created_at'], folder, size))
            # Refuse another server rather than delete an active session to make room.
            if active_bytes > self.policy.total_bytes or active_count > self.policy.max_sessions:
                if admit:
                    raise ValueError('Active log sessions exhaust the log budget; stop another server or increase limits')
                return
            total = active_bytes+sum(row[2] for row in inactive)
            count = active_count+len(inactive)
            for created, folder, size in sorted(inactive):
                expired = now-created > self.policy.retention_days*86400
                if expired or total > self.policy.total_bytes or count > self.policy.max_sessions:
                    if os.name == 'nt':
                        # Root admission lock excludes other cleaners, and new stores
                        # cannot reopen an existing session directory.
                        for handle in held:
                            if Path(handle.name).parent == folder:
                                handle.close()
                    shutil.rmtree(folder)
                    total -= size
                    count -= 1
                    self.deleted_sessions += 1
            self.last_cleanup = datetime.now(timezone.utc).isoformat()
        finally:
            for handle in held:
                handle.close()

    def state(self):
        return dict(policy=asdict(self.policy), active_session_budget_bytes=self.policy.reserved_bytes,
                    deleted_sessions=self.deleted_sessions, last_cleanup=self.last_cleanup,
                    scope='managed_sessions_only')

    def close(self):
        if self.closed:
            return
        self.closed = True
        for handle in self.handles.values():
            handle.close()
        if self.active_lock is not None:
            self.active_lock.close()
        self.root_lock.close()
