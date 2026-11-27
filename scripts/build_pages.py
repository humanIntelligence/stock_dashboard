"""Export only public market data; the SQLite database is never served by Pages."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from closebook_server import Store, HERE, dumps


def build(db_path, output):
    store = Store(db_path)
    output.mkdir(parents=True, exist_ok=True)
    data = output / 'data'
    data.mkdir(exist_ok=True)
    latest = store.state('')
    with store.db() as db:
        calendar = store.get('calendar', {}).get('days', [])
        reviews = {i: json.loads(r) for i, r in db.execute('SELECT id,payload FROM review')}
        events = [dict(id=i, day=d, industry=json.loads(ind) if ind and ind.startswith('[') else [ind], concepts=json.loads(cs))
                  for i, d, ind, cs in db.execute('SELECT id,day,industry,concepts FROM signal_members')]
    # The collector pool tracks all past signals, independent of each visitor's selection.
    latest['pool'] = {}
    latest['poolDays'] = dict(all=0, industry={}, concepts={})
    latest.update(calendar=calendar, reviews=reviews, events=events)
    if not latest['dates'] and latest['status']['state'] in ('idle', 'closed'):
        latest['status']['message'] = '等待首次盘后采集。每日北京时间 18:20 自动更新；个人股票池仅保存在当前浏览器。'
    (data / 'latest.json').write_text(dumps(latest), encoding='utf-8')
    for day in latest['dates']:
        state = store.state(day)
        # Shared metadata lives in latest.json; historical snapshots keep their own taxonomy.
        payload = {k: state[k] for k in ('date', 'report', 'rows', 'taxonomy')}
        (data / f'{day}.json').write_text(dumps(payload), encoding='utf-8')
        ids = {r['id'] for r in state['rows']} | set(reviews)
        charts = {i: bars for i in ids if (bars := store.chart(i, day))}
        (data / f'charts-{day}.json').write_text(dumps(charts), encoding='utf-8')
    html = (HERE / 'closebook.html').read_text(encoding='utf-8')
    html = html.replace('content="demo"', 'content="static"', 1)
    html = html.replace('<script>', '<script src="static-api.js"></script><script>', 1)
    html = html.replace('18:00 北京时间启动', '18:20 北京时间自动更新')
    html = html.replace('北京时间 18:00 后更新', '北京时间 18:20 自动更新')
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
