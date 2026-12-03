#!/usr/bin/env python3
"""收盘簿：单用户本机版。需要 Python 3.11.5+、akshare==1.20.69。"""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import math
from pathlib import Path
import re
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

LOG = logging.getLogger('closebook')
CN = ZoneInfo('Asia/Shanghai')
HERE = Path(__file__).resolve().parent
ID = re.compile(r'(?:SH|SZ|BJ)[0-9]{6}')
BK = re.compile(r'BK[0-9]+')
EM_BOARD_KINDS = {'industry':('行业','m:90 t:2 f:!50',50), 'concepts':('概念','m:90 t:3 f:!50',150)}
EM_BOARD_API = 'https://17.push2.eastmoney.com/api/qt/clist/get'
LEGACY_TAX = {'source':'legacy', 'industry':[], 'concepts':[]}


def collect_pages(fetch, valid_code=None):
    """Read all pages using the server's actual first-page size, not requested pz."""
    merged, seen = [], set()
    total = page_size = None
    for page in range(1,2001):
        result = fetch(page)
        if not isinstance(result,dict) or result.get('rc',0)!=0:
            raise ValueError(f'第 {page} 页返回失败')
        data = result.get('data')
        if not isinstance(data,dict):
            raise ValueError(f'第 {page} 页缺少数据')
        reported = data.get('total')
        if isinstance(reported,bool) or not (isinstance(reported,(int,str)) and str(reported).isdigit()):
            raise ValueError(f'第 {page} 页缺少有效总条数')
        reported = int(reported)
        rows = data.get('diff')
        if isinstance(rows,dict):
            rows = list(rows.values())
        if page==1 and reported==0 and (rows is None or rows==[]):
            return []
        if not isinstance(rows,list) or not rows:
            raise ValueError(f'分页未完成：第 {page} 页为空')
        if page==1:
            total, page_size = reported, len(rows)
        if reported!=total or len(rows)!=min(page_size,total-len(merged)):
            raise ValueError(f'第 {page} 页条数或总条数与前页不一致')
        for r in rows:
            key = r.get('f12') if isinstance(r,dict) else None
            if not isinstance(key,str) or not key.strip() or key in seen or (valid_code and not valid_code.fullmatch(key)):
                raise ValueError(f'第 {page} 页代码无效或重复')
            seen.add(key)
            merged.append(r)
        if len(merged)==total:
            return merged
    raise ValueError('分页超过安全上限，停止采集')


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def code_id(value):
    match = re.fullmatch(r'(?:SH|SZ|BJ)?(\d{1,6})(?:\.(?:SH|SZ|BJ|SI|0))?', str(value).strip().upper())
    if not match:
        return None
    code = match[1].zfill(6)
    if code.startswith('6'):
        return 'SH' + code
    if code.startswith(('0', '3')):
        return 'SZ' + code
    if code.startswith(('4', '8', '92')):
        return 'BJ' + code
    return None


def parse_limit_pool(payload, day):
    data = payload.get('data')
    if payload.get('rc', 0) != 0 or not isinstance(data, dict):
        raise ValueError('涨停股池接口未返回有效数据')
    # qdate is the latest market day, not the requested historical pool date.
    # AKShare's date parameter selects the pool; retain and validate qdate as metadata only.
    try:
        market_day = datetime.strptime(str(data.get('qdate')), '%Y%m%d').date()
    except ValueError as exc:
        raise ValueError('涨停股池缺少有效市场日期') from exc
    if market_day < day:
        raise ValueError('请求日期晚于股池最新市场日')
    rows = data.get('pool')
    if not isinstance(rows, list) or data.get('tc') != len(rows):
        raise ValueError('涨停股池条数不完整')
    out = {}
    for row in rows:
        sid = code_id(row.get('c'))
        price, pct = num(row.get('p')), num(row.get('zdp'))
        if not sid or sid in out or not row.get('n') or price is None or pct is None:
            raise ValueError('涨停股池字段缺失或代码重复')
        out[sid] = dict(name=str(row['n']), close=price / 1000, pct=pct,
                        industry=str(row['hybk']).strip() if row.get('hybk') else None)
    return out


def num(value):
    try:
        f = float(value)
        return f if math.isfinite(f) else None
    except (ValueError, TypeError):
        return None


def parse_tencent_bars(payload, id_, day):
    """Tencent order is date/open/close/high/low/volume (volume is in lots)."""
    if payload.get('code') != 0:
        raise ValueError('腾讯日线返回失败')
    record = payload.get('data', {}).get(id_.lower(), {})
    key = 'hfqday' if 'hfqday' in record else 'day'
    rows = record.get(key)
    if not isinstance(rows, list) or not rows:
        raise ValueError('腾讯日线为空或股票代码不符')
    bars = {}
    for raw in rows:
        stamp = date.fromisoformat(raw[0])
        o,c,h,l,v = (num(x) for x in raw[1:6])
        if stamp > day:
            continue
        if any(x is None for x in (o,h,l,c,v)) or not (0 < l <= min(o,c) <= max(o,c) <= h) or v < 0:
            raise ValueError('腾讯日线 OHLC 或成交量异常')
        if not v:
            continue
        if raw[0] in bars:
            raise ValueError('腾讯日线日期重复')
        bars[raw[0]] = [raw[0],o,h,l,c,v]
    if not bars:
        raise ValueError('腾讯未返回所选日期之前的有效日线')
    return [bars[d] for d in sorted(bars)], 'hfq' if key == 'hfqday' else 'none'


def empty_review():
    return {'trend': 'pending', 'ma20': None, 'ma60': None, 'dataDate': None,
            'yearHigh': None, 'limit': None, 'pct': None, 'close': None}


def analyze(bars, day):
    """bars: 交易日升序 [日期, 开, 高, 低, 收, 量]；只含有效交易日。"""
    out = empty_review()
    if bars:
        out['dataDate'] = bars[-1][0]
    if not bars or bars[-1][0] != day.isoformat():
        return out
    if len(bars) >= 65:
        closes = [r[4] for r in bars[-65:]]
        ma20, ma60 = sum(closes[-20:]) / 20, sum(closes[-60:]) / 60
        prev60, earlier60 = sum(closes[-61:-1]) / 60, sum(closes[:60]) / 60
        if closes[-1] < ma60 and closes[-2] < prev60:
            trend = 'down'
        elif closes[-1] > ma20 > ma60 > earlier60:
            trend = 'up'
        else:
            trend = 'watch'
        out.update(trend=trend, ma20=round(ma20, 2), ma60=round(ma60, 2))
    return out


