import json
from pathlib import Path
import tempfile
import time
import unittest

from aircon_control.log_storage import APP, MARKER, MIB, LogPolicy, LogStore


class LogStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.stores = []

    def tearDown(self):
        for store in self.stores:
            store.close()
        self.temp.cleanup()

    def store(self, name, **settings):
        policy = LogPolicy(file_bytes=1024, **settings)
        result = LogStore(self.root/name, policy)
        self.stores.append(result)
        return result

    def test_rotation_is_bounded_and_json_lines_stay_complete(self):
        store = self.store('run', backups=2)
        for i in range(100):
            store.write('decisions', dict(id=i, content='x'*80))
        files = list(store.directory.glob('decisions.jsonl*'))
        self.assertEqual(len(files), 3)
        self.assertTrue(all(p.stat().st_size <= 1024 for p in files))
        with store.snapshot_stream('decisions') as snapshots:
            rows = [json.loads(line) for handle, size in snapshots for line in handle.read(size).splitlines()]
        self.assertEqual(rows[-1]['id'], 99)
        self.assertGreater(rows[0]['id'], 0)
        self.assertEqual([r['id'] for r in rows], list(range(rows[0]['id'], 100)))
        with self.assertRaises(ValueError):
            store.write('decisions', {'oversized': 'x'*2000})

    def test_zero_backups_and_download_snapshot_survives_rotation(self):
        store = self.store('run', backups=0)
        store.write('transmissions', {'id': 1, 'content': 'x'*700})
        with store.snapshot_stream('transmissions') as snapshots:
            store.write('transmissions', {'id': 2, 'content': 'x'*700})
            data = b''.join(file.read(size) for file, size in snapshots)
        self.assertEqual(json.loads(data)['id'], 1)
        self.assertEqual(len(list(store.directory.glob('transmissions.jsonl*'))), 1)
        self.assertEqual(store.transmission_page(2)['items'][0]['id'], 2)

    def test_pagination_uses_ids_across_retained_generations(self):
        store = self.store('run')
        for i in range(1, 101):
            store.write('transmissions', {'id': i, 'content': 'x'*100})
        page = store.transmission_page(100, limit=3)
        self.assertEqual([r['id'] for r in page['items']], [100, 99, 98])
        self.assertEqual(page['next_before'], 97)
        self.assertGreater(page['oldest_id'], 1)
        self.assertEqual(page['pruned']+page['retained'], 100)
        older = store.transmission_page(100, before=page['next_before'], limit=3)
        self.assertEqual([r['id'] for r in older['items']], [97, 96, 95])
        self.assertEqual(store.transmission_page(100, before=1)['items'], [])

    def test_age_cleanup_preserves_active_and_unmanaged_directories(self):
        active = self.store('active')
        old = self.store('old')
        old.close()
        unmanaged = self.root/'recordings'
        unmanaged.mkdir()
        (unmanaged/'keep.txt').write_text('preserve')
        for store in (active, old):
            marker = json.loads((store.directory/MARKER).read_text())
            marker['created_at'] = time.time()-10*86400
            (store.directory/MARKER).write_text(json.dumps(marker))
        active.cleanup_if_due()
        self.assertTrue(active.directory.exists())
        self.assertFalse(old.directory.exists())
        self.assertTrue((unmanaged/'keep.txt').exists())

    def test_session_count_cleanup_and_active_admission_guard(self):
        first = self.store('first', max_sessions=2)
        old = self.store('old', max_sessions=2)
        old.close()
        second = self.store('second', max_sessions=2)
        self.assertTrue(first.directory.exists())
        self.assertTrue(second.directory.exists())
        self.assertFalse(old.directory.exists())
        with self.assertRaises(ValueError):
            self.store('third', max_sessions=2)
        self.assertFalse((self.root/'third').exists())

    def test_total_budget_reserves_space_for_active_streams(self):
        reservation = LogPolicy(file_bytes=1024, backups=0).reserved_bytes
        first = self.store('first', backups=0, total_bytes=reservation*2)
        old = self.store('old', backups=0, total_bytes=reservation*2)
        old.write('decisions', {'data': 'x'*800})
        old.close()
        second = self.store('second', backups=0, total_bytes=reservation*2)
        self.assertFalse(old.directory.exists())
        self.assertTrue(first.directory.exists())
        with self.assertRaises(ValueError):
            self.store('third', backups=0, total_bytes=reservation*2)
        actual = sum(p.stat().st_size for p in self.root.rglob('*') if p.is_file())
        self.assertLessEqual(actual, reservation*2)
        self.assertEqual(second.policy.total_bytes, reservation*2)

    def test_invalid_policy_and_snapshot_size(self):
        for settings in [dict(file_bytes=0), dict(backups=-1), dict(retention_days=0),
                         dict(retention_days=float('nan')), dict(total_bytes=100), dict(max_sessions=0)]:
            with self.assertRaises(ValueError):
                LogPolicy(**settings)
        store = self.store('run')
        with self.assertRaises(ValueError):
            store.snapshot('bad/setting_used.json', {})
        with self.assertRaises(ValueError):
            store.snapshot('large_used.json', {'data': 'x'*(MIB+1)})
