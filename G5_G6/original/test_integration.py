import unittest,tempfile
from pathlib import Path
from datetime import datetime,timedelta,timezone
from integration import Integrated,factors,confirm
from core import ts
class IntegrationTests(unittest.TestCase):
 def setUp(self):
    self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'paper.db';self.e=Integrated(self.path)
    self.o=datetime(2026,12,12,12,tzinfo=timezone.utc);self.start=self.o-timedelta(days=350)
 def tearDown(self): self.e.close();self.tmp.cleanup()
 def seed(self,branch='CNY'):
    e=self.e; e.setup(branch,100000,self.start.isoformat()); trend,asset=('Au99.99','518880') if branch=='CNY' else ('XAUUSD','SYN_CNY')
    days=[self.o+timedelta(days=i,hours=-4) for i in range(-330,22) if (self.o+timedelta(days=i)).weekday()<5]
    for a in (trend,asset):e.calendar(a,[d.isoformat() for d in days])
    if branch=='GLOBAL':e.calendar('USDCNY',[d.isoformat() for d in days])
    for i,d in enumerate(days):
        if d>self.o+timedelta(days=14):continue
        e.snapshot(trend,d.isoformat(),d.isoformat(),100+i*.1,'fixture',d.isoformat())
        if branch=='GLOBAL':e.snapshot('USDCNY',d.isoformat(),d.isoformat(),7,'fixture',d.isoformat())
    return asset
 def test_factors(self):self.assertEqual(factors(list(range(1,221)),[5.]*61)['T'],1);self.assertEqual(factors([5.]*220,[5.]*61)['V'],1)
 def test_confirm(self):self.assertEqual(confirm(1,0,None),0);self.assertEqual(confirm(1,0,1),.25);self.assertEqual(confirm(.1,.5,.9),.5)
 def test_weekly_restart_and_settlement(self):
    asset=self.seed();e=self.e;o=self.o.isoformat();r=e.weekly('CNY',o,o);self.assertEqual(r['models']['B']['target'],.3);self.assertEqual(r['factors']['M'],1)
    self.e.close();self.e=e=Integrated(self.path);self.assertEqual(e.weekly('CNY',o,o),r)
    due=e.one('SELECT due FROM orders WHERE id=?',(r['models']['B']['order'],))[0];s=e.snapshot(asset,due,due,5,'fixture',due);v=e.settle_session(asset,due,s,due);self.assertEqual(len(v),5);self.assertTrue(all('value' in x for x in v.values()));self.assertEqual(e.settle_session(asset,due,s,due),v)
    n=(self.o+timedelta(days=7)).isoformat();r2=e.weekly('CNY',n,n);self.assertEqual(r2['models']['B']['u'],.25);self.assertIsNone(r2['models']['HOLD']['order']);self.assertEqual(len(e.report(n)['accounts']),5)
 def test_missing_history_atomic(self):
    self.e.setup('CNY',10000,self.start.isoformat());o=self.o.isoformat()
    with self.assertRaises(ValueError):self.e.weekly('CNY',o,o)
    self.assertEqual(self.e.db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
 def test_global(self):
    self.seed('GLOBAL');o=self.o.isoformat();r=self.e.weekly('GLOBAL',o,o);self.assertEqual(r['models']['A']['target'],.3);self.assertEqual(r['factors']['T'],1)
 def test_cb_gate(self):
    for y in (2023,2024,2025):
        for m,d in ((3,31),(6,30),(9,30),(12,31)):
            self.e.add_cb(f'{y}-{m:02}-{d}',f'{y+1}-02-28T00:00:00+00:00',.1,'fixture',self.o.isoformat())
    self.e.add_cb('2026-09-30','2026-11-30T00:00:00+00:00',.01,'fixture',self.o.isoformat());self.assertEqual(self.e.gate(ts(self.o.isoformat()))[0],.75)
 def test_gap_breaks_confirmation(self):
    self.seed();o=self.o.isoformat();self.e.weekly('CNY',o,o);n=(self.o+timedelta(days=14)).isoformat();r=self.e.weekly('CNY',n,n);self.assertEqual(r['models']['B']['u'],0)
 def test_expire_missing_quote(self):
    self.seed();o=self.o.isoformat();r=self.e.weekly('CNY',o,o); expired=self.e.expire((self.o+timedelta(days=5)).isoformat());self.assertEqual(len(expired),5);self.assertEqual(self.e.state(r['models']['B']['order']),'EXPIRED')
 def test_atomic_ingest(self):
    import json
    from pipeline import ingest
    p=Path(self.tmp.name)/'input.json';o=self.o.isoformat();p.write_text(json.dumps({'verified':True,'provenance':'fixture','calendar':{'X':[o]},'quotes':[{'asset':'X','close_at':o,'available_at':o,'price':-1,'source':'fixture'}]}))
    with self.assertRaises(ValueError):ingest(self.e,p,o)
    self.assertEqual(self.e.db.execute('SELECT count(*) FROM calendar').fetchone()[0],0)
 def test_future_cb(self):
    with self.assertRaises(ValueError):self.e.add_cb('2026-09-30','2026-12-20T00:00:00Z',.1,'fixture',self.o.isoformat())
if __name__=='__main__':unittest.main()
