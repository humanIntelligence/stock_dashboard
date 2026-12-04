import json
import gzip
from pathlib import Path
import tempfile
import unittest
from scripts.scan_snapshots import export_scan
from scripts.archive_data import archive
from closebook_server import Store, dumps


class ScanSnapshotsTest(unittest.TestCase):
    def test_precomputed_counts_filters_pages_and_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            rows=[dict(id=f'SZ{i:06}',name=f'股票{i}',industry='银行',industries=['银行'],concepts=['科技'] if i%2 else [],
                       limit=i%2==0,yearHigh=i%3==0,pct=i//2,ma20=100+i) for i in range(20)]
            state=dict(date='2026-12-03',rows=rows,report={'highSource':'ths-year','highReady':True},
                       taxonomy={'source':'eastmoney-pool','industry':[{'name':'银行'}],'concepts':[{'name':'科技'}]})
            overview=export_scan(root,state);summary=overview['summary']
            signals=[r for r in rows if r['limit'] or r['yearHigh']]
            self.assertEqual(summary['stats'],dict(all=len(signals),limit=10,high=7,both=4))
            self.assertEqual(len(overview['page']['rows']),8)
            self.assertNotIn('ma20',overview['page']['rows'][0])
            ref=summary['all']['views']['all:pct'];listing=summary['lists'][ref]
            pages=[json.loads((root/f).read_text()) for f in listing['pages']]
            ids=[r['id'] for p in pages for r in p['rows']]
            expected=[r['id'] for r in sorted(signals,key=lambda r:(-r['pct'],r['id']))]
            self.assertEqual(ids,expected)
            self.assertEqual(listing['total'],len(expected))
            search=json.loads((root/overview['searchFile']).read_text())
            self.assertEqual(search['lists'][ref],expected)
            both=summary['lists'][summary['all']['views']['both:name']]
            self.assertEqual(both['total'],4)
            concept=json.loads((root/overview['summaryFiles']['concepts:yearHigh']).read_text())
            self.assertEqual(next(g for g in concept['groups'] if g['key']=='科技')['total'],3)
            self.assertEqual(next(g for g in concept['groups'] if g['key']=='未匹配')['total'],10)
            detail=json.loads((root/'daily/2026-12-03/stocks/SZ000000.json').read_text())
            self.assertEqual(detail['ma20'],100)
            # A future publication with changed prices produces different immutable pages.
            rows[18]['pct']=100
            changed=export_scan(root,state)
            self.assertNotEqual(changed['page'],overview['page'])
            store=Store(root/'db.sqlite3')
            with store.db() as db:
                db.execute('INSERT INTO batches VALUES (?,?,?)',(state['date'],dumps(state['report']),dumps(rows)))
            archive(root/'db.sqlite3',root/'archive-export',root)
            saved=json.loads(gzip.decompress((root/'archive-export/archive/2026-12-03.json.gz').read_bytes()))
            self.assertEqual(saved['pageSnapshot']['overview'],changed)
            for listing in changed['summary']['lists'].values():
                for file in listing['pages']:
                    self.assertIn(file,saved['pageSnapshot']['files'])
