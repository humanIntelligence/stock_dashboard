"""Precompute scan summaries, filters, ordering and eight-row pages at publish time."""
import hashlib
from closebook_server import dumps

PAGE_SIZE = 8
LIST_FIELDS = ('id','name','industry','industries','concepts','conceptsAsOf','pct','limit','yearHigh','h250','h52')


def write_asset(root, folder, value):
    encoded = dumps(value)
    digest = hashlib.sha256(encoded.encode()).hexdigest()[:20]
    path = root / folder / (digest+'.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(encoded, encoding='utf-8')
    return str(path.relative_to(root))


def export_scan(root, state):
    day, taxonomy = state['date'], state['taxonomy']
    rows = state['rows']
    projected = {r['id']:{k:r[k] for k in LIST_FIELDS if k in r} for r in rows}
    detail_dir = root / 'daily' / day / 'stocks'
    detail_dir.mkdir(parents=True, exist_ok=True)
    for row in rows:
        (detail_dir / (row['id']+'.json')).write_text(dumps(row), encoding='utf-8')
    search = dict(text={r['id']:' '.join(str(v) for v in [r.get('id',''),r.get('name',''),r.get('industry',''),
                   r.get('industryCode',''),*(r.get('industries') or []),*(r.get('industryCodes') or []),
                   *(r.get('concepts') or []),*(r.get('conceptCodes') or [])]).lower() for r in rows}, lists={})
    summary_files, summaries, lists = {}, {}, {}

    def list_ref(selected):
        ids = [r['id'] for r in selected]
        key = hashlib.sha256(dumps(ids).encode()).hexdigest()[:16]
        if key not in lists:
            pages = [write_asset(root,'daily/pages',dict(date=day,rows=[projected[i] for i in ids[n:n+PAGE_SIZE]]))
                     for n in range(0,len(ids),PAGE_SIZE)]
            lists[key] = dict(total=len(ids), pages=pages)
            search['lists'][key] = ids
        return key

    official = state['report'].get('highSource') == 'ths-year'
    for high in (['yearHigh'] if official else ['h250','h52']):
        signals = [r for r in rows if r.get('limit') or r.get(high)]
        stats = dict(all=len(signals),limit=sum(bool(r.get('limit')) for r in signals),
                     high=sum(bool(r.get(high)) for r in signals),
                     both=sum(bool(r.get('limit') and r.get(high)) for r in signals))
        for dim in ('industry','concepts'):
            coded = taxonomy.get('source')=='eastmoney-grid' and not (dim=='concepts' and taxonomy.get('conceptsSource'))
            def memberships(row):
                if dim=='industry':
                    return ((row.get('industryCodes') or ([row['industryCode']] if row.get('industryCode') else [])) if coded else
                            (row.get('industries') or ([row['industry']] if row.get('industry') else [])))
                return row.get('conceptCodes' if coded else 'concepts') or []
            boards = taxonomy.get(dim, [])
            if taxonomy.get('source')=='legacy':
                boards = [{'name':n} for n in sorted({n for r in signals for n in memberships(r)})]
            groups, refs = [], {}
            for board in [dict(name='全部',key=''),*boards,dict(name='未匹配')]:
                key = board.get('key',(board.get('code') or board['name']) if coded else board['name'])
                selected = [r for r in signals if not key or (not memberships(r) if key=='未匹配' else key in memberships(r))]
                views = {}
                for flag in ('all','limit','high','both'):
                    filtered = [r for r in selected if flag=='all' or (r.get('limit') if flag=='limit' else r.get(high) if flag=='high' else r.get('limit') and r.get(high))]
                    for order in ('name','pct'):
                        ordered = sorted(filtered,key=(lambda r:r['id']) if order=='name' else
                                         (lambda r:(-(r['pct'] if r.get('pct') is not None else float('-inf')),r['id'])))
                        ref = list_ref(ordered);views[flag+':'+order]=ref;refs[ref]=lists[ref]
                groups.append(dict(board,key=key,total=len(selected),a=sum(bool(r.get('limit')) for r in selected),
                                   b=sum(bool(r.get(high)) for r in selected),days=None,views=views))
            all_group, rest = groups[0], sorted(groups[1:],key=lambda g:-g['total'])
            summary = dict(date=day,dim=dim,high=high,stats=stats,all=all_group,groups=rest,lists=refs,
                           peak=max([1]+[n for g in rest for n in (g['a'],g['b'])]),
                           taxonomy={k:v for k,v in taxonomy.items() if k not in ('industry','concepts')})
            # Catalog order is independent of frequency; include all real groups.
            summary['taxonomy'][dim]=[{k:v for k,v in g.items() if k not in ('total','a','b','days','views','key')} for g in rest if g['key']!='未匹配']
            summaries[dim+':'+high]=summary
            summary_files[dim+':'+high]=write_asset(root,'daily/summaries',summary)
    default_high = 'yearHigh' if official else 'h250'
    summary = summaries['industry:'+default_high]
    initial = lists[summary['all']['views']['all:pct']]
    page = dict(date=day,rows=[])
    if initial['pages']:
        import json
        page=json.loads((root/initial['pages'][0]).read_text())
    overview = dict(date=day,report={k:v for k,v in state['report'].items() if k!='taxonomy'},
                    summary=summary,page=page,summaryFiles=summary_files,
                    searchFile=write_asset(root,'daily/search',search))
    path = root / 'daily' / day / 'overview.json'
    path.write_text(dumps(overview),encoding='utf-8')
    return overview