def held_days(trading_days, start, end):
    if not start or not end:
        return None
    if start>end:
        return 0
    return bisect_right(trading_days,end)-bisect_left(trading_days,start)


def pool_days(events, coded=False):
    """Keep the all-signal day count, but do not mix incompatible group identifiers."""
    all_days = set()
    by_industry, by_concept = defaultdict(set), defaultdict(set)
    def label(key):
        is_grid = key=='__em_unmatched' or bool(BK.fullmatch(key or ''))
        return ('未匹配' if key in (None,'','__em_unmatched') else key) if is_grid==coded else None
    for day, industry, concepts in events:
        all_days.add(day)
        industries = json.loads(industry) if isinstance(industry,str) and industry.startswith('[') else [industry]
        for item in industries:
            if (k:=label(item)) is not None:
                by_industry[k].add(day)
        for concept in concepts or [None]:
            if (k:=label(concept)) is not None:
                by_concept[k].add(day)
    return dict(all=len(all_days), industry={k:len(v) for k,v in by_industry.items()},
                concepts={k:len(v) for k,v in by_concept.items()})


HOT_METRICS = ('today', 'five', 'flow')
HOT_TOP = 10


def positive_top(values):
    return [{'name': k, 'value': v} for k, v in sorted(values.items(), key=lambda kv: (-kv[1], kv[0])) if v>0][:HOT_TOP]


def hot_history(snapshots, trading_days, through):
    """同一天任一榜命中即算一天；缺榜日不是落榜，也不能跨越。"""
    last_snapshot = max(snapshots, default='')
    if not last_snapshot:
        return dict(latest='', since='', through=through, trail=[], boards={}, history={})
    first = min(snapshots)
    cal = sorted({d for d in trading_days if first<=d<=through} | set(snapshots))
    recent = cal[-7:]
    result = {}
    for kind in ('industry', 'concepts'):
        seen, labels, learned = defaultdict(dict), {}, defaultdict(set)
        for _, pack in snapshots.items():
            for metric in HOT_METRICS:
                for row in pack.get(kind,{}).get(metric,[]):
                    if row.get('code'):
                        learned[row['name']].add(row['code'])
        for day, pack in sorted(snapshots.items()):
            for metric in HOT_METRICS:
                for row in pack.get(kind,{}).get(metric,[]):
                    code = row.get('code') or (next(iter(learned[row['name']])) if len(learned[row['name']])==1 else None)
                    key = code or row['name']
                    seen[key].setdefault(day, []).append(metric)
                    labels[key] = (row['name'], code)
        rows = []
        unknown = {d:set(pack.get('unknown',{}).get(kind,[])) for d,pack in snapshots.items()}
        for key, hits in seen.items():
            name, code = labels[key]
            last, misses, gap = max(hits), 0, False
            def missing(day):
                return day not in snapshots or key in unknown.get(day,())
            for day in reversed(cal):
                if day<=last:
                    break
                if missing(day):
                    gap = True
                    break
                misses += 1
            state = 'off' if misses>=3 else 'unknown' if gap else 'on' if misses==0 else 'away'
            rows.append(dict(name=name, code=code, days=len(hits), last=last, misses=misses, state=state,
                             lastRanks=hits[last], trail=['hit' if d in hits else 'gap' if missing(d) else 'miss' for d in recent]))
        result[kind] = sorted(rows, key=lambda r: (-r['days'],-date.fromisoformat(r['last']).toordinal(),r['name']))
    return dict(latest=last_snapshot, since=first, through=through, trail=recent,
                boards=snapshots[last_snapshot], history=result)


