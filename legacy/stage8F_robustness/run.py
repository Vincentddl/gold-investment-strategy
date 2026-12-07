import numpy as np,pandas as pd
from pathlib import Path
from engine import sim
P=Path(__file__).resolve().parent
p=pd.read_csv(P/'inputs/price.csv',parse_dates=['Date']).set_index('Date').Close; d=p.index; days=np.r_[0,np.diff(d.values).astype('timedelta64[D]').astype(int)].astype(float)
rows=[]; returns={}; ledgers={}; schedules={}
for m in 'ABC':
 t=pd.read_csv(P/f'inputs/{m}.csv',parse_dates=['Date']).set_index('Date').target.reindex(d); v=t.iloc[1:].dropna(); g=v.groupby(v.index.to_period('M')); modes={'weekly':v.index,'biweekly_0':v.index[::2],'biweekly_1':v.index[1::2]}
 for k in range(4): modes[f'month_order_{k+1}']=g.nth(k).index if False else pd.DatetimeIndex([a.index[k] for _,a in g if len(a)>k])
 # calendar thresholds: first eligible scheduled order on or after day 15/22; no looking at future orders
 for k in [15,22]:
  z=v[v.index.day>=k]; modes[f'month_day_{k}']=z.groupby(z.index.to_period('M')).head(1).index
 for mode,ix in modes.items():
  u=t.copy();u.iloc[1:]=np.nan;u.loc[ix]=t.loc[ix]; schedules[m,mode]=u
  st,o=sim(p.values,days,u.values,100000.,.00025,5.,.0005,.03,.02); nav=o[:,0]; r=nav/np.r_[100000.,nav[:-1]]-1; returns[m,mode]=r;ledgers[m,mode]=nav
  rows.append([m,mode,len(ix)+1,*st[:13]])
cols=['model','schedule','orders','cagr','mdd','vol','sharpe','final','fees','slip','turnover','trades','interest','weight','gap','skips']; df=pd.DataFrame(rows,columns=cols);df.to_csv(P/'metrics.csv',index=False)
# subperiods and rolling 3 calendar year windows, inherited holdings
period=[]
for (m,s),r in returns.items():
 for start,end in [('2017-11-13','2020-12-31'),('2021-01-01','2023-12-31'),('2024-01-01','2026-11-23'),('2025-06-06','2026-11-23')]+[(f'{y}-01-01',f'{y+2}-12-31') for y in range(2018,2024)]:
  mask=(d>=start)&(d<=end); a=r[mask]; yr=(d[mask][-1]-d[mask][0]).days/365.25; n=np.r_[1,np.cumprod(1+a)]; period.append([m,s,start,end,n[-1]**(1/yr)-1,np.min(n/np.maximum.accumulate(n)-1),a.std(ddof=1)*np.sqrt(252)])
pd.DataFrame(period,columns=['model','schedule','start','end','cagr','mdd','vol']).to_csv(P/'periods.csv',index=False)
# paired circular block bootstrap on daily log return difference, annualized using actual row count/year; fixed ex-post risk scaling with cash daily returns
rng=np.random.default_rng(20261207); N=len(d); annual=N/(days.sum()/365.25); cash=(1.02)**(days/365.25)-1; boot=[]
for (m,s),r in returns.items():
 if s=='weekly':continue
 w=returns[m,'weekly']; scale=min(1.,r.std()/w.std()); scale_r=min(1.,w.std()/r.std()); a=cash+scale_r*(r-cash); b=cash+scale*(w-cash)
 for typ,delta in [('raw',np.log1p(r)-np.log1p(w)),('risk_scaled',np.log1p(a)-np.log1p(b))]:
  for block in [20,60,120]:
   idx=(rng.integers(0,N,size=(2000,int(np.ceil(N/block)),1))+np.arange(block))%N; z=delta[idx.reshape(2000,-1)[:,:N]].mean(axis=1)*annual; lo,hi=np.quantile(z,[.025,.975]); pv=min(1.,2*min((np.sum(z<=0)+1)/2001,(np.sum(z>=0)+1)/2001));boot.append([m,s,typ,block,delta.mean()*annual,lo,hi,pv,scale_r,scale])
b=pd.DataFrame(boot,columns=['model','schedule','type','block','annual_log_diff','lo','hi','p','scale_candidate','scale_weekly']); b['holm']=np.nan
for _,g in b.groupby(['type','block']):
 ix=g.p.sort_values().index; b.loc[ix,'holm']=np.minimum(1,np.maximum.accumulate(b.loc[ix,'p'].values*np.arange(len(ix),0,-1)))
b.to_csv(P/'bootstrap.csv',index=False)
pd.DataFrame(ledgers,index=d).to_csv(P/'nav.csv');print(df[['model','schedule','cagr','mdd','vol','trades']].to_string(index=False));print(b[(b.block==60)&(b.type=='risk_scaled')].to_string(index=False))
