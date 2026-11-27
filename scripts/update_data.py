"""Daily collection, preserving prior snapshots and reviewing all historical signals."""
from datetime import datetime
import logging
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from closebook_server import CN, Collector, Store


def update(path):
    import akshare as ak
    store = Store(path)
    now = datetime.now(CN)
    # Before close, a manual deployment publishes existing data and waits for cron.
    if now.hour < 18:
        logging.info('Before 18:00 Asia/Shanghai; retaining existing snapshot')
        return 0
    with store.db() as db:
        dates = [d for (d,) in db.execute('SELECT day FROM batches ORDER BY day')]
    for day in dates:
        ids = [r['id'] for r in store.state(day)['rows']]
        if ids:
            store.change_pool('add', ids, day)
    result = Collector(store, ak, 4).run(now.date())
    return int(result == 'failed')


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(update(Path(sys.argv[1])))
