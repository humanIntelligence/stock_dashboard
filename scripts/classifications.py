"""Current F10 precise-concept labels, kept separate from dated signal archives."""
from datetime import date
import logging
import time


def parse_concepts(payload, code):
    rows = payload.get('ssbk')
    if not isinstance(rows, list) or not rows:
        raise ValueError('F10 未返回所属板块')
    if any(r.get('SECURITY_CODE') != code[2:] for r in rows):
        raise ValueError('F10 股票代码不符')
    # Only the provider's explicitly flagged precise concepts; do not classify region/style labels as concepts.
    return sorted({r['BOARD_NAME'].strip() for r in rows
                   if str(r.get('IS_PRECISE')) == '1' and isinstance(r.get('BOARD_NAME'), str) and r['BOARD_NAME'].strip()})


def refresh(store, day, http_get):
    import json
    cache = store.get('f10_concepts', {})
    with store.db() as db:
        ids = sorted({r['id'] for (raw,) in db.execute('SELECT rows FROM batches') for r in json.loads(raw)})
    failures = 0
    deadline = time.monotonic() + 600
    for code in sorted(ids, key=lambda i: (i.startswith('BJ'), cache.get(i, {}).get('asOf', ''))):
        old = cache.get(code, {})
        if old and (day-date.fromisoformat(old['asOf'])).days < 7:
            continue
        if failures >= 3 or time.monotonic() > deadline:
            break
        try:
            response = http_get('https://emweb.securities.eastmoney.com/PC_HSF10/CoreConception/PageAjax',
                                params={'code':code}, timeout=10)
            response.raise_for_status()
            names = parse_concepts(response.json(), code)
            cache[code] = dict(asOf=day.isoformat(), names=names, source='eastmoney-f10-precise')
            store.put('f10_concepts', cache)
            failures = 0
        except Exception as exc:
            failures += 1
            logging.warning('F10 %s: %s',code,exc)
        time.sleep(.5)
    logging.info('Current F10 classification coverage: %s/%s', len(set(ids) & cache.keys()), len(ids))
    return cache
