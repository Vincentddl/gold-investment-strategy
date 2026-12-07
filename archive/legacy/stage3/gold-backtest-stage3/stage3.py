import numpy as np,pandas as pd,pathlib,argparse
p=argparse.ArgumentParser();p.add_argument('--stage1',default='/mnt/data/gold-backtest');p.add_argument('--output',default='/mnt/data/gold-backtest-stage3');a=p.parse_args();out=pathlib.Path(a.output);out.mkdir(exist_ok=True,parents=True)
x=pd.read_csv(pathlib.Path(a.stage1)/'clean_factors.csv',index_col=0,parse_dates=True); old=pd.read_csv(pathlib.Path(a.stage1)/'weights_USD.csv',index_col=0,parse_dates=True);idx=x.index;n=len(x);weekly=x.groupby(idx.to_period('W-FRI')).tail(1).index;loc=idx.get_indexer(weekly)+1;execute=np.zeros(n,bool);execute[0]=True;execute[loc[loc<n]]=True
cap=np.where(x.macro>=.4,1,np.where(x.macro<=-.4,.25,.5));tim=np.where(x.trend==1,1,np.where(x.trend==-1,.25,.5));vol=x[['vol20','vol60']].max(axis=1).values
# identical execution filter across factorial groups; initial target for exact replication only for original dual model
raws={'Fixed':np.ones(n),'VolOnly':np.minimum(1,.15/vol),'Macro':cap,'MacroVol':cap*np.minimum(1,.15/vol),'Trend':tim,'TrendVol':tim*np.minimum(1,.15/vol),'Dual':cap*tim,'DualVol':cap*tim*np.minimum(1,.15/vol)}
def smooth(raw,initial=0,prev_raw=None):
 target=np.zeros(n);prev=initial;target[0]=prev
 for j in loc[loc<n]:
  v=raw[j-1]
  if prev_raw is not None and (v-prev)*(prev_raw-prev)>0:prev+=np.clip(v-prev,-.25,.25)
  prev_raw=v;target[j]=prev
 return pd.Series(np.where(execute,target,np.nan)).ffill().values
# stage1 begins with zero dual targets after first signal; first prior raw is unknowable from truncated cleaned file but first signal is reconstructed from first available row as proxy. Validate actual dual targets and use shared fresh start for all instead.
base={k:smooth(v) for k,v in raws.items()}; base['Fixed']=np.ones(n)
# all groups except fixed start at zero with same confirmation; pure volatility control grid scaled BEFORE smoothing, matching core and risk
cores=[0,.3,.6]; names=[]; cols=[]
for c in cores:
 for k,v in base.items():names.append(f'{k}_C{int(c*100)}');cols.append(c+(1-c)*v)
 for scale in np.linspace(0,1,101):
  names.append(f'VolGrid_C{int(c*100)}_{scale:.2f}');cols.append(c+(1-c)*smooth(raws['VolOnly']*scale))
for scale in np.linspace(0,1,201):names.append(f'FixedGrid_{scale:.3f}');cols.append(np.full(n,scale))
T=np.column_stack(cols); periods={'Full':('2006','2025-06-05'),'Train':('2006','2014-12-31'),'Validation':('2015','2019-12-31'),'Later':('2020','2025-06-05'),'Bear':('2012','2015-12-31')}
def sim(price,cash):
 r=price.pct_change().fillna(0).values;cash=cash.values;w=np.zeros(T.shape[1]);wealth=np.ones_like(w);nav=np.empty_like(T);weights=nav.copy();turn=nav.copy()
 for i in range(n):
  gross=1+w*r[i]+(1-w)*cash[i];wealth*=gross;w=w*(1+r[i])/gross;change=np.zeros_like(w)
  if execute[i]:change=abs(T[i]-w);wealth*=1-.001*change;w=T[i].copy()
  nav[i]=wealth;weights[i]=w;turn[i]=change
 return nav,weights,turn
rng=np.random.default_rng(20261206)
def boot(diff,block):
 # circular paired moving-block bootstrap on daily log return differences
 m=len(diff);k=int(np.ceil(m/block));starts=rng.integers(0,m,size=(2000,k)); ids=(starts[:,:,None]+np.arange(block))%m; vals=diff[ids.reshape(2000,-1)[:,:m]].mean(axis=1)*252
 return np.quantile(vals,[.025,.975]),(vals<=0).mean()
