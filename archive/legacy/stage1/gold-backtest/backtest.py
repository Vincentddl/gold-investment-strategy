import pandas as pd, numpy as np, zipfile, pathlib, argparse
p=argparse.ArgumentParser();p.add_argument('--input',default='/mnt/data');p.add_argument('--output',default='/mnt/data/gold-backtest');a=p.parse_args(); root=pathlib.Path(a.input); out=pathlib.Path(a.output);out.mkdir(parents=True,exist_ok=True)
with zipfile.ZipFile(root/'XAUUSD-Gold-Price-main.zip') as z:
 g=pd.read_csv(z.open(next(n for n in z.namelist() if n.endswith('XAU_1d_data.csv'))),sep=';');g.index=pd.DatetimeIndex(pd.to_datetime(g.pop('Date'))).normalize();g=g.sort_index(); assert not g.index.duplicated().any();assert (g.Close>0).all();g=g.iloc[:-1].copy()
with zipfile.ZipFile(root/'fredgraph.zip') as z:
 frames=[pd.read_csv(z.open(n),parse_dates=['observation_date']).set_index('observation_date') for n in ['daily.csv','daily,_7-day.csv','weekly,_as_of_wednesday.csv']]
raw=pd.concat(frames,axis=1).sort_index(); cal=pd.date_range('2003-01-01',g.index.max()+pd.Timedelta(days=10),freq='D'); x=g.copy()
# conservative availability lags: rates 2 business days, broad dollar and FX 7 calendar days, Wednesday balance sheet 2 calendar days. Not true vintage data.
for c in raw:
 s=raw[c].dropna(); s=s[s.index<=g.index.max()]; s.index=s.index+(pd.offsets.BDay(2) if c in ['DFII10','DGS2','DFF','DTB3','DGS10'] else pd.Timedelta(days=2 if c=='WALCL' else 7));s=s.groupby(level=0).last(); x[c]=s.reindex(cal).ffill(limit=14).reindex(x.index)
# contemporaneous FX for realized synthetic CNY return, not a trading signal
x['FX_mark']=raw.DEXCHUS.dropna().reindex(cal).ffill(limit=14).reindex(x.index); x['CNY']=x.Close*x.FX_mark/31.1034768
x['ma50']=x.Close.rolling(50).mean();x['ma200']=x.Close.rolling(200).mean();x['trend']=np.where((x.Close>x.ma200)&(x.ma200>x.ma200.shift(20)),1,np.where((x.Close<x.ma200)&(x.ma200<x.ma200.shift(20)),-1,0));x['real_change']=x.DFII10.diff(63);x['spread']=x.DFF-x.DGS2;x['policy_change']=x.spread.diff(20);x['usd_change']=x.DTWEXBGS.pct_change(63,fill_method=None);x['growth']=x.WALCL/x.WALCL.shift(65)-1;x['accel']=x.growth-x.growth.shift(65);x['vol20']=x.Close.pct_change().rolling(20).std()*np.sqrt(252);x['vol60']=x.Close.pct_change().rolling(60).std()*np.sqrt(252)
def score(s,t,sign=1):return pd.Series(np.where(s>=t,sign,np.where(s<=-t,-sign,0)),index=s.index).where(s.notna())
x['real']=score(x.real_change,.25,-1);x['policy']=score(x.policy_change,.25);x['usd']=score(x.usd_change,.03,-1);x['liquidity']=score(x.growth,.01);x['acceleration']=score(x.accel,.01);x['macro']=(25*x.real+15*x.policy+15*x.usd)/55;x['partial_score']=(25*x.real+15*x.policy+15*x.usd+20*x.trend)/75
x=x.loc['2006-01-01':].dropna(subset=['real','policy','usd','growth','accel','CNY','ma200','vol60']).copy(); print('range',x.index.min(),x.index.max(),len(x))
# last available session per week; target observed at close, executed at following session close, then earns next session return
weekly=x.groupby(x.index.to_period('W-FRI')).tail(1); targets=pd.DataFrame(index=x.index); targets['Hold']=1;targets['Fixed50']=.5;targets['MA200']=(x.Close>x.ma200).astype(float)
for name,col in [('Real','real'),('PolicyProxy','policy'),('BalanceGrowth','liquidity'),('BalanceAcceleration','acceleration'),('Dollar','usd')]:targets[name]=(x[col]+1)/2
targets['Macro3']=((x.macro+1)/2).clip(0,1);targets['Partial4']=((x.partial_score+1)/2).clip(0,1)
# experimental dual-layer proxy, not full v2/v3: macro cap, trend timing; no ETF or CB, no actual QE classification
cap=pd.Series(np.where(x.macro>=.4,1,np.where(x.macro<=-.4,.25,.5)),index=x.index); timing=pd.Series(np.where(x.trend==1,1,np.where(x.trend==-1,.25,.5)),index=x.index);targets['DualProxy']=cap*timing;targets['DualProxyVol']=targets.DualProxy*(.15/x[['vol20','vol60']].max(axis=1)).clip(upper=1);targets['MA200Vol']=targets.MA200*(.15/x[['vol20','vol60']].max(axis=1)).clip(upper=1)
# weekly confirmation and capped changes for dual proxy only, identical risk policy for both variants
for c in ['DualProxy','DualProxyVol']:
 vals=targets.loc[weekly.index,c]; prev=0.; prev_raw=None; result=[]
 for v in vals:
  if prev_raw is not None:
   # require two consecutive directional indications, not equal continuous vol values
   if (v-prev)*(prev_raw-prev)>0: prev+=np.clip(v-prev,-.25,.25)
  prev_raw=v;result.append(prev)
 targets.loc[weekly.index,c]=result