class Store:
    def __init__(self, path):
        self.path = path
        with self.db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
              CREATE TABLE IF NOT EXISTS cache(k TEXT PRIMARY KEY, payload TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS bar_cache(id TEXT PRIMARY KEY, stamp TEXT, payload TEXT);
              CREATE TABLE IF NOT EXISTS review(id TEXT PRIMARY KEY, payload TEXT);
              CREATE TABLE IF NOT EXISTS batches(day TEXT PRIMARY KEY, report TEXT, rows TEXT);
              CREATE TABLE IF NOT EXISTS event_chart(day TEXT, id TEXT, bars TEXT, PRIMARY KEY(day,id));
              CREATE TABLE IF NOT EXISTS pool(id TEXT PRIMARY KEY, first TEXT, last TEXT, enabled INT, snapshot TEXT);
              CREATE TABLE IF NOT EXISTS signal_members(id TEXT, day TEXT, industry TEXT, concepts TEXT,
                                                        PRIMARY KEY(id,day));
              CREATE INDEX IF NOT EXISTS signal_members_by_day ON signal_members(day);
              CREATE TABLE IF NOT EXISTS indexed_days(day TEXT PRIMARY KEY);
              CREATE TABLE IF NOT EXISTS hot_batches(day TEXT PRIMARY KEY, boards TEXT NOT NULL);
            ''')
            db.execute('BEGIN IMMEDIATE')
            if 'joined_at' not in {r[1] for r in db.execute('PRAGMA table_info(pool)')}:
                db.execute('ALTER TABLE pool ADD COLUMN joined_at TEXT')
            unindexed = db.execute('SELECT day FROM batches WHERE day NOT IN (SELECT day FROM indexed_days)').fetchall()
            # Backfill once from saved snapshots; no new market requests.
            for (day,) in unindexed:
                (rows,) = db.execute('SELECT rows FROM batches WHERE day=?', (day,)).fetchone()
                self.index_signals(db, day, json.loads(rows))

    @staticmethod
    def index_signals(db, day, rows):
        db.execute('DELETE FROM signal_members WHERE day=?', (day,))
        def groups(r):
            if r.get('taxonomySource')=='eastmoney-grid':
                return dumps(r.get('industryCodes') or [r.get('industryCode') or '__em_unmatched']), r.get('conceptCodes') or ['__em_unmatched']
            return r.get('industry'), r.get('concepts') or []
        db.executemany('INSERT INTO signal_members VALUES (?,?,?,?)',
                       ((r['id'],day,ind,dumps(cs)) for r in rows if r.get('limit') or r.get('yearHigh') or r.get('h250') or r.get('h52')
                        for ind,cs in [groups(r)]))
        db.execute('INSERT OR IGNORE INTO indexed_days VALUES (?)', (day,))

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.path, timeout=15)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def get(self, key, default=None):
        with self.db() as db:
            row = db.execute('SELECT payload FROM cache WHERE k=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, obj):
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO cache VALUES (?,?)', (key, dumps(obj)))

    def state(self, selected):
        with self.db() as db:
            db.execute('BEGIN')
            dates = [d for (d,) in db.execute('SELECT day FROM batches ORDER BY day DESC')]
            day = selected if selected in dates else next(iter(dates), '')
            batch = db.execute('SELECT report,rows FROM batches WHERE day=?', (day,)).fetchone()
            report = json.loads(batch[0]) if batch else {}
            newest = db.execute('SELECT report FROM batches ORDER BY day DESC LIMIT 1').fetchone()
            latest_report = json.loads(newest[0]) if newest else {}
            tax = report.get('taxonomy') or (LEGACY_TAX if batch else {})
            pool_tax = latest_report.get('taxonomy') or (LEGACY_TAX if newest else {})
            coded = pool_tax.get('source')=='eastmoney-grid'
            status = db.execute("SELECT payload FROM cache WHERE k='status'").fetchone()
            calendar = db.execute("SELECT payload FROM cache WHERE k='calendar'").fetchone()
            days_from_calendar = json.loads(calendar[0]).get('days',[]) if calendar else []
            trading = sorted(set(days_from_calendar) | set(dates))
            review_day = next(iter(dates),'')
            pool = {}
            for id_, first, last, joined_at, snapshot, current in db.execute('SELECT p.id,p.first,p.last,p.joined_at,p.snapshot,r.payload FROM pool p LEFT JOIN review r ON p.id=r.id WHERE p.enabled=1'):
                old = json.loads(snapshot)
                row = json.loads(current) if current else dict(old, **empty_review())
                if coded and row.get('taxonomySource')!='eastmoney-grid':
                    row.update(industry=None,industryCode=None,industries=[],industryCodes=[],concepts=[],conceptCodes=[])
                start = joined_at or first
                estimated = not joined_at or bool(start and start<=review_day and (not days_from_calendar or days_from_calendar[0]>start or days_from_calendar[-1]<review_day))
                pool[id_] = dict(row,first=first,last=last,joinedAt=start,heldDays=held_days(trading,start,review_day),heldDaysEstimated=estimated)
            events = db.execute('''SELECT s.day,s.industry,s.concepts FROM pool p
                                    JOIN signal_members s ON s.id=p.id WHERE p.enabled=1''')
            days = pool_days(((d, sector, json.loads(labels)) for d, sector, labels in events),coded)
            hot_rows = {}
            for d,v in db.execute('SELECT day,boards FROM hot_batches'):
                data = json.loads(v)
                if data.get('source')=='eastmoney-grid':
                    hot_rows[d] = data
            hot_meta = {k:json.loads(v) for k,v in db.execute("SELECT k,payload FROM cache WHERE k IN ('calendar','hot_status','hot_preview','em_catalog_industry','em_catalog_concepts')")}
        status = json.loads(status[0]) if status else {'state': 'idle'}
        hot_status = hot_meta.get('hot_status', {})
        schedule = hot_meta.get('calendar', {}).get('days', [])
        through = max(max(hot_rows,default=''),hot_status.get('day',''))
        hot = hot_history(hot_rows,schedule,through)
        preview = hot_meta.get('hot_preview', {})
        if preview.get('day', '') > hot.get('latest', ''):
            hot.update(latest=preview['day'], boards=preview['boards'], provisional=True)
        hot['status'] = hot_status
        current_catalog = {'source':'eastmoney-grid','catalogDates':{}}
        for kind in EM_BOARD_KINDS:
            cached = hot_meta.get('em_catalog_'+kind,{})
            current_catalog[kind] = cached.get('rows',[])
            current_catalog['catalogDates'][kind] = cached.get('day')
        return dict(dates=dates, date=day, status=status, pool=pool, poolDays=days, hot=hot,
                    taxonomy=tax,poolTaxonomy=pool_tax,hotTaxonomy=current_catalog,
                    report={k:v for k,v in report.items() if k!='taxonomy'}, rows=json.loads(batch[1]) if batch else [])

    def change_pool(self, action, ids, day):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if action == 'add':
                batch = db.execute('SELECT rows FROM batches WHERE day=?', (day,)).fetchone()
                if not batch:
                    raise ValueError('该交易日没有已发布的扫描结果')
                rows = {r['id']: r for r in json.loads(batch[0])}
                if any(i not in rows for i in ids):
                    raise ValueError('只能加入该交易日命中的股票')
                joined_at = datetime.now(CN).date().isoformat()
                db.executemany('''INSERT INTO pool (id,first,last,enabled,snapshot,joined_at) VALUES (?, ?, ?, 1, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET enabled=1,
                        first=min(pool.first,excluded.first), last=max(pool.last,excluded.last),
                        snapshot=CASE WHEN excluded.last>=pool.last THEN excluded.snapshot ELSE pool.snapshot END,
                        joined_at=CASE WHEN pool.enabled=0 THEN excluded.joined_at ELSE pool.joined_at END''',
                               [(i, day, day, dumps(rows[i]),joined_at) for i in ids])
            else:
                db.executemany('UPDATE pool SET enabled=? WHERE id=?', [(int(action == 'restore'), i) for i in ids])

    def chart(self, id_, day):
        with self.db() as db:
            is_batch = db.execute('SELECT 1 FROM batches WHERE day=?', (day,)).fetchone()
            if not is_batch:
                return []
            row = db.execute('SELECT bars FROM event_chart WHERE day=? AND id=?', (day, id_)).fetchone()
            if row:
                return json.loads(row[0])
            row = db.execute('SELECT payload FROM bar_cache WHERE id=?', (id_,)).fetchone()
        return [r[:5] for r in json.loads(row[0]) if r[0] <= day][-60:] if row else []


class Collector:
    def __init__(self, store, ak, workers, hot_source='eastmoney'):
        self.store, self.ak, self.workers, self.hot_source = store, ak, workers, hot_source
        # AKShare 1.20.69 configures request timeouts globally, not on hist_em.
        ak.set_timeout((10, 12))
        self.gate = threading.Lock()
        self.last_request = 0
        self.rate_limits = store.get('em_rate_limits', {})
        # Legacy cooldowns came from the board quote service. They must not suppress
        # the independently served push2ex dated pools or company-profile service.
        legacy = store.get('em_rate_limit_until', 0)
        if legacy:
            self.rate_limits.setdefault('push2', legacy)

    def call(self, fn, **kwargs):
        host = urlsplit(kwargs.get('url', '')).hostname or ''
        host = re.sub(r'^\d+\.', '', host)
        key = host.split('.')[0] if re.fullmatch(r'push2(?:his|ex|delay)?\.eastmoney\.com', host) else None
        name = getattr(fn, '__name__', '')
        if not key and name.endswith('_em'):
            key = 'push2his' if 'hist' in name or 'fund_flow_market' in name else 'push2'
        for attempt in range(2):
            try:
                with self.gate:
                    if key and time.time() < self.rate_limits.get(key, 0):
                        raise RuntimeError(f'东方财富 {key} 接口限流冷却中；其他独立数据接口仍会继续采集。')
                    time.sleep(max(0, .36 - (time.monotonic() - self.last_request)))
                    self.last_request = time.monotonic()
                return fn(**kwargs)
            except Exception as exc:
                if type(exc).__name__ == 'Push2RateLimitError':
                    self.rate_limits[key or 'push2'] = time.time() + 3600
                    self.store.put('em_rate_limits', self.rate_limits)
                    raise
                if key and time.time() < self.rate_limits.get(key, 0):
                    raise
                if attempt:
                    raise
                time.sleep(1.5)

    def trade_date(self, day):
        cached = self.store.get('calendar') or {}
        if cached.get('stamp') != day.isoformat():
            raw = self.call(self.ak.calendar_trade_date_hist_sina)
            days = sorted({str(x)[:10] for x in raw['trade_date'] if re.fullmatch(r'\d{4}-\d\d-\d\d', str(x)[:10])})
            if len(days) < 250 or days[-1] < day.isoformat():
                raise RuntimeError('交易日历尚未覆盖今天；不以工作日代替交易日')
            cached = dict(stamp=day.isoformat(), days=days)
            self.store.put('calendar', cached)
        return day.isoformat() in cached['days']

    def em_rows(self, fs, fields, *, board_codes=True, **extra):
        from akshare.utils import http
        base = dict(pz=100, po=1, np=1, fltt=2, invt=2, fs=fs, fid='f12', fields=fields,
                    ut='bd1d9ddb04089700cf9c27f6f7426281', **extra)
        def fetch(page):
            r = self.call(http.get, url=EM_BOARD_API, params=dict(base,pn=page), timeout=15)
            r.raise_for_status()
            return r.json()
        return collect_pages(fetch,BK if board_codes else None)

    def catalogs(self, day):
        stamp = day.isoformat()
        catalogs, notes = {}, []
        for kind,(label,fs,min_rows) in EM_BOARD_KINDS.items():
            key = 'em_catalog_'+kind
            old = self.store.get(key,{})
            if old.get('day')==stamp:
                catalogs[kind]=old
                continue
            try:
                rows = self.em_rows(fs,'f12,f14')
                if len(rows)<min_rows or len(rows)<.8*len(old.get('rows',[])):
                    raise ValueError('目录板块数量异常')
                verified = []
                for r in rows:
                    name = r.get('f14')
                    if not BK.fullmatch(r['f12']) or not isinstance(name,str) or not name.strip():
                        raise ValueError('目录中板块编码或名称无效')
                    verified.append({'code':r['f12'],'name':name.strip()})
                catalogs[kind] = {'day':stamp,'rows':verified}
                self.store.put(key,catalogs[kind])
            except Exception as exc:
                LOG.warning('东方财富%s目录未完整更新：%s',label,exc)
                catalogs[kind] = old
                notes.append(label+'目录更新失败'+('，沿用 '+old['day'] if old.get('day') else '，暂无完整目录'))
        return catalogs,notes

    def groups(self, day, universe, catalogs):
        stamp = day.isoformat()
        public = {'source':'eastmoney-grid','catalogDates':{},'industry':[],'concepts':[]}
        assignments = {'industry':defaultdict(list),'concepts':defaultdict(list)}
        notes = []
        for kind,(label,_,_) in EM_BOARD_KINDS.items():
            catalog = catalogs[kind]
            public['catalogDates'][kind] = catalog.get('day')
            rows = catalog.get('rows',[])
            key = 'em_members_'+kind
            saved = self.store.get(key,{})
            members = {b['code']:saved[b['code']] for b in rows if b['code'] in saved}
            deadline, consecutive = time.monotonic()+720, 0
            def age(code):
                record = members.get(code)
                return (day-date.fromisoformat(record['day'])).days if record else 99999
            # First collect boards with no cached constituents, then the oldest known lists.
            for board in sorted(rows,key=lambda b:-age(b['code'])):
                code = board['code']
                if age(code)<7 or time.monotonic()>=deadline or consecutive>=8 or datetime.now(CN).date()!=day:
                    break
                try:
                    fetched = self.em_rows(f'b:{code} f:!50','f12',board_codes=False)
                    valid = sorted({sid for r in fetched if (sid:=code_id(r['f12']))})
                    if fetched and not valid:
                        raise ValueError('成分股代码未能解析')
                    members[code] = {'day':stamp,'members':valid}
                    consecutive = 0
                except Exception as exc:
                    LOG.warning('%s %s 成分未更新：%s',label,code,exc)
                    consecutive += 1
            if rows:
                self.store.put(key,members)
            stale = missing = 0
            for board in rows:
                code = board['code']
                record = members.get(code)
                freshness = 'missing' if record is None else 'cached' if age(code)>=7 else 'ready'
                missing += freshness=='missing'
                stale += freshness=='cached'
                public[kind].append(dict(board, memberDate=record['day'] if record else None, freshness=freshness))
                if record:
                    for sid in record['members']:
                        if sid in universe:
                            assignments[kind][sid].append(board)
            if stale or missing:
                notes.append(f'{label}成分覆盖不完整：{missing} 个板块未取得成分、{stale} 个板块沿用过期缓存')
        # Eastmoney lists several industry levels. Preserve all genuine memberships.
        return assignments['industry'], assignments['concepts'], public, notes

    def history(self, id_, day, spot_volume, force=False):
        try:
            if getattr(self, 'history_em_unavailable', False):
                raise RuntimeError('本轮东方财富日线不可用，改用腾讯日线')
            bars = self._history_em(id_, day, spot_volume, force)
            # Existing caches can have been filled by the independent provider.
            if not self.store.get('bar_source:'+id_):
                self.store.put('bar_source:'+id_, dict(source='eastmoney', adjustment='hfq'))
            return bars
        except Exception as exc:
            LOG.warning('东方财富日线 %s 未取得，尝试腾讯：%s', id_, exc)
            self.history_em_unavailable = True
        with self.store.db() as db:
            cached = db.execute('SELECT stamp,payload FROM bar_cache WHERE id=?', (id_,)).fetchone()
        if cached and cached[0] == day.isoformat() and not force:
            return json.loads(cached[1])
        from akshare.utils import http
        response = self.call(http.get, url='https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get',
                             params={'param':f'{id_.lower()},day,{day-timedelta(days=420)},{day},640,hfq'}, timeout=(10,15))
        response.raise_for_status()
        bars, adjustment = parse_tencent_bars(response.json(), id_, day)
        with self.store.db() as db:
            db.execute('INSERT OR REPLACE INTO bar_cache VALUES (?,?,?)', (id_,day.isoformat(),dumps(bars)))
        self.store.put('bar_source:'+id_, dict(source='tencent', adjustment=adjustment))
        return bars

    def _history_em(self, id_, day, spot_volume, force=False):
        def pull(start):
            data = self.call(self.ak.stock_zh_a_hist_em, symbol=id_[2:], period='daily',
                             start_date=start.strftime('%Y%m%d'), end_date=day.strftime('%Y%m%d'), adjust='hfq')
            result = {}
            for raw in data[['日期', '开盘', '最高', '最低', '收盘', '成交量']].itertuples(index=False, name=None):
                d = date.fromisoformat(str(raw[0])[:10]); o,h,l,c,v = (num(x) for x in raw[1:])
                if not v:
                    continue
                if any(x is None for x in (o,h,l,c)) or not (0 < l <= min(o,c) <= max(o,c) <= h) or d > day:
                    raise ValueError('日线 OHLC 或交易日期异常')
                result[d.isoformat()] = [d.isoformat(),o,h,l,c,v]
            return result
        stamp = day.isoformat()
        with self.store.db() as db:
            row = db.execute('SELECT stamp,payload FROM bar_cache WHERE id=?', (id_,)).fetchone()
        old = json.loads(row[1]) if row else []
        def verified(r):
            if not r:
                return False
            if not spot_volume:
                return True
            return r[-1][0] == stamp and abs(r[-1][5] - spot_volume) <= max(1, spot_volume*.0005)
        if row and row[0]==stamp and verified(old) and not force:
            return old
        start = day-timedelta(days=380)
        if len(old) >= 65 and old[-1][0] >= (day-timedelta(days=20)).isoformat():
            overlap = date.fromisoformat(old[-12][0])
            if overlap >= start:
                new = pull(overlap)
                shared = [b for b in old if b[0] >= overlap.isoformat()]
                if all(new.get(b[0]) == b for b in shared):
                    bars = [b for b in old if start.isoformat() <= b[0] < overlap.isoformat()]+[new[d] for d in sorted(new)]
                else:
                    new = pull(start)
                    bars = [new[d] for d in sorted(new)]
            else:
                new = pull(start)
                bars = [new[d] for d in sorted(new)]
        else:
            new = pull(start)
            bars = [new[d] for d in sorted(new)]
        if not verified(bars):
            raise ValueError('当日日线缺失或成交量与盘后全市场快照不符')
        with self.store.db() as db:
            db.execute('INSERT OR REPLACE INTO bar_cache VALUES (?,?,?)', (id_,stamp,dumps(bars)))
        self.store.put('bar_source:'+id_, dict(source='eastmoney', adjustment='hfq'))
        return bars

    def limit_pool(self, day):
        """Validate the source date; AKShare's table drops this essential metadata."""
        from akshare.utils import http
        response = self.call(http.get, url='https://push2ex.eastmoney.com/getTopicZTPool',
            params=dict(ut='7eea3edcaed734bea9cbfc24409ed989', dpt='wz.ztzt',
                        Pageindex=0, pagesize=10000, sort='fbt:asc', date=day.strftime('%Y%m%d')), timeout=15)
        response.raise_for_status()
        payload = response.json()
        result = parse_limit_pool(payload, day)
        self.limit_metadata = dict(requestedDate=day.isoformat(), marketDate=str(payload['data']['qdate']), dateBasis='request-parameter')
        return result

    def high_pool(self, day):
        from akshare.utils import http
        # The AKShare table has no list date. Check the public board's update stamp,
        # not the columns describing each stock's previous high.
        response = self.call(http.get,url='https://data.10jqka.com.cn/rank/cxg/',timeout=15)
        response.raise_for_status()
        dates_seen = set()
        for encoding in ('gb18030','utf-8'):
            text = unescape(re.sub(r'<[^>]+>',' ',response.content.decode(encoding,errors='replace')))
            dates_seen.update(re.findall(r'更新时间\s*[：:]\s*(\d{4}-\d{2}-\d{2})',text))
        if day.isoformat() not in dates_seen:
            raise ValueError('创新高页面尚未确认更新到当日')
        df = self.call(self.ak.stock_rank_cxg_ths,symbol='一年新高')
        cols = ['股票代码','股票简称','最新价','涨跌幅','换手率','前期高点','前期高点日期']
        if not all(c in df.columns for c in cols):
            raise ValueError('同花顺一年新高返回字段不完整')
        out = {}
        for code,name,close,pct,turnover,prev,prevday in df[cols].itertuples(index=False,name=None):
            i = code_id(code)
            if not i or i in out:
                raise ValueError('一年新高榜单股票代码无效或重复')
            pd = str(prevday)[:10]
            out[i] = dict(name=str(name),close=num(close),pct=num(pct),highTurnover=num(turnover),
                          highPrev=num(prev),highPrevDate=pd if re.fullmatch(r'\d{4}-\d{2}-\d{2}',pd) else None)
        return out

    def refresh_hot(self, day, catalogs, force=False, provisional=False):
        stamp = day.isoformat()
        with self.store.db() as db:
            existing = db.execute('SELECT boards FROM hot_batches WHERE day=?',(stamp,)).fetchone()
            if existing and not force and json.loads(existing[0]).get('source')=='eastmoney-grid':
                return True
        self.store.put('hot_status', {'day':stamp,'state':'running','message':f'{stamp} 热门板块正在采集。'})
        try:
            # 排行接口未返回交易日；用同源有日期的大盘资金流确认当日数据已到。
            market_flow = self.call(self.ak.stock_fund_flow_market_em)
            if stamp not in {str(x)[:10] for x in market_flow['日期']}:
                raise ValueError('东方财富资金流尚未更新到当日')
            boards = {'source':'eastmoney-grid','unknown':{}}
            for kind,(label,fs,_) in EM_BOARD_KINDS.items():
                catalog = catalogs[kind]
                if catalog.get('day')!=stamp:
                    raise ValueError(f'缺少当日完整的{label}目录')
                names = {b['code']:b['name'] for b in catalog['rows']}
                today = self.em_rows(fs,'f12,f3,f62',stat=1,fid0='f12')
                five = self.em_rows(fs,'f12,f109',stat=5,fid0='f12')
                unknown = set()
                def rankings(rows,field):
                    raw = {r['f12']:num(r.get(field)) for r in rows if r['f12'] in names}
                    if len(raw)!=len(names):
                        raise ValueError(f'{label}行情缺少目录内板块')
                    vals = {code:v for code,v in raw.items() if v is not None}
                    if len(vals)<.95*len(names):
                        raise ValueError(f'{label}榜单 {field} 缺 {len(names)-len(vals)} 个板块数值')
                    unknown.update(names.keys()-vals.keys())
                    return [{'code':r['name'],'name':names[r['name']],'value':r['value']} for r in positive_top(vals)]
                boards[kind] = dict(today=rankings(today,'f3'), five=rankings(five,'f109'), flow=rankings(today,'f62'))
                boards['unknown'][kind] = sorted(unknown)
            if datetime.now(CN).date()!=day:
                raise ValueError('热门板块采集跨过北京时间午夜')
            if provisional:
                self.store.put('hot_preview', {'day':stamp, 'boards':boards})
                self.store.put('hot_status', {'day':stamp,'state':'partial','message':'盘中快照，涨幅和资金流仍会变化；盘后确认后才计入历史热门。'})
                return True
            with self.store.db() as db:
                db.execute("DELETE FROM cache WHERE k='hot_preview'")
                db.execute('INSERT OR REPLACE INTO hot_batches VALUES (?,?)',(stamp,dumps(boards)))
                db.execute('INSERT OR REPLACE INTO cache VALUES (?,?)',('hot_status',dumps({'day':stamp,'state':'ok'})))
            return True
        except Exception as exc:
            LOG.exception('%s 热门板块更新失败',stamp)
            self.store.put('hot_status', {'day':stamp,'state':'failed','message':f'{stamp} 热门榜单未完整更新，保留最近一次榜单；缺失日不判落榜。原因：{str(exc)[:130]}'})
            return False

    def run(self, day, force=False):
        stamp = day.isoformat()
        with self.store.db() as db:
            existing = db.execute('SELECT report FROM batches WHERE day=?', (stamp,)).fetchone()
        self.store.put('status', {'state':'running', 'day':stamp, 'message':f'{stamp} 盘后采集进行中；完成核验前保留上一份快照。'})
        try:
            if not self.trade_date(day):
                self.store.put('status', {'state':'closed', 'day':stamp,'message':'今天不是交易日，继续显示上一个交易日。'})
                return 'closed'
            catalogs,catalog_notes = self.catalogs(day)
            hot_ok = self.refresh_hot(day, catalogs, force) if self.hot_source=='eastmoney' else True
            old_report = json.loads(existing[0]) if existing else {}
            if old_report.get('limitSource')=='eastmoney_pool' and old_report.get('highSource')=='ths-year' and old_report.get('highReady') and old_report.get('taxonomy',{}).get('source')=='eastmoney-grid' and not force:
                self.store.put('status', {'state':'ok', 'day':stamp})
                return 'ok' if hot_ok else 'failed'
            limits = self.limit_pool(day)
            extra_notes = []
            high_ready = True
            try:
                highs = self.high_pool(day)
            except Exception as exc:
                LOG.warning('%s 同花顺一年新高未更新：%s',stamp,exc)
                highs, high_ready = {}, False
                extra_notes.append('同花顺一年新高尚未取到，本次先发布涨停；新高不会用零或自行计算替代。')
            market = {}
            try:
                df = self.call(self.ak.stock_zh_a_spot_em)
                cols = ['代码','名称','最新价','涨跌幅','成交量']
                market = {sid:(str(name),num(close),num(pct),num(vol))
                          for code,name,close,pct,vol in df[cols].itertuples(index=False,name=None)
                          if (sid:=code_id(code))}
                if len(market)<4000:
                    raise ValueError('市场行情快照覆盖不足')
            except Exception as exc:
                LOG.warning('%s 东方财富个股行情快照未取全：%s',stamp,exc)
                market = {}
                extra_notes.append('东方财富个股行情快照未取全；仍保留两份上游名单，复盘仅使用可取得的日线。')
            with self.store.db() as db:
                previous = {i:json.loads(r)['trend'] for i,r in db.execute('SELECT id,payload FROM review')}
                into_pool = {i:json.loads(p) for i,p in db.execute('SELECT id,snapshot FROM pool WHERE enabled=1')}
            target_ids = sorted(limits.keys() | highs.keys() | into_pool.keys())
            industry, concepts, taxonomy, member_notes = self.groups(day, set(target_ids), catalogs)
            classification_notes = [*catalog_notes,*member_notes]
            taxonomy['note'] = '；'.join(classification_notes)
            if not industry and not concepts:
                taxonomy = dict(source='eastmoney-pool', industry=[{'name':n} for n in sorted({r['industry'] for r in limits.values() if r.get('industry')})], concepts=[], conceptsUnavailable=True, note=taxonomy['note'])
            notes = [*classification_notes,*extra_notes]
            def static(i, name):
                inds, cs = industry.get(i,[]), concepts.get(i,[])
                fallback_industry = limits.get(i, {}).get('industry')
                first = inds[0] if inds else {'name':fallback_industry}
                return dict(id=i,name=name,industry=first.get('name'),industryCode=first.get('code'),
                            industries=[b['name'] for b in inds] or ([fallback_industry] if fallback_industry else []),industryCodes=[b['code'] for b in inds],
                            concepts=[c['name'] for c in cs],conceptCodes=[c['code'] for c in cs],
                            taxonomySource=taxonomy['source'],previous=previous.get(i))
            reviews, charts = {}, []
            scanned = 0
            def one(i):
                fallback = limits.get(i) or highs.get(i) or into_pool.get(i,{})
                name,close,pct,vol = market.get(i,(fallback.get('name') or i,fallback.get('close'),fallback.get('pct'),None))
                if datetime.now(CN).date()!=day:
                    return i,None,None
                bars = []
                if vol is None or vol>0:
                    try:
                        bars = self.history(i,day,vol,force=force)
                    except Exception as exc:
                        LOG.warning('日线 %s: %s', i, exc)
                r = dict(static(i,name), **analyze(bars,day))
                source = self.store.get('bar_source:'+i, {'source':'eastmoney','adjustment':'hfq'})
                r.update(barCount=len(bars), barsSource=source['source'], barAdjustment=source['adjustment'],
                         trendReason=('最近有效日线为 '+bars[-1][0] if bars and bars[-1][0]!=stamp else
                                      f'有效日线仅 {len(bars)} 根，趋势需要至少 65 根' if len(bars)<65 else ''))
                r.update(pct=pct,close=close)
                if i in highs:
                    r.update(highs[i])
                if i in limits:
                    r.update({k:v for k,v in limits[i].items() if k!='industry'})
                r.update(limit=i in limits,yearHigh=(i in highs) if high_ready else None)
                return i,r,bars
            with ThreadPoolExecutor(max_workers=self.workers) as executor:
                for n,(i,r,bars) in enumerate(executor.map(one,target_ids),1):
                    if r:
                        reviews[i] = r
                        scanned += r.get('dataDate')==stamp
                        if bars and (r['limit'] or r['yearHigh']):
                            charts.append((stamp,i,dumps([x[:5] for x in bars[-60:]])))
                    if n % 250 == 0:
                        self.store.put('status', {'state':'running','day':stamp,'message':f'{stamp} 正在更新 {n}/{len(target_ids)} 只信号及在池股票的日线。'})
            if datetime.now(CN).date()!=day:
                raise ValueError('采集跨过北京时间午夜，取消发布以免混入次日行情')
            signal_rows = [r for r in reviews.values() if r['limit'] or r['yearHigh']]
            # A manual rerun must not replace a confirmed high list with an unavailable one.
            if not high_ready and old_report.get('highSource')=='ths-year' and old_report.get('highReady'):
                raise ValueError('同花顺一年新高本次无法确认，保留已有当日完整快照')
            report = dict(total=len(target_ids), scanned=scanned,highSource='ths-year',highReady=high_ready,
                          limitSource='eastmoney_pool', taxonomy=taxonomy,
                          published=datetime.now(CN).isoformat(timespec='minutes'), note='；'.join(notes))
            with self.store.db() as db:
                db.execute('INSERT OR REPLACE INTO batches VALUES (?,?,?)', (stamp,dumps(report),dumps(signal_rows)))
                self.store.index_signals(db, stamp, signal_rows)
                db.execute('DELETE FROM event_chart WHERE day=?', (stamp,))
                db.executemany('INSERT INTO event_chart VALUES (?,?,?)', charts)
                db.execute('DELETE FROM review')
                db.executemany('INSERT INTO review VALUES (?,?)', [(i,dumps(r)) for i,r in reviews.items()])
                db.execute('INSERT OR REPLACE INTO cache VALUES (?,?)',('status',dumps({'state':'ok','day':stamp})))
            LOG.info('%s 已发布 %d 只信号',stamp,len(signal_rows))
            return 'ok' if hot_ok and high_ready else 'failed'
        except Exception as exc:
            LOG.exception('%s 更新失败',stamp)
            self.store.put('status', {'state':'failed','day':stamp,'message':f'{stamp} 更新失败，保留最近一次已发布快照。原因：{str(exc)[:160]}'})
            return 'failed'

    def schedule(self, stop):
        finished, next_attempt = None, 0
        while not stop.is_set():
            now = datetime.now(CN)
            if now.weekday() < 5 and now.hour >= 18 and finished != now.date() and time.monotonic() >= next_attempt:
                state = self.run(now.date())
                if state != 'failed':
                    finished = now.date()
                next_attempt = time.monotonic() + (1800 if state=='failed' else 0)
            stop.wait(15)


def handler(store, page, port):
    class Handler(BaseHTTPRequestHandler):
        def valid_host(self):
            return self.headers.get('Host') == f'127.0.0.1:{port}'

        def reply(self, status, payload, is_page=False):
            data = page if is_page else dumps(payload).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', ('text/html' if is_page else 'application/json')+'; charset=utf-8')
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self.valid_host():
                return self.reply(403, {'error':'仅在指定本机地址访问'})
            target = urlsplit(self.path)
            if target.path=='/':
                return self.reply(200,None,True)
            query = parse_qs(target.query)
            day = query.get('date',[''])[0]
            if target.path=='/api/state':
                return self.reply(200, store.state(day))
            if target.path=='/api/chart':
                id_ = query.get('id',[''])[0]
                if not ID.fullmatch(id_) or not re.fullmatch(r'\d{4}-\d\d-\d\d',day):
                    return self.reply(400, {'error':'缺少有效的股票代码或交易日期'})
                return self.reply(200,store.chart(id_,day))
            return self.reply(404,{'error':'找不到页面'})

        def do_POST(self):
            if not self.valid_host() or self.headers.get('Origin') != f'http://127.0.0.1:{port}' or self.headers.get('X-Closebook')!='1':
                return self.reply(403,{'error':'只接受本机页面发起的写操作'})
            if self.path!='/api/pool' or self.headers.get_content_type()!='application/json':
                return self.reply(404,{'error':'找不到接口'})
            try:
                length = int(self.headers.get('Content-Length','0'))
                if not 0 < length <= 90000:
                    raise ValueError('提交数据大小无效')
                obj = json.loads(self.rfile.read(length))
                if not isinstance(obj,dict):
                    raise ValueError('提交格式无效')
                act, ids, day = obj.get('action'), obj.get('ids'), obj.get('date','')
                if act not in ('add','remove','restore') or not isinstance(ids,list) or not 0<len(ids)<=7000 or not isinstance(day,str) or any(not isinstance(i,str) or not ID.fullmatch(i) for i in ids):
                    raise ValueError('操作或股票代码无效')
                store.change_pool(act,list(dict.fromkeys(ids)),day)
            except (ValueError, UnicodeError) as exc:
                return self.reply(400,{'error':str(exc)[:140]})
            return self.reply(200,{'ok':True})
    return Handler


def self_test():
    import tempfile
    d = date(2026,11,24)
    stamp = d.isoformat()
    dates = [d-timedelta(days=i) for i in range(500,-1,-1)]
    bars = [[t.isoformat(),20+i,21+i,19+i,20+i,100] for i,t in enumerate(t for t in dates if t.weekday()<5)]
    r = analyze(bars,d)
    assert r['trend']=='up' and r['yearHigh'] is None
    assert analyze(bars[-20:],d)['trend']=='pending'
    assert analyze(bars[:-1],d)['trend']=='pending'
    falling = [[t[0], 460-i, 461-i, 459-i, 460-i, 100] for i,t in enumerate(bars)]
    assert analyze(falling,d)['trend']=='down'
    assert code_id('000001.SZ')=='SZ000001' and code_id('920118')=='BJ920118'
    requested=[]
    def fake_pages(page):
        requested.append(page)
        following={1:['BK01','BK02'],2:['BK03','BK04'],3:['BK05']}
        return {'data':{'total':5,'diff':{str(i):{'f12':c} for i,c in enumerate(following[page])}}}
    assert [r['f12'] for r in collect_pages(fake_pages)]==['BK01','BK02','BK03','BK04','BK05']
    assert requested==[1,2,3]
    for broken in (lambda p: fake_pages(1), lambda p: fake_pages(p) if p<3 else {'data':{'total':5,'diff':[]}}):
        try:
            collect_pages(broken)
        except ValueError:
            pass
        else:
            raise AssertionError('重复页或缺页不应作为完整目录')
    assert pool_days([('2026-11-23','医药生物',['创新药']),('2026-11-24','BK1042',['BK0944'])],True)=={
        'all':2,'industry':{'BK1042':1},'concepts':{'BK0944':1}}
    assert positive_top({'甲':0,'乙':-.1,'丙':.5})==[{'name':'丙','value':.5}]
    trade_days=['2026-11-19','2026-11-20','2026-11-23','2026-11-24']
    assert held_days(trade_days,'2026-11-20','2026-11-24')==3
    assert held_days(trade_days,'2026-11-21','2026-11-24')==2
    assert held_days(trade_days,'2026-11-25','2026-11-24')==0
    assert held_days(trade_days,'2026-11-24','2026-11-24')==1
    hit={'name':'肝素概念','code':'BK0944','value':2.1}
    pack={'concepts':{'today':[hit],'five':[hit],'flow':[]}}
    snaps={trade_days[0]:pack,trade_days[1]:{},trade_days[2]:{},trade_days[3]:{}}
    def hrow(): return hot_history(snaps,trade_days,trade_days[-1])['history']['concepts'][0]
    assert (hrow()['days'],hrow()['state'],hrow()['misses'])==(1,'off',3)
    del snaps[trade_days[2]]
    assert (hrow()['state'],hrow()['misses'])==('unknown',1)
    snaps[trade_days[-1]]=pack
    assert (hrow()['days'],hrow()['state'])==(2,'on')
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/'test.sqlite3'
        store = Store(path)
        signal = dict(id='SZ000001',name='测试股票',trend='up',limit=True,industry='银行',concepts=['人工智能','数据中心'])
        another = dict(signal,id='SH600001',name='另一只股票',concepts=['人工智能'])
        old_day = '2026-11-23'
        with store.db() as db:
            db.execute('INSERT INTO batches VALUES (?,?,?)',(old_day,'{}',dumps([dict(signal,industry='非银金融',concepts=['数据中心'])])))
            db.execute('INSERT INTO batches VALUES (?,?,?)',(stamp,'{}',dumps([signal,another])))
        store = Store(path)  # migrate old snapshots
        store.change_pool('add',['SZ000001','SH600001'],stamp)
        store.change_pool('add',['SZ000001'],stamp)
        current = store.state('')
        assert len(current['pool'])==2 and current['poolDays']=={
            'all':2,'industry':{'银行':1,'非银金融':1},'concepts':{'人工智能':1,'数据中心':2}}
        store.change_pool('remove',['SZ000001'],'')
        current = store.state('')
        assert len(current['pool'])==1 and len(current['rows'])==2 and current['poolDays']['all']==1
        with store.db() as db:
            db.execute('UPDATE pool SET joined_at=? WHERE id=?',(old_day,'SZ000001'))
            db.execute('INSERT INTO cache VALUES (?,?)',('calendar',dumps({'days':trade_days})))
        store.change_pool('restore',['SZ000001'],'')
        restored=store.state('')
        assert restored['poolDays']['all']==2 and restored['pool']['SZ000001']['heldDays']==2
        store.change_pool('remove',['SZ000001'],'')
        store.change_pool('add',['SZ000001'],stamp)
        assert store.state('')['pool']['SZ000001']['joinedAt']==datetime.now(CN).date().isoformat()
    print('离线口径与入池自检通过（未测试行情接口）')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--self-test', action='store_true', help='运行离线计算和入池自检')
    parser.add_argument('--update-now', action='store_true', help='18:00 后采集今天，然后退出')
    parser.add_argument('--force', action='store_true', help='与 --update-now 搭配，可重算今日，勿与自动任务并发')
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--workers',type=int,choices=range(1,7),default=4)
    parser.add_argument('--hot-source',choices=('pending','eastmoney'),default='eastmoney',
                        help='热门榜默认使用东方财富；pending 手动暂停')
    parser.add_argument('--db',type=Path,default=HERE/'closebook.sqlite3')
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if args.force and not args.update_now:
        parser.error('--force 必须与 --update-now 搭配')
    if not 1 <= args.port <= 65535:
        parser.error('--port 超出有效范围')
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    import akshare as ak
    store = Store(args.db)
    if args.hot_source=='pending':
        store.put('hot_status',{'state':'pending','message':'热门榜单自动采集已手动暂停。'})
    elif store.get('hot_status',{}).get('state')=='pending':
        store.put('hot_status',{'state':'idle'})
    collector = Collector(store,ak,args.workers,args.hot_source)
    if args.update_now:
        now = datetime.now(CN)
        if now.hour < 18:
            parser.error('北京时间 18:00 后才允许采集当日数据')
        return int(collector.run(now.date(),args.force)=='failed')
    page = (HERE/'closebook.html').read_text(encoding='utf-8').replace('<meta name="closebook" content="demo">','<meta name="closebook" content="live">',1).encode('utf-8')
    server = ThreadingHTTPServer(('127.0.0.1',args.port), handler(store,page,args.port))
    stop = threading.Event()
    threading.Thread(target=collector.schedule,args=(stop,),daemon=True).start()
    LOG.info('浏览器打开 http://127.0.0.1:%s（仅限本机）。',args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
    return 0


if __name__=='__main__':
    raise SystemExit(main())
