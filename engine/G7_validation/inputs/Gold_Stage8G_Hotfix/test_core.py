import unittest,tempfile, pathlib, sqlite3
from core import Engine, D
C1='2026-12-07T07:00:00Z'; C2='2026-12-08T07:00:00Z'; C3='2026-12-09T07:00:00Z'; O='2026-12-07T08:00:00Z'; T='2026-12-08T08:00:00Z'; T3='2026-12-09T08:00:00Z'; START='2026-12-07T00:00:00Z'
CFG=dict(lot=100,commission=.00025,minimum=5,slippage=.0005,buffer=.03,max_jump=.15,max_delay_hours=12)
class Test(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.path=pathlib.Path(self.tmp.name)/'test.db'; self.e=Engine(self.path); self.e.version('research',CFG); self.e.account('A','research','ETF',10000,START); self.e.account('B','research','ETF',10000,START); self.e.calendar('ETF',[C1,C2,C3]); self.s=self.e.snapshot('ETF',C1,O,5,'fixture',O)
 def tearDown(self): self.e.close(); self.tmp.cleanup()
 def order(self,w=.7,a='A'): return self.e.signal(a,O,w,[self.s],O)
 def quote(self,p=5): return self.e.snapshot('ETF',C2,T,p,'fixture',T)
 def test_idempotent_signal(self): self.assertEqual(self.order(),self.order()); self.assertEqual(self.e.db.execute('select count(*) from orders').fetchone()[0],1)
 def test_idempotent_fill(self):
  o=self.order(); s=self.quote(); self.assertEqual(self.e.execute(o,s,T),self.e.execute(o,s,T)); self.assertEqual(self.e.db.execute('select count(*) from fills').fetchone()[0],1)
 def test_exact_account(self):
  f=self.e.execute(self.order(),self.quote(),T); self.assertEqual(D(f['qty']),1400); self.assertEqual(D(f['fee']),5); self.assertEqual(D(f['cash_after']),D('2991.50')); self.assertEqual(D(self.e.mark('A',f['snapshot'],T)['value']),D('9991.50'))
 def test_rollback(self):
  o=self.order(); s=self.quote()
  with self.assertRaises(RuntimeError): self.e.execute(o,s,T,fail=True)
  self.assertEqual(self.e.state(o),'PENDING'); self.assertEqual(self.e.db.execute('select count(*) from fills').fetchone()[0],0); self.assertEqual(D(self.e.one('select cash from positions where account=?',('A',))[0]),10000); self.e.execute(o,s,T)
 def test_restart(self):
  o=self.order(); s=self.quote(); f=self.e.execute(o,s,T); self.e.close(); self.e=Engine(self.path); self.assertEqual(f,self.e.execute(o,s,T))
 def test_isolation(self):
  self.e.execute(self.order(),self.quote(),T); self.assertEqual(D(self.e.one('select cash from positions where account=?',('B',))[0]),10000)
 def test_future_evidence(self):
  with self.assertRaises(ValueError): self.e.signal('A',O,.7,[self.quote()],O)
 def test_future_quote(self):
  with self.assertRaises(ValueError): self.e.snapshot('ETF',C2,T,5,'fixture',O)
 def test_negative_quote(self):
  with self.assertRaises(ValueError): self.quote(-1)
 def test_jump(self): self.assertEqual(self.e.execute(self.order(),self.quote(9),T)['state'],'BLOCKED')
 def test_late(self): self.assertEqual(self.e.execute(self.order(),self.quote(),T3)['state'],'EXPIRED')
 def test_no_calendar(self):
  with self.assertRaises(ValueError): self.e.snapshot('ETF',T3,T3,5,'fixture',T3)
 def test_no_backdate_order(self):
  with self.assertRaises(ValueError): self.e.signal('A',O,.7,[self.s],T)
 def test_immutable(self):
  self.order()
  with self.assertRaises(sqlite3.IntegrityError): self.e.db.execute('update signals set target="0"')
 def test_version_conflict(self):
  with self.assertRaises(ValueError): self.e.version('research',dict(CFG,lot=1))
 def test_affordability(self):
  f=self.e.execute(self.order(1),self.quote(),T); self.assertGreaterEqual(D(f['cash_after']),0); self.assertEqual(D(f['units_after'])%100,0)
 def test_mark_pending(self):
  self.order()
  with self.assertRaises(ValueError): self.e.mark('A',self.quote(),T)
 def test_mark_idempotent(self):
  s=self.quote(); self.assertEqual(self.e.mark('A',s,T),self.e.mark('A',s,T))
 def test_backup(self):
  o=self.order(); f=self.e.execute(o,self.quote(),T); path=pathlib.Path(self.tmp.name)/'backup.db'; self.e.backup(path); b=Engine(path); self.assertEqual(dict(b.one('select * from fills where order_id=?',(o,))),f); b.close()
 def test_sell(self):
  self.e.execute(self.order(),self.quote(),T); s2=self.quote(); o=self.e.signal('A',T,0,[s2],T); s3=self.e.snapshot('ETF',C3,T3,5,'fixture',T3); f=self.e.execute(o,s3,T3); self.assertEqual(D(f['units_after']),0); self.assertLess(D(f['qty']),0)
if __name__=='__main__': unittest.main(verbosity=2)
