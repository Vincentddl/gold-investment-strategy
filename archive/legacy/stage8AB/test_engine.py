import unittest, numpy as np,pandas as pd
from engine import simulate,orders,signals
class Tests(unittest.TestCase):
 def setUp(self): self.i=pd.bdate_range('2020-01-01',periods=300)
 def test_flat(self):
  p=pd.Series(10.,self.i);t=pd.Series(.5,self.i);self.assertTrue(np.allclose(simulate(p,t,0).nav,1))
 def test_hold(self):
  p=pd.Series(np.arange(1,301),self.i);t=pd.Series(np.nan,self.i);t.iloc[0]=1;self.assertTrue(np.allclose(simulate(p,t,0).nav,p/p.iloc[0]))
 def test_cash(self):
  p=pd.Series(np.arange(1,301),self.i);self.assertTrue(np.allclose(simulate(p,p*0).nav,1))
 def test_fee(self):
  p=pd.Series(10.,self.i);t=pd.Series(.5,self.i);l=simulate(p,t);self.assertAlmostEqual(l.fee.iloc[0],.001*.5/1.0005);self.assertTrue(np.allclose(l.fee.iloc[1:],0))
 def test_no_same_day_return(self):
  p=pd.Series(10.,self.i);p.iloc[1:]=20;t=pd.Series(np.nan,self.i);t.iloc[1]=1;self.assertAlmostEqual(simulate(p,t,0).nav.iloc[1],1)
 def test_confirmation(self):
  a=orders(pd.Series(1.,self.i));self.assertTrue(np.allclose(a.dropna().iloc[:5],[.3,.3,.475,.65,.825]));self.assertTrue((a.dropna().diff().abs().dropna()<=.175+1e-12).all())
 def test_future_orders(self):
  r=pd.Series(.8,self.i);a=orders(r);r.iloc[150:]=.1;pd.testing.assert_series_equal(a.iloc[:150],orders(r).iloc[:150])
 def test_self_financing(self):
  p=pd.Series(np.linspace(10,30,300),self.i);t=pd.Series(np.resize([0,.3,1,.5],300),self.i);l=simulate(p,t);before=l.units.shift(fill_value=0)*p+l.cash.shift(fill_value=1);self.assertTrue(np.allclose(before-l.fee,l.nav));self.assertTrue(np.allclose(l.fee,.001*l.trade.abs()));self.assertTrue(np.allclose(l.weight,t))
 def test_missing(self):
  r=pd.Series(1.,self.i);r.iloc[:30]=np.nan;self.assertTrue((orders(r).iloc[1:30].dropna().empty))
 def test_future_factors(self):
  x=pd.DataFrame({'Close':np.linspace(10,30,300),'DEXCHUS':7.},index=self.i);cb=pd.DataFrame({'period':pd.date_range('2014-03-31',periods=30,freq='QE'),'cb_supply_ratio':np.linspace(.02,.3,30)});a=signals(x,cb,'CNY',True);x.loc[self.i[260]:,'Close']*=2;cb.loc[cb.period>self.i[259],'cb_supply_ratio']=9;pd.testing.assert_frame_equal(a.iloc[:260],signals(x,cb,'CNY',True).iloc[:260])
if __name__=='__main__': unittest.main()
