"""Collect the latest closed trading session, even when Actions starts late."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import json
import logging
from pathlib import Path
import sys
import threading
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from closebook_server import CN, Collector, Store, analyze, dumps


def closed_session(days, now):
    today = now.date().isoformat()
    eligible = [d for d in days if d < today or (d == today and now.hour * 60 + now.minute >= 15 * 60 + 5)]
    if not eligible:
        raise RuntimeError('交易日历中没有可采集的已收盘交易日')
    return date.fromisoformat(max(eligible))


def backfill(collector, day):
    """Only use date-addressable sources; current boards/high lists cannot be backdated."""
    store, stamp = collector.store, day.isoformat()
    with store.db() as db:
        existing = db.execute('SELECT report,rows FROM batches WHERE day=?', (stamp,)).fetchone()
        old_rows = {}
        if existing:
            old_report = json.loads(existing[0])
            if not old_report.get('historicalBackfill') or (old_report.get('sourceDateVerified') and old_report.get('scanned') == old_report.get('total')):
                return 'ok'
            old_rows = {r['id']: r for r in json.loads(existing[1])}
        pool = {i: json.loads(r) for i, r in db.execute('SELECT id,snapshot FROM pool WHERE enabled=1')}
    limits = collector.limit_pool(day)
    if not limits:
        # This endpoint also returns empty outside its retention window.
        raise RuntimeError(f'{stamp} 历史涨停股池为空，无法确认是无信号还是数据已过期；不发布空快照')
    rows, reviews, charts = [], {}, []
    stopped, lock = threading.Event(), threading.Lock()
    failures = 0
    def one(code):
        nonlocal failures
        base = limits.get(code) or pool[code]
        bars = []
        try:
            if not stopped.is_set():
                bars = collector.history(code, day, None)
                with lock:
                    failures = 0
        except Exception as exc:
            with lock:
                failures += 1
                if failures >= 4:
                    stopped.set()
            logging.warning('历史日线 %s: %s', code, exc)
        row = dict(id=code, name=base['name'], industry=None, concepts=[],
                   taxonomySource='historical-unavailable', **analyze(bars, day))
        row.update(limit=code in limits, yearHigh=None, close=base.get('close') if code in limits else None,
                   pct=base.get('pct') if code in limits else None)
        if bars and bars[-1][0] == stamp:
            # Keep quote close from the dated limit pool (unadjusted); bars are adjusted.
            if code not in limits:
                row['close'] = bars[-1][4]
        if row['dataDate'] != stamp and old_rows.get(code, {}).get('dataDate') == stamp:
            row = old_rows[code]
        return code, row, bars
    with ThreadPoolExecutor(max_workers=4) as executor:
      for code, row, bars in executor.map(one, sorted(limits.keys() | pool.keys())):
        reviews[code] = row
        if code in limits:
            rows.append(row)
            if bars:
                charts.append((stamp, code, dumps([b[:5] for b in bars[-60:]])))
    note = ('收盘初步快照：涨停与日线已按当日采集；一年新高、热门板块及行业概念分类等待 18:20 完整采集。'
            if day == datetime.now(CN).date() else
            '延迟任务补采：涨停与日线来自指定交易日；历史一年新高、热门板块和行业概念分类无法确认，暂缺。')
    if stopped.is_set():
        note += ' 日线接口连续失败，已停止本轮日线请求；未取得的趋势标为待更新。'
    report = dict(historicalBackfill=True, sourceDateVerified=True, total=len(reviews), scanned=sum(r['dataDate'] == stamp for r in reviews.values()),
                  highSource='ths-year', highReady=False, limitSource='eastmoney_pool',
                  taxonomy={'source':'historical-unavailable','industry':[],'concepts':[], 'note':note},
                  published=datetime.now(CN).isoformat(timespec='minutes'), note=note)
    with store.db() as db:
        db.execute('INSERT OR REPLACE INTO batches VALUES (?,?,?)', (stamp, dumps(report), dumps(rows)))
        store.index_signals(db, stamp, rows)
        db.executemany('INSERT OR REPLACE INTO event_chart VALUES (?,?,?)', charts)
        latest = db.execute('SELECT MAX(day) FROM batches').fetchone()[0]
        if latest == stamp:
            db.execute('DELETE FROM review')
            db.executemany('INSERT INTO review VALUES (?,?)', [(i,dumps(r)) for i,r in reviews.items()])
        db.execute('INSERT OR REPLACE INTO cache VALUES (?,?)', ('status', dumps(dict(state='partial', day=stamp, message=note))))
        # Board status is owned by its independent collection path.
    logging.info('Backfilled %s: %s signals, %s charts', stamp, len(rows), len(charts))
    return 'partial'


def update(path, now=None, ak=None):
    if ak is None:
        import akshare as ak
    store = Store(path)
    now = now or datetime.now(CN)
    collector = Collector(store, ak, 4)
    with store.db() as db:
        unverified = [d for d,r in db.execute('SELECT day,report FROM batches')
                      if json.loads(r).get('historicalBackfill') and not json.loads(r).get('sourceDateVerified')]
        for d in unverified:
            for table in ('batches','event_chart','signal_members','indexed_days'):
                db.execute(f'DELETE FROM {table} WHERE day=?', (d,))
        if unverified:
            db.execute('DELETE FROM pool WHERE id NOT IN (SELECT id FROM signal_members)')
            db.execute('DELETE FROM review WHERE id NOT IN (SELECT id FROM signal_members)')
    try:
        # Refresh and validate the real exchange calendar, including holidays.
        is_trade_day = collector.trade_date(now.date())
        # Boards are available intraday; never mislabel them as a historical closing list.
        if is_trade_day and 9 * 60 + 30 <= now.hour * 60 + now.minute < 18 * 60:
            catalogs, _ = collector.catalogs(now.date())
            collector.refresh_hot(now.date(), catalogs, provisional=True)
        day = closed_session(store.get('calendar')['days'], now)
        logging.info('Actual start: %s; target closed trading session: %s', now.isoformat(), day)
        with store.db() as db:
            dates = [d for (d,) in db.execute('SELECT day FROM batches ORDER BY day')]
        for saved_day in dates:
            ids = [r['id'] for r in store.state(saved_day)['rows']]
            if ids:
                store.change_pool('add', ids, saved_day)
        if day < now.date() or now.hour < 18:
            result = backfill(collector, day)
        else:
            result = collector.run(day)
        return int(result == 'failed')
    except Exception as exc:
        logging.exception('Collection failed')
        store.put('status', dict(state='failed', day=now.date().isoformat(),
                  message=f'行情采集失败，保留已有快照。原因：{str(exc)[:160]}'))
        return 1


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(update(Path(sys.argv[1])))
