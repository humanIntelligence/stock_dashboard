import gzip
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from closebook_server import Store, dumps
from scripts.archive_data import archive


class ArchiveTest(unittest.TestCase):
    def test_dates_partial_data_and_database_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source.sqlite3'
            out = root / 'export'
            store = Store(source)
            # Keep the WAL connection open to exercise SQLite backup, not file copying.
            with store.db() as db:
                db.execute('INSERT INTO batches VALUES (?,?,?)',
                    ('2026-11-24', dumps({'published':'2026-11-24T18:20:00+08:00'}), dumps([{'id':'SZ000001','name':'测试'}])))
                db.execute('INSERT INTO event_chart VALUES (?,?,?)',
                    ('2026-11-24', 'SZ000001', dumps([['2026-11-24',1,2,1,2]])))
                db.execute('INSERT INTO hot_batches VALUES (?,?)', ('2026-11-25', dumps({'source':'eastmoney-grid'})))
                db.commit()
                archive(source, out)
            first = out / 'archive/2026-11-24.json.gz'
            before = first.read_bytes()
            payload = json.loads(gzip.decompress(before))
            self.assertEqual(payload['rows'][0]['name'], '测试')
            self.assertEqual(payload['charts']['SZ000001'][0][4], 2)
            self.assertIsNone(payload['hotBoards'])
            other = json.loads(gzip.decompress((out / 'archive/2026-11-25.json.gz').read_bytes()))
            self.assertIsNone(other['rows'])
            self.assertIsNotNone(other['hotBoards'])
            restored = root / 'restored.sqlite3'
            restored.write_bytes(gzip.decompress((out / 'closebook.sqlite3.gz').read_bytes()))
            with sqlite3.connect(restored) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM batches').fetchone()[0], 1)
            # A failed later collection must not invent a new trading-day archive or alter old data.
            store.put('status', {'day':'2026-11-26','state':'failed'})
            archive(source, out)
            self.assertEqual(first.read_bytes(), before)
            index = json.loads((out / 'archive/index.json').read_text())
            self.assertEqual([r['date'] for r in index['dates']], ['2026-11-24','2026-11-25'])
            self.assertFalse((out / 'archive/2026-11-26.json.gz').exists())

    def test_empty_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            Store(root / 'empty.sqlite3')
            archive(root / 'empty.sqlite3', root / 'out')
            self.assertEqual(json.loads((root / 'out/archive/index.json').read_text())['dates'], [])
