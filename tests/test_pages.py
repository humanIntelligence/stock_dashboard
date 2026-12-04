import json
from datetime import date, timedelta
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
            self.assertIn(row['id'], state['signalPool'])
            self.assertEqual(state['signalPool'][row['id']]['first'], '2026-11-24')
            self.assertEqual(state['events'][0]['id'], row['id'])
            self.assertEqual(json.loads((out / 'data/charts-2026-11-24.json').read_text())[row['id']][0][4], 2)
            self.assertEqual(json.loads((out / 'data/charts/2026-11-24/SZ000001.json').read_text())[0][4],2)
            html = (out / 'index.html').read_text()
            self.assertIn('content="static"', html)
            self.assertLess(html.index('window.closebookBootstrap='), html.index('async function api'))
            self.assertNotIn('src="static-api.js"', html)
            self.assertIn('window.closebookStaticApi =', html)
            self.assertFalse(list(out.rglob('*.sqlite3')))

    def test_intraday_boards_are_not_counted_as_closing_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'db.sqlite3')
            store.put('hot_preview',{'day':'2026-12-02','boards':{'industry':{'today':[{'name':'测试板块','value':1}]}}})
            hot=store.state('')['hot']
            self.assertTrue(hot['provisional'])
            self.assertEqual(hot['latest'],'2026-12-02')
            self.assertFalse(hot['history'])
            with store.db() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM hot_batches').fetchone()[0],0)

    def test_classification_survives_empty_review_and_records_empty_concepts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=Store(root/'test.sqlite3')
            row=dict(id='SZ000001',name='测试',industry='银行',industries=[],concepts=[],limit=True)
            review=dict(row,industry=None,classificationStatus={'industry':'unavailable','concepts':'unavailable'})
            with store.db() as db:
                db.execute('INSERT INTO batches VALUES (?,?,?)',('2026-12-02','{}',dumps([row])))
                db.execute('INSERT INTO review VALUES (?,?)',(row['id'],dumps(review)))
            store.put('f10_concepts',{row['id']:{'names':[],'asOf':'2026-12-03'}})
            build(root/'test.sqlite3',root/'dist')
            state=json.loads((root/'dist/data/latest.json').read_text())
            classified=state['signalPool'][row['id']]
            self.assertEqual(classified['industries'],['银行'])
            self.assertEqual(classified['classificationStatus'],{'industry':'ready','concepts':'none'})
            self.assertEqual(classified['conceptsAsOf'],'2026-12-03')
            # Export enrichments must not rewrite the dated historical record.
            with store.db() as db:
                stored=json.loads(db.execute('SELECT rows FROM batches').fetchone()[0])[0]
            self.assertNotIn('conceptsAsOf',stored)

    def test_compact_snapshot_preserves_calendar_and_tracks_chart_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);store=Store(root/'db');out=root/'dist'
            days=['2026-11-26','2026-11-27','2026-11-30']
            store.put('calendar',{'days':days})
            row=dict(id='SZ000001',name='测试',industry='银行',concepts=[],trend='up',ma20=10,ma60=9,dataDate=days[-1])
            with store.db() as db:
                db.execute('INSERT INTO batches VALUES (?,?,?)',(days[-1],'{}',dumps([row])))
                db.execute('INSERT INTO review VALUES (?,?)',(row['id'],dumps(row)))
                db.execute('INSERT INTO event_chart VALUES (?,?,?)',(days[-1],row['id'],dumps([[days[-1],9,12,8,10]])))
            build(root/'db',out)
            manifest=json.loads((out/'data/manifest.json').read_text())
            compact=json.loads((out/'data'/manifest['file']).read_text())
            self.assertEqual(compact['version'],manifest['version'])
            self.assertEqual(compact['reviews'],{})
            self.assertEqual(compact['signalPool'][row['id']]['ma20'],10)
            calendar=compact['calendarEncoded'];start=date.fromisoformat(calendar['start'])
            self.assertEqual([(start+timedelta(days=i)).isoformat() for i,v in enumerate(calendar['open']) if v=='1'],days)
            build(root/'db',out)
            self.assertEqual(manifest,json.loads((out/'data/manifest.json').read_text()))
            with store.db() as db:
                db.execute('UPDATE event_chart SET bars=?',(dumps([[days[-1],9,13,8,11]]),))
            build(root/'db',out)
            updated=json.loads((out/'data/manifest.json').read_text())
            self.assertNotEqual(updated['version'],manifest['version'])