metrics=[];match=[];bootstrap=[];rolling=[]
for currency,price,cash in [('USD',x.Close,pd.Series(0.,index=idx)),('CNY',x.CNY,pd.Series(0.,index=idx)),('USD_cash',x.Close,(x.DTB3.clip(lower=0)/100/252).shift(1).fillna(0))]:
 nav,w,turn=sim(price,cash);ret=np.vstack([nav[0]-1,nav[1:]/nav[:-1]-1]);logs=np.log1p(ret); st={}; slices={}
 for period,(lo,hi) in periods.items():
  ids=np.flatnonzero((idx>=pd.Timestamp(lo))&(idx<=pd.Timestamp(hi)));i,j=ids[0],ids[-1]+1;slices[period]=(i,j);eq=np.vstack([nav[i-1] if i else np.ones(T.shape[1]),nav[i:j]]);rr=ret[i:j];years=(idx[j-1]-idx[i]).days/365.25;ex=rr-cash.values[i:j,None]; sd=ex.std(axis=0,ddof=1);sh=np.divide(ex.mean(axis=0)*np.sqrt(252),sd,out=np.full_like(sd,np.nan),where=sd>1e-12)
  s=pd.DataFrame({'CAGR':(eq[-1]/eq[0])**(1/years)-1,'vol':rr.std(axis=0,ddof=1)*np.sqrt(252),'MDD':(eq/np.maximum.accumulate(eq,axis=0)-1).min(axis=0),'Sharpe':sh,'mean_weight':w[i:j].mean(axis=0),'turnover':turn[i:j].sum(axis=0)/years},index=names);st[period]=s;metrics.append(s.loc[[z for z in names if 'Grid' not in z]].assign(currency=currency,period=period,strategy=lambda z:z.index))
 for c in cores:
  tag=f'C{int(c*100)}'; vg=[z for z in names if z.startswith('VolGrid_'+tag+'_')]; fg=[z for z in names if z.startswith('FixedGrid_')]
  for period,s in st.items():
   i,j=slices[period]
   for strat in ['DualVol','TrendVol','MacroVol','Dual','VolOnly']:
    m=strat+'_'+tag
    for group,grid in [('vol_only',vg),('fixed',fg)]:
     for mode in ['vol','mean_weight']:
      q=(s.loc[grid,mode]-s.loc[m,mode]).abs().idxmin();v=s.loc[m];b=s.loc[q];match.append(dict(currency=currency,period=period,strategy=m,group=group,mode=mode,benchmark=q,CAGR=v.CAGR,benchmark_CAGR=b.CAGR,excess=v.CAGR-b.CAGR,vol=v.vol,benchmark_vol=b.vol,MDD=v.MDD,benchmark_MDD=b.MDD))
      if period=='Full' and mode=='vol' and strat=='DualVol':
       diff=logs[i:j,names.index(m)]-logs[i:j,names.index(q)]
       for block in [20,60,120]:
        ci,pneg=boot(diff,block);bootstrap.append(dict(currency=currency,strategy=m,benchmark=q,block=block,annual_log_diff=diff.mean()*252,lower=ci[0],upper=ci[1],bootstrap_fraction_nonpositive=pneg))
  # calendar-year rolling comparator selected on preceding 3 years, matched on realized annualized volatility. no lookahead in selection. splice existing standalone comparator returns (excludes switching cost, explicitly reported).
  m='DualVol_'+tag; mi=names.index(m)
  for year in range(2010,2026):
   train=(idx>=pd.Timestamp(f'{year-3}-01-01'))&(idx<pd.Timestamp(f'{year}-01-01'));test=idx.year==year
   if not test.any():continue
   for group,grid in [('vol_only',vg),('fixed',fg)]:
    gi=[names.index(z) for z in grid]; q=gi[np.argmin(abs(ret[train][:,gi].std(axis=0)-ret[train,mi].std()))];a1=logs[test,mi];b1=logs[test,q];rolling.append(dict(currency=currency,strategy=m,year=year,group=group,benchmark=names[q],days=test.sum(),strategy_log=a1.sum(),benchmark_log=b1.sum(),strategy_vol=ret[test,mi].std()*np.sqrt(252),benchmark_vol=ret[test,q].std()*np.sqrt(252)))
 pd.DataFrame(nav[:,[names.index(z) for z in names if 'Grid' not in z]],index=idx,columns=[z for z in names if 'Grid' not in z]).to_csv(out/f'nav_{currency}.csv')
pd.concat(metrics).to_csv(out/'metrics.csv',index=False);pd.DataFrame(match).to_csv(out/'matched.csv',index=False);pd.DataFrame(bootstrap).to_csv(out/'bootstrap.csv',index=False);pd.DataFrame(rolling).to_csv(out/'rolling.csv',index=False)
print('days',n,idx[0],idx[-1]);print(pd.concat(metrics).query("currency=='USD' and period=='Full' and strategy.str.endswith('C30')",engine='python').round(4).to_string(index=False));print(pd.DataFrame(match).query("currency=='USD' and strategy=='DualVol_C30' and mode=='vol'").round(4).to_string(index=False));print(pd.DataFrame(bootstrap).query("currency=='USD' and strategy=='DualVol_C30'").round(4).to_string(index=False))
