import tempfile, unittest
from pathlib import Path
from decimal import Decimal
import pandas as pd
from replay_engine import ResearchReplay, integer_reference


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'history.db'
        self.e=ResearchReplay(self.path)
        self.d0='2017-11-12T00:00:00Z';self.d1='2017-11-13T07:00:00Z';self.d2='2017-11-14T07:00:00Z'
        self.e.calendar('X',[self.d0,self.d1,self.d2])
        self.s0=self.e.snapshot('X',self.d0,self.d0,5,'fixture',self.d0)
        self.s1=self.e.snapshot('X',self.d1,self.d1,5,'fixture',self.d1)
    def tearDown(self):self.e.close();self.tmp.cleanup()
    def order(self,profile='CONTINUOUS_EXACT',target=.7):
        self.e.setup_profile('a','X',profile,self.d0,10000)
        return self.e.signal('a',self.d0,target,[self.s0],self.d0)
    def test_exact_post_fee_weight(self):
        o=self.order();self.e.execute(o,self.s1,self.d1);n=self.e.mark('a',self.s1,self.d1)
        self.assertAlmostEqual(float(n['units'])*5/float(n['value']),.7,places=13)
        self.assertAlmostEqual(float(n['cash'])+float(n['units'])*5,10000-float(self.e.one('SELECT fee FROM fills')[0]),places=10)
    def test_exact_full_allocation_affordable(self):
        o=self.order(target=1);self.e.execute(o,self.s1,self.d1)
        p=self.e.one('SELECT * FROM positions');self.assertGreaterEqual(float(p['cash']),-1e-8)
    def test_exact_idempotent_restart(self):
        o=self.order();f=self.e.execute(o,self.s1,self.d1);self.e.close();self.e=ResearchReplay(self.path)
        self.assertEqual(f,self.e.execute(o,self.s1,self.d1));self.assertEqual(self.e.one('SELECT count(*) FROM fills')[0],1)
    def test_exact_rollback(self):
        o=self.order()
        with self.assertRaises(RuntimeError):self.e.execute(o,self.s1,self.d1,fail=True)
        self.assertEqual(self.e.one('SELECT count(*) FROM fills')[0],0);self.assertEqual(self.e.state(o),'PENDING')
        self.assertEqual(float(self.e.one('SELECT cash FROM positions')[0]),10000)
    def test_future_quote_rejected(self):
        o=self.order();s=self.e.snapshot('X',self.d1,self.d2,5,'late fixture',self.d2)
        with self.assertRaises(ValueError):self.e.execute(o,s,self.d1)
    def test_cash_interest_once_and_persistent(self):
        self.order('F_2');self.e.accrue('a',self.d1);first=self.e.one('SELECT cash FROM positions')[0]
        self.e.close();self.e=ResearchReplay(self.path);self.e.accrue('a',self.d1)
        self.assertEqual(self.e.one('SELECT cash FROM positions')[0],first)
        self.assertEqual(self.e.one('SELECT count(*) FROM cash_events')[0],1)
        self.assertEqual(Decimal(first),Decimal('10000.79'))
    def test_integer_hand_calculation(self):
        idx=pd.to_datetime(['2017-11-13']);p=pd.Series([5.],index=idx);w=pd.Series([.7],index=idx)
        l=integer_reference(p,w,capital=10000).iloc[0]
        self.assertEqual(l.units,1400);self.assertEqual(l.cash,2991.50);self.assertEqual(l.nav,9991.50);self.assertEqual(l.fee,5)
    def test_integer_round_lot_and_funds(self):
        idx=pd.date_range('2017-11-13',periods=4);p=pd.Series([5.,4.,6.,5.],index=idx);w=pd.Series([1.,0.,1.,0.],index=idx)
        l=integer_reference(p,w,capital=10000)
        self.assertTrue((l.cash>=0).all());self.assertTrue((l.units%100==0).all());self.assertEqual(l.units.iloc[-1],0)
    def test_mark_pending_rejected(self):
        self.order()
        with self.assertRaises(ValueError):self.e.mark('a',self.s1,self.d1)

if __name__=='__main__':unittest.main()
