"""Repair charts and trends independently of board/quote collection."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
import logging
import threading

from closebook_server import analyze, dumps, empty_review


def enrich(collector, day):
    store, stamp = collector.store, day.isoformat()
    with store.db() as db:
        batches = [(d,json.loads(report),json.loads(rows)) for d,report,rows in db.execute('SELECT day,report,rows FROM batches ORDER BY day')]
        reviews = {i:json.loads(raw) for i,raw in db.execute('SELECT id,payload FROM review')}
    stocks = {r['id']:r for d,_,rows in batches if d <= stamp for r in rows}
    updates, failures = {}, []
    lock, stopped = threading.Lock(), threading.Event()
    consecutive = 0

    def one(code):
        nonlocal consecutive
        if stopped.is_set():
            return code, None, None
        try:
            bars = collector.history(code, day, None)
            if not bars:
                raise ValueError('日线为空')
            with lock:
                consecutive = 0
            return code, bars, store.get('bar_source:'+code, {'source':'eastmoney','adjustment':'hfq'})
        except Exception as exc:
            logging.warning('独立日线补采 %s: %s', code, exc)
            with lock:
                failures.append(code)
                consecutive += 1
                if consecutive >= 8:
                    stopped.set()
            return code, None, None

    def metrics(bars, target, source):
        selected = [b for b in bars if b[0] <= target]
        result = analyze(selected, date.fromisoformat(target))
        fields = {k:result[k] for k in ('trend','ma20','ma60','dataDate')}
        reason = ('没有有效日线' if not selected else
                  '最近有效日线为 '+selected[-1][0] if selected[-1][0] != target else
                  f'有效日线仅 {len(selected)} 根，趋势需要至少 65 根' if len(selected)<65 else '')
        return dict(fields, barCount=len(selected), trendReason=reason,
                    barsSource=source['source'], barAdjustment=source['adjustment'])

    with ThreadPoolExecutor(max_workers=collector.workers) as executor:
        for code,bars,source in executor.map(one, sorted(stocks)):
            if bars is None:
                continue
            fields = metrics(bars, stamp, source)
            previous = reviews.get(code)
            if previous and previous.get('dataDate') == stamp and fields['dataDate'] != stamp:
                continue
            base = previous or dict(stocks[code], **empty_review())
            review = dict(base, **fields)
            reviews[code] = review
            updates[code] = (bars,source)
            # Persist each successful stock so later optional-stage failures lose no work.
            with store.db() as db:
                db.execute('INSERT OR REPLACE INTO review VALUES (?,?)', (code,dumps(review)))
            if len(updates)%100 == 0:
                logging.info('独立日线进度 %s/%s',len(updates),len(stocks))

    with store.db() as db:
        for target,report,rows in batches:
            if target > stamp:
                continue
            for row in rows:
                if row['id'] not in updates:
                    continue
                bars,source = updates[row['id']]
                row.update(metrics(bars,target,source))
                chart = [b[:5] for b in bars if b[0] <= target][-60:]
                if chart:
                    db.execute('INSERT OR REPLACE INTO event_chart VALUES (?,?,?)',(target,row['id'],dumps(chart)))
            report['signalBarsReady'] = sum(r.get('dataDate')==target for r in rows)
            report['signalTrendsReady'] = sum(r.get('trend') in ('up','down','watch') for r in rows)
            if target == stamp:
                report['total'] = len(stocks)
                report['scanned'] = sum(r.get('dataDate')==stamp for r in reviews.values())
            db.execute('UPDATE batches SET report=?,rows=? WHERE day=?',(dumps(report),dumps(rows),target))
    status = dict(day=stamp,total=len(stocks),updated=len(updates),
                  charts=sum(bool(r.get('barCount')) for r in reviews.values()),
                  trends=sum(r.get('dataDate')==stamp and r.get('trend') in ('up','down','watch') for r in reviews.values()),
                  failed=failures,stopped=stopped.is_set())
    store.put('history_status',status)
    logging.info('独立日线补采完成 %s',status)
    return status
