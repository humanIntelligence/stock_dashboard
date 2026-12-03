from datetime import date, datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from types import SimpleNamespace
from closebook_server import CN, Store, Collector, parse_limit_pool
from scripts.update_data import closed_session, backfill


class UpdateTest(unittest.TestCase):
    def test_delayed_run_weekend_and_before_close(self):
        days = ['2026-11-26', '2026-11-27', '2026-11-30']
        for dt, expected in [('2026-11-28T03:31', '2026-11-27'), ('2026-11-30T14:20','2026-11-27'), ('2026-11-30T15:05','2026-11-30'),
                             ('2026-11-29T18:20','2026-11-27'), ('2026-11-30T18:20','2026-11-30')]:
            self.assertEqual(closed_session(days, datetime.fromisoformat(dt).replace(tzinfo=CN)).isoformat(), expected)
        self.assertEqual(closed_session(['2026-09-30','2026-10-09'], datetime(2026,10,7,19,tzinfo=CN)), date(2026,9,30))

    def test_backfill_never_uses_current_rankings(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'db.sqlite3')
            collector = Mock(store=store)
            collector.limit_pool.return_value = {'SZ000001':dict(name='测试',close=12,pct=10)}
            collector.history.return_value = [['2026-11-27',10,12,10,12,100]]
            self.assertEqual(backfill(collector,date(2026,11,27)), 'partial')
            state = store.state('')
            self.assertEqual(state['rows'][0]['close'], 12)
            self.assertIsNone(state['rows'][0]['yearHigh'])
            self.assertFalse(state['report']['highReady'])
            self.assertEqual(state['status']['state'],'partial')
            collector.high_pool.assert_not_called()
            collector.refresh_hot.assert_not_called()
            collector.catalogs.assert_not_called()
            self.assertEqual(backfill(collector,date(2026,11,27)), 'ok')
            self.assertEqual(collector.limit_pool.call_count,1)

    def test_empty_historical_response_does_not_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp) / 'db.sqlite3')
            collector=Mock(store=store)
            collector.limit_pool.return_value={}
            with self.assertRaises(RuntimeError): backfill(collector,date(2026,11,27))
            self.assertEqual(store.state('')['dates'],[])

    def test_history_outage_still_publishes_signals(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp) / 'db.sqlite3')
            collector=Mock(store=store)
            collector.limit_pool.return_value={f'SZ{i:06}':dict(name='测试',close=12,pct=10) for i in range(30)}
            collector.history.side_effect=TimeoutError('source unavailable')
            backfill(collector,date(2026,11,27))
            state=store.state('')
            self.assertEqual(len(state['rows']),30)
            self.assertLessEqual(collector.history.call_count,7)
            self.assertEqual(state['report']['scanned'],0)
            self.assertIn('连续失败',state['report']['note'])
            # A later retry can enrich an incomplete historical snapshot.
            collector.history.side_effect=None
            collector.history.return_value=[['2026-11-27',10,12,10,12,100]]
            backfill(collector,date(2026,11,27))
            self.assertEqual(store.state('')['report']['scanned'],30)

    def test_hist_em_uses_supported_signature(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'db.sqlite3')
            frame = Mock()
            frame.__getitem__ = Mock(return_value=frame)
            frame.itertuples.return_value = iter([('2026-11-27',10,12,10,12,100)])
            def hist(*, symbol, period, start_date, end_date, adjust):
                self.assertEqual(end_date, '20261127')
                return frame
            ak = SimpleNamespace(stock_zh_a_hist_em=hist, set_timeout=Mock())
            collector = Collector(store, ak, 4)
            bars = collector.history('SZ000001',date(2026,11,27),None)
            self.assertEqual(bars[-1][4],12)
            ak.set_timeout.assert_called_once_with((10,12))

    def test_limit_pool_uses_requested_date_not_latest_market_marker(self):
        payload={'rc':0,'data':{'qdate':20261130,'tc':1,'pool':[{'c':'000001','n':'测试','p':12000,'zdp':10}]}}
        self.assertIn('SZ000001',parse_limit_pool(payload,date(2026,11,27)))
        with self.assertRaises(ValueError): parse_limit_pool(payload,date(2026,12,1))
        payload['data']['qdate']=20261127
        self.assertEqual(parse_limit_pool(payload,date(2026,11,27))['SZ000001']['close'],12)
        payload['data']['tc']=2
        with self.assertRaises(ValueError): parse_limit_pool(payload,date(2026,11,27))

    def test_rate_limit_stops_retries_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'db.sqlite3')
            ak=SimpleNamespace(set_timeout=Mock())
            collector=Collector(store,ak,4)
            class Push2RateLimitError(Exception): pass
            calls=[]
            def source_em():
                calls.append(1)
                raise Push2RateLimitError('rate limited')
            with self.assertRaises(Push2RateLimitError): collector.call(source_em)
            self.assertEqual(len(calls),1)
            restarted=Collector(store,ak,4)
            with self.assertRaisesRegex(RuntimeError,'冷却'): restarted.call(source_em)
            self.assertEqual(len(calls),1)
            self.assertEqual(restarted.call(lambda: 'other provider'), 'other provider')

    def test_core_snapshot_keeps_industry_without_optional_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'db.sqlite3')
            collector=Mock(store=store)
            collector.limit_pool.return_value={'SZ000001':dict(name='测试',close=12,pct=10,industry='银行')}
            backfill(collector,date(2026,12,1),enrich_bars=False)
            state=store.state('')
            self.assertEqual(state['rows'][0]['industry'],'银行')
            self.assertEqual(state['taxonomy']['industry'],[{'name':'银行'}])
            self.assertTrue(state['taxonomy']['conceptsUnavailable'])
            collector.history.assert_not_called()
            collector.catalogs.assert_not_called()

    def test_board_cooldown_does_not_block_dated_pool_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            import time
            store=Store(Path(tmp)/'db.sqlite3')
            store.put('em_rate_limits',{'push2':time.time()+3600})
            collector=Collector(store,SimpleNamespace(set_timeout=Mock()),4)
            calls=[]
            def get(**kwargs):
                calls.append(kwargs['url']);return 'pool available'
            with self.assertRaisesRegex(RuntimeError,'冷却'):
                collector.call(get,url='https://17.push2.eastmoney.com/api/qt/clist/get')
            self.assertEqual(collector.call(get,url='https://push2ex.eastmoney.com/getTopicZTPool'),'pool available')
            self.assertEqual(len(calls),1)
