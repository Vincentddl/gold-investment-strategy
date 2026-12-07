import tempfile,unittest
from pathlib import Path
from integration import Integrated
from hotfix import Cache,source_for,parse
class Tests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); p=Path(self.tmp.name); self.e=Integrated(p/'t.db'); self.c=Cache(self.e.db,p/'cache')
 def tearDown(self): self.e.close(); self.tmp.cleanup()
 def raw(self,rows): return ('observation_date,DEXCHUS\n'+rows).encode()
 def merge(self,rows): return self.c.merge('FX',self.raw(rows),source_for('FX'),'2026-12-06')
 def test_overlap(self):
  self.merge('2026-12-01,7\n'); self.assertEqual(self.merge('2026-12-01,7.0\n2026-12-02,7.1\n')['new'],1); self.assertEqual(self.c.start('FX'),'2026-11-18')
 def test_conflict(self):
  self.merge('2026-12-01,7\n'); self.assertRaises(ValueError,self.merge,'2026-12-01,8\n2026-12-02,7\n'); self.assertEqual(self.c.health()['FX']['rows'],1)
 def test_no_overlap(self):
  self.merge('2026-12-01,7\n'); self.assertRaises(ValueError,self.merge,'2026-12-02,7\n')
 def test_invalid(self):
  for x in ('NaN','-1','0'): self.assertRaises(ValueError,self.merge,'2026-12-01,'+x+'\n')
 def test_cutoff(self):
  self.merge('2026-12-01,7\n2026-12-07,7\n'); self.assertEqual(self.c.health()['FX']['rows'],1)
 def test_failure_cooldown(self):
  self.merge('2026-12-01,7\n'); calls=[]
  def fail(a,s,e): calls.append(a); raise RuntimeError('network')
  self.c.update('2026-12-06',fail,lambda _:None); self.assertEqual(len(calls),9); self.assertEqual(self.c.health()['FX']['rows'],1); self.assertEqual(self.e.db.execute('SELECT count(*) FROM alerts').fetchone()[0],5); calls.clear(); self.c.update('2026-12-06',fail,lambda _:None); self.assertEqual(calls,[])
 def test_isolation(self):
  self.merge('2026-12-01,7\n'); self.assertEqual(self.e.db.execute('SELECT count(*) FROM snapshots').fetchone()[0],0)
 def test_source(self):
  self.merge('2026-12-01,7\n'); self.assertRaises(ValueError,self.c.merge,'FX',self.raw('2026-12-01,7\n'),'other','2026-12-06')
