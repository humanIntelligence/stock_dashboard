from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from closebook_server import Collector, Store, analyze, dumps, parse_tencent_bars
from scripts.enrich_history import enrich
from scripts.build_pages import build


class HistoryTest(unittest.TestCase):
    def test_tencent_order_identity_adjustment_and_validation(self):
        day=date(2026,12,3)
        payload={'code':0,'data':{'sz000001':{'hfqday':[['2026-12-03','10','12','13','9','100']]}}}
        bars,adjustment=parse_tencent_bars(payload,'SZ000001',day)
        self.assertEqual(bars,[['2026-12-03',10,13,9,12,100]])
        self.assertEqual(adjustment,'hfq')
        with self.assertRaises(ValueError): parse_tencent_bars(payload,'SZ000002',day)
        payload['data']['sz000001']={'day':[['2026-12-03','10','12','13','9','100']]}
        self.assertEqual(parse_tencent_bars(payload,'SZ000001',day)[1],'none')
        payload['data']['sz000001']['day'][0][3]='11'
        with self.assertRaises(ValueError): parse_tencent_bars(payload,'SZ000001',day)

    def test_outage_falls_back_and_reuses_persisted_series(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'db')
            collector=Collector(store,SimpleNamespace(set_timeout=Mock()),1)
            collector._history_em=Mock(side_effect=TimeoutError('outage'))
            response=Mock()
            response.json.return_value={'code':0,'data':{'sz000001':{'hfqday':[['2026-12-03','10','12','13','9','100']]}}}
            get=Mock(return_value=response)
            with patch.dict('sys.modules',{'akshare.utils':SimpleNamespace(http=SimpleNamespace(get=get))}):
                bars=collector.history('SZ000001',date(2026,12,3),None)
                self.assertEqual(collector.history('SZ000001',date(2026,12,3),None),bars)
            self.assertEqual(get.call_count,1)
            self.assertEqual(store.get('bar_source:SZ000001')['source'],'tencent')

    def test_independent_enrichment_repairs_history_pool_and_exports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);store=Store(root/'db')
            day=date(2026,12,3)
            bars=[[(day-timedelta(days=79-i)).isoformat(),10+i,12+i,9+i,11+i,100] for i in range(80)]
            row=dict(id='SZ000001',name='测试',industry='银行',concepts=[],limit=True,yearHigh=None,close=12,pct=10,trend='pending')
            short=dict(row,id='BJ920025')
            with store.db() as db:
                for stamp,rows in [('2026-12-01',[row]),('2026-12-03',[short])]:
                    db.execute('INSERT INTO batches VALUES (?,?,?)',(stamp,'{}',dumps(rows)))
            def history(code,*args):
                selected=bars if code==row['id'] else bars[-40:]
                with store.db() as db:
                    db.execute('INSERT OR REPLACE INTO bar_cache VALUES (?,?,?)',(code,str(day),dumps(selected)))
                return selected
            collector=SimpleNamespace(store=store,workers=2,history=Mock(side_effect=history))
            result=enrich(collector,day)
            self.assertEqual(result['trends'],1)
            self.assertEqual(result['updated'],2)
            self.assertEqual(collector.history.call_count,2) # Fetch once per stock, reuse across dates.
            with store.db() as db:
                review=json.loads(db.execute('SELECT payload FROM review WHERE id=?',(row['id'],)).fetchone()[0])
                past=json.loads(db.execute('SELECT rows FROM batches WHERE day=?',('2026-12-01',)).fetchone()[0])[0]
            self.assertEqual(review['trend'],'up')
            self.assertEqual(past['ma20'],analyze(bars[:-2],date(2026,12,1))['ma20'])
            self.assertEqual(past['close'],12) # Historical signal quote is not replaced by adjusted prices.
            self.assertIsNone(past['yearHigh'])
            build(root/'db',root/'dist')
            exported=json.loads((root/'dist/data/latest.json').read_text())
            self.assertEqual(exported['signalPool'][row['id']]['trend'],'up')
            self.assertIn('40 根',exported['signalPool'][short['id']]['trendReason'])
            charts=json.loads((root/'dist/data/charts-2026-12-03.json').read_text())
            self.assertEqual(len(charts[row['id']]),60) # Pool stocks absent from today's signals have charts too.
            before=review
            collector.history=Mock(side_effect=TimeoutError('temporary outage'))
            enrich(collector,day)
            with store.db() as db:
                after=json.loads(db.execute('SELECT payload FROM review WHERE id=?',(row['id'],)).fetchone()[0])
            self.assertEqual(after,before)
