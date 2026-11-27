"""Create durable, dated market archives alongside the recovery database."""
import argparse
import gzip
import json
from pathlib import Path
import sqlite3
import tempfile


def write_gzip(path, value):
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                         separators=(',', ':')).encode('utf-8')
    path.write_bytes(gzip.compress(payload, mtime=0))


def archive(source, output):
    output.mkdir(parents=True, exist_ok=True)
    daily = output / 'archive'
    daily.mkdir(exist_ok=True)
    # SQLite backup includes committed WAL data and provides one consistent snapshot.
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / 'snapshot.sqlite3'
        src = sqlite3.connect(f'{source.resolve().as_uri()}?mode=ro', uri=True)
        db = sqlite3.connect(snapshot)
        try:
            src.backup(db)
            batches = {day: (json.loads(report), json.loads(rows)) for day, report, rows
                       in db.execute('SELECT day,report,rows FROM batches')}
            hot = {day: json.loads(boards) for day, boards in db.execute('SELECT day,boards FROM hot_batches')}
            index = []
            for day in sorted(set(batches) | set(hot)):
                report, rows = batches.get(day, (None, None))
                # Use saved event charts, never reconstruct old days using today's cache.
                charts = {code: json.loads(bars) for code, bars in db.execute(
                    'SELECT id,bars FROM event_chart WHERE day=? ORDER BY id', (day,))}
                filename = f'{day}.json.gz'
                write_gzip(daily / filename, dict(schemaVersion=1, date=day,
                    report=report, rows=rows, charts=charts, hotBoards=hot.get(day)))
                index.append(dict(date=day, file=filename, signalCount=len(rows) if rows is not None else None,
                                  chartCount=len(charts), hasHotBoards=day in hot))
        finally:
            src.close()
            db.close()
        (output / 'closebook.sqlite3.gz').write_bytes(gzip.compress(snapshot.read_bytes(), mtime=0))
    (daily / 'index.json').write_text(json.dumps(dict(schemaVersion=1, dates=index),
        ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (output / 'README.md').write_text('''# 每日行情存档

- `archive/index.json`：交易日归档目录。
- `archive/YYYY-MM-DD.json.gz`：当天的扫描报告、股票信号（含分类与趋势）、已保存 K 线及热门板块榜单。解压后为 UTF-8 JSON。
- `closebook.sqlite3.gz`：累计数据库，供下一次任务恢复，包含历史快照、日线缓存等。

仅归档实际取得的数据。缺失的扫描或热门榜为 null，不代表零条结果；非交易日和完全失败的采集不生成虚假交易日。
同一天补采会更新该日文件，旧版本可通过 Git 提交历史找回。此分支只保存公开行情，不保存访客的浏览器自选池。
''', encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    archive(args.db, args.output)
