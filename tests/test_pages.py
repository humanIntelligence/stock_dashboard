import json
from pathlib import Path
import tempfile
import unittest
from scripts.build_pages import build
from closebook_server import Store, dumps


class PagesTest(unittest.TestCase):
    def test_empty_and_historical_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / 'test.sqlite3'
            out = root / 'dist'
            build(db, out)
            state = json.loads((out / 'data/latest.json').read_text())
            self.assertEqual(state['rows'], [])
            self.assertIn('等待首次', state['status']['message'])
            store = Store(db)
            row = dict(id='SZ000001', name='测试', limit=True, industry='银行', concepts=[])
            with store.db() as conn:
                conn.execute('INSERT INTO batches VALUES (?,?,?)', ('2026-11-24', '{}', dumps([row])))
                conn.execute('INSERT INTO event_chart VALUES (?,?,?)', ('2026-11-24', row['id'], dumps([['2026-11-24',1,2,1,2]])))
            Store(db)
            build(db, out)
            state = json.loads((out / 'data/latest.json').read_text())
            self.assertEqual(state['date'], '2026-11-24')
            self.assertEqual(state['pool'], {})
            self.assertEqual(state['events'][0]['id'], row['id'])
            self.assertEqual(json.loads((out / 'data/charts-2026-11-24.json').read_text())[row['id']][0][4], 2)
            html = (out / 'index.html').read_text()
            self.assertIn('content="static"', html)
            self.assertLess(html.index('src="static-api.js"'), html.index('async function api'))
            self.assertFalse(list(out.rglob('*.sqlite3')))
