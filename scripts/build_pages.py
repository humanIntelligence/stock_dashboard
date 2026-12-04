"""Export only public market data; the SQLite database is never served by Pages."""
import argparse
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from closebook_server import Store, HERE, dumps, empty_review, held_days
from scripts.scan_snapshots import export_scan, write_asset


def build(db_path, output):
    store = Store(db_path)
    output.mkdir(parents=True, exist_ok=True)
    data = output / 'data'
    data.mkdir(exist_ok=True)
    latest = store.state('')
    current_concepts = store.get('f10_concepts', {})
    def classify(rows, taxonomy):
        for row in rows:
            if row.get('industry') and not row.get('industries'):
                row['industries'] = [row['industry']]
            row['classificationStatus'] = dict(row.get('classificationStatus') or {})
            row['classificationStatus']['industry'] = 'ready' if row.get('industries') else 'unavailable'
        if taxonomy.get('source') != 'eastmoney-grid':
            taxonomy['industry'] = [{'name':n} for n in sorted({r['industry'] for r in rows if r.get('industry')})]
        names, dates = set(), set()
        for row in rows:
            cached = current_concepts.get(row['id'])
            if cached is not None:
                row['concepts'] = cached['names']
                row['conceptCodes'] = []
                row['conceptsAsOf'] = cached['asOf']
                row['classificationStatus']['concepts'] = 'ready' if cached['names'] else 'none'
                dates.add(cached['asOf'])
                names.update(cached['names'])
        if dates:
            taxonomy.update(concepts=[{'name':n} for n in sorted(names)], conceptsUnavailable=False,
                            conceptsSource='eastmoney-f10-current', conceptsAsOf=max(dates))
            taxonomy['note'] = '概念按 F10 当前精准概念展示（截至 '+max(dates)+'），不代表历史归属；不回填历史概念上榜天数。'
        return taxonomy
    classify(latest['rows'], latest['taxonomy'])
    with store.db() as db:
        calendar = store.get('calendar', {}).get('days', [])
        reviews = {i: json.loads(r) for i, r in db.execute('SELECT id,payload FROM review')}
        events = [dict(id=i, day=d, industry=json.loads(ind) if ind and ind.startswith('[') else [ind], concepts=json.loads(cs))
                  for i, d, ind, cs in db.execute('SELECT id,day,industry,concepts FROM signal_members')]
    # The collector pool tracks all past signals, independent of each visitor's selection.
    signal_pool = {}
    with store.db() as db:
        for day, payload in db.execute('SELECT day,rows FROM batches ORDER BY day'):
            for row in json.loads(payload):
                previous = signal_pool.get(row['id'])
                first = previous['first'] if previous else day
                current = reviews.get(row['id']) or (row if row.get('dataDate') == latest['date'] else dict(row, **empty_review()))
                current = dict(current)
                if not current.get('industry') and row.get('industry'):
                    current['industry'] = row['industry']
                signal_pool[row['id']] = dict(current, first=first, last=day, joinedAt=first,
                    heldDays=held_days(calendar, first, latest['date']), heldDaysEstimated=not bool(calendar))
    classify(list(signal_pool.values()), latest['poolTaxonomy'])
    latest['signalPool'] = signal_pool
    latest['pool'] = {}
    latest['poolDays'] = dict(all=0, industry={}, concepts={})
    latest.update(calendar=calendar, reviews=reviews, events=events)
    if not latest['dates'] and latest['status']['state'] in ('idle', 'closed'):
        latest['status']['message'] = '等待首次盘后采集。每小时自动检查，交易日收盘后更新；个人股票池仅保存在当前浏览器。'
    (data / 'latest.json').write_text(dumps(latest), encoding='utf-8')
    assets = hashlib.sha256()
    overviews = {}
    for day in latest['dates']:
        state = store.state(day)
        classify(state['rows'], state['taxonomy'])
        # Shared metadata lives in latest.json; historical snapshots keep their own taxonomy.
        payload = {k: state[k] for k in ('date', 'report', 'rows', 'taxonomy')}
        encoded = dumps(payload)
        (data / f'{day}.json').write_text(encoded, encoding='utf-8')
        assets.update(encoded.encode())
        overviews[day] = export_scan(data, state)
        assets.update(dumps(overviews[day]).encode())
        ids = {r['id'] for r in state['rows']} | set(reviews)
        charts = {i: bars for i in ids if (bars := store.chart(i, day))}
        # Keep the aggregate file for already-open clients from older releases.
        (data / f'charts-{day}.json').write_text(dumps(charts), encoding='utf-8')
        chart_dir = data / 'charts' / day
        chart_dir.mkdir(parents=True, exist_ok=True)
        for code in sorted(ids):
            encoded = dumps(charts.get(code, []))
            (chart_dir / f'{code}.json').write_text(encoded, encoding='utf-8')
            assets.update((day+code+encoded).encode())
    # Pool rows already contain current reviews. Encode the full trading calendar
    # as a day bitmap, preserving holidays and old browser-local join dates.
    compact = dict(latest, format=2, assetVersion=assets.hexdigest()[:20],
                   reviews={i:r for i,r in reviews.items() if i not in signal_pool},
                   report={k:v for k,v in latest['report'].items() if k != 'taxonomy'})
    if calendar:
        start, end = date.fromisoformat(min(calendar)), date.fromisoformat(max(calendar))
        open_days = set(calendar)
        compact['calendarEncoded'] = dict(start=start.isoformat(),
            open=''.join('1' if (start+timedelta(days=i)).isoformat() in open_days else '0'
                         for i in range((end-start).days+1)))
        del compact['calendar']
    compact['version'] = hashlib.sha256(dumps(compact).encode()).hexdigest()[:20]
    filename = f"snapshot-{compact['version']}.json"
    (data / filename).write_text(dumps(compact), encoding='utf-8')
    initial = overviews.get(latest['date']) or export_scan(data, latest)
    catalog = dict(format=3,version=compact['version'],assetVersion=compact['assetVersion'],fullFile=filename,
                   dates=latest['dates'],date=latest['date'],status=latest['status'],poolIds=sorted(signal_pool),initial=initial,
                   hotFile=write_asset(data,'hot',{k:latest[k] for k in ('hot','hotTaxonomy','status')}))
    scan_filename = f"scan-{compact['version']}.json"
    (data / scan_filename).write_text(dumps(catalog),encoding='utf-8')
    (data / 'manifest.json').write_text(dumps(dict(version=compact['version'], file=filename, scanFile=scan_filename)), encoding='utf-8')
    html = (HERE / 'closebook.html').read_text(encoding='utf-8')
    html = html.replace('content="demo"', 'content="static"', 1)
    # Bundle the first snapshot and adapter so partial network failures cannot leave an empty shell.
    bootstrap = dumps(catalog).replace('<', '\\u003c')
    adapter = (HERE / 'scripts/static-api.js').read_text(encoding='utf-8')+'\n'+(HERE / 'scripts/scan-api.js').read_text(encoding='utf-8')
    html = html.replace('<script>', '<noscript>请启用 JavaScript 查看行情列表。</noscript>'
                        + '<script>window.closebookBootstrap=' + bootstrap + ';\n' + adapter + '</script><script>', 1)
    html = html.replace('复盘已入池股票；趋势标签更新，移除由你决定。', '自动汇总历次扫描命中的股票；移除与恢复仅影响当前浏览器。')
    html = html.replace('18:00 北京时间启动', '每小时自动检查（北京时间）')
    html = html.replace('北京时间 18:00 后更新', '每小时自动检查，盘中榜单会单独标注')
    html = html.replace("demo?'示例数据':'AKShare'", "demo?'示例数据':'每日行情 · 本地自选'")
    (output / 'index.html').write_text(html, encoding='utf-8')
    (output / 'static-api.js').write_text((HERE / 'scripts/static-api.js').read_text(encoding='utf-8'), encoding='utf-8')
    (output / '.nojekyll').touch()


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--db', type=Path, default=HERE / 'closebook.sqlite3')
    p.add_argument('--output', type=Path, default=HERE / 'dist')
    a = p.parse_args()
    build(a.db, a.output)