for n in [120,150,180,220,250]:
 # compute on original prehistory
 ma=g.Close.rolling(n).mean().reindex(x.index);targets[f'MA{n}']=(x.Close>ma).astype(float)
for n in [20,40,63,120]:
 for t in [.10,.25,.50]:
  # use pre-start data for windows is not necessary after warmup; use available cleaned sample, missing targets neutral
  s=x.DFII10.diff(n);targets[f'Real_{n}_{t}']=((score(s,t,-1)+1)/2).fillna(.5)
w=targets.loc[weekly.index].reindex(x.index).ffill().shift(1).fillna(0); # execution at next close
# start all portfolios at same first executable close (first weekly decision then next session)
exec_days=set(x.index[x.index.get_loc(d)+1] for d in weekly.index if x.index.get_loc(d)+1<len(x)); start=x.index[x.index.get_loc(weekly.index[0])+1]; x=x.loc[start:]; w=w.loc[start:];
def run(price, cash=False):
 ret=price.pct_change().fillna(0); cr=(x.DTB3.clip(lower=0)/100/252).shift(1).fillna(0) if cash else pd.Series(0,index=x.index)
 result={};turn={}; realized={}
 for c in w:
  # drift prior holdings with daily returns; rebalance at each weekly execution close
  wealth=1.; holding=0.; nav=[]; ts=[]; rs=[]
  for i,(dt,r) in enumerate(ret.items()):
   gross=1+holding*r+(1-holding)*cr.loc[dt];wealth*=gross;holding=holding*(1+r)/gross
   change=0.
   if i==0 or dt in exec_days:
    desired=w[c].iloc[i];change=abs(desired-holding);wealth*=1-.001*change;holding=desired
   nav.append(wealth);ts.append(change);rs.append(holding)
  result[c]=nav;turn[c]=ts;realized[c]=rs
 return pd.DataFrame(result,index=x.index),pd.DataFrame(turn,index=x.index),pd.DataFrame(realized,index=x.index)
def metrics(nav,turn,hold,currency):
 rows=[]
 for label,lo,hi in [('Full','2006','2025-06-05'),('Train','2006','2014-12-31'),('Validation','2015','2019-12-31'),('Test','2020','2025-06-05')]:
  for c in nav:
   s=nav.loc[lo:hi,c];r=nav[c].pct_change().loc[s.index].dropna(); years=(s.index[-1]-s.index[0]).days/365.25; base=nav[c].shift(1).loc[s.index[0]];base=1 if pd.isna(base) else base; equity=np.r_[base,s.values];cagr=(equity[-1]/base)**(1/years)-1;dd=(equity/np.maximum.accumulate(equity)-1).min();vol=r.std()*np.sqrt(252);sh=r.mean()/r.std()*np.sqrt(252) if r.std()>0 else np.nan
   rows.append([currency,label,c,s.index[0],s.index[-1],cagr,dd,vol,sh,cagr/abs(dd) if dd else np.nan,hold.loc[s.index,c].mean(),turn.loc[s.index,c].sum()/years])
 return pd.DataFrame(rows,columns=['currency','period','strategy','start','end','CAGR','MDD','vol','Sharpe_RF0','Calmar','mean_weight','annual_turnover'])
allm=[]
for label,price,cash in [('USD',x.Close,False),('CNY_synthetic',x.CNY,False),('USD_cash_proxy',x.Close,True)]:
 nav,turn,hold=run(price,cash);allm.append(metrics(nav,turn,hold,label));nav.to_csv(out/f'nav_{label}.csv');hold.to_csv(out/f'weights_{label}.csv')
m=pd.concat(allm);m.to_csv(out/'metrics.csv',index=False)
# predictive association on weekly snapshots; overlapping future horizons, descriptive only
rows=[]
for f in ['real','policy','liquidity','acceleration','usd','trend']:
 for h in [20,60,120,252]:
  fut=x.Close.shift(-h)/x.Close-1; d=pd.DataFrame({'signal':x[f],'future':fut}).loc[weekly.index.intersection(x.index)].dropna();base=d.future.mean()
  for state in [-1,0,1]:
   s=d.loc[d.signal==state,'future'];rows.append([f,h,state,len(s),s.mean(),s.median(),(s>0).mean(),base])
pd.DataFrame(rows,columns=['factor','horizon','signal','n_overlapping','mean','median','win_rate','unconditional_mean']).to_csv(out/'factor_events.csv',index=False)
x.to_csv(out/'clean_factors.csv');print(m[(m.currency=='USD')&(m.period.isin(['Full','Test']))&(~m.strategy.str.contains('_'))].round(4).to_string(index=False));print(pd.read_csv(out/'factor_events.csv').query('horizon==60 and signal!=0').round(4).to_string(index=False))
