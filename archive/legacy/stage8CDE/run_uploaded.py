from pathlib import Path
import zipfile, pandas as pd, numpy as np
from compare import raw_signals,schedule
from engine import simulate,metrics
import argparse
p=argparse.ArgumentParser();p.add_argument('--zip',default='/mnt/data/downloads_round8.zip');p.add_argument('--old',default='/mnt/data/gold-backtest-stage5/clean_factors_extended.csv');a=p.parse_args();z=zipfile.ZipFile(a.zip);out=Path('normalized');out.mkdir(exist_ok=True)
def load(n,d,c,ms=False):
 x=pd.read_csv(z.open(n));date=pd.to_datetime(x[d],unit='ms') if ms else pd.to_datetime(x[d]);s=pd.Series(pd.to_numeric(x[c],errors='coerce').values,index=pd.DatetimeIndex(date,name='Date'),name='Close').dropna().sort_index();assert s.index.is_unique and (s>0).all() and np.isfinite(s).all();return s
ng=[n for n in z.namelist() if 'xauusd' in n][0];gold=load(ng,'timestamp','close',True);gold=gold[gold.index.dayofweek<5];fx=load('USDCNY.csv','observation_date','DEXCHUS');sge=load('Au9999.csv','date','close');etf=load('518880_qfq.csv','日期','收盘');raw=load('518880_raw.csv','日期','收盘');nav=load('518880_nav.csv','净值日期','单位净值');assert raw.equals(etf)
for name,s in [('XAUUSD',gold),('USDCNY',fx),('Au9999',sge),('518880_qfq',etf),('518880_raw',raw),('518880_nav',nav)]:s.to_csv(out/(name+'.csv'))
old=pd.read_csv(a.old,parse_dates=['Date']).set_index('Date').Close;j=pd.concat([gold.rename('new'),old.rename('old')],axis=1).dropna();j['relative_difference']=j.new/j.old-1;j.to_csv('overlap.csv')
# No stale FX extrapolation beyond latest observation for common-sample analysis.
cut=min(gold.index[-1],fx.index[-1],sge.index[-1],etf.index[-1]);lag=fx.copy();lag.index+=pd.Timedelta(days=7);mark=fx.reindex(gold.index,method='ffill',tolerance=pd.Timedelta(days=14));lfx=lag.reindex(gold.index,method='ffill',tolerance=pd.Timedelta(days=14));syn=(gold*mark/31.1034768).dropna().loc[:cut];sp=(gold*lfx/31.1034768).dropna();cb=pd.read_csv('central_bank.csv',parse_dates=['period']);frozen=raw_signals(sp,gold.reindex(sp.index),cb);local=raw_signals(sge,sge,cb)
start=max(syn.index[0],sge.index[0],etf.index[0],frozen.B.first_valid_index(),local.B.first_valid_index());end=cut
rows=[];ledgers={}; matches=[]; periods=[];rng=np.random.default_rng(42)
# scalar engine reference, matched risk via bisection of tactical target scaling (ex post diagnostic).
for label,price,signals in [('E1_synthetic',syn,frozen),('E2_sge_global',sge,frozen),('E3_etf_global',etf,frozen),('E4_sge_local',sge,local),('E5_etf_local',etf,local)]:
 price=price.loc[start:end];dates=price.index;targets={}
 for m in ['A','B','C','fixed70','hold']:
  if m in 'ABC':target,rec=schedule(signals[m],dates,end);rec.to_csv(f'{label}_{m}_orders.csv',index=False)
  else:
   target=pd.Series(np.nan,index=dates);target.iloc[0]=1 if m=='hold' else .7
   if m=='fixed70':target.loc[dates[1:][dates[1:].to_period('W-FRI')!=dates[:-1].to_period('W-FRI')]]=.7
  targets[m]=target
  for cost in [.001,.002,.005]:
   l=simulate(price,target,cost=cost,exact=True);mm=metrics(l,start=str(dates[0].date()));rows.append(dict(asset=label,model=m,cost=cost,start=str(dates[0].date()),end=str(dates[-1].date()),n=len(dates),**mm,avg_weight=l.weight.mean(),turnover=(l.trade.abs()/l.nav).sum()/((dates[-1]-dates[0]).days/365.25)))
   if cost==.001:
    ledgers[label,m]=l;l.assign(target=target).to_csv(f'{label}_{m}_ledger.csv')
    for name,s,e in [('pre_extension',str(dates[0].date()),'2025-06-05'),('extension','2025-06-06',str(dates[-1].date()))]:
     sub=l.loc[s:e];periods.append(dict(asset=label,model=m,period=name,n=len(sub),**metrics(sub,start=s)))
 c=ledgers[label,'C'];cm=metrics(c,start=str(dates[0].date()));lo,hi=0.,1.
 for i in range(14):
  k=(lo+hi)/2;b=simulate(price,.3+(targets['B']-.3)*k,cost=.001,exact=True);bm=metrics(b,start=str(dates[0].date()));
  if bm['vol']>cm['vol']:hi=k
  else:lo=k
 diff=np.log1p(c['return'].values)-np.log1p(b['return'].values);n=len(diff);idx=(rng.integers(0,n,size=(2000,int(np.ceil(n/60)),1))+np.arange(60))%n;boot=diff[idx.reshape(2000,-1)[:,:n]].mean(axis=1)*252
 matches.append(dict(asset=label,scale=k,c_cagr=cm['cagr'],b_cagr=bm['cagr'],c_vol=cm['vol'],b_vol=bm['vol'],c_mdd=cm['mdd'],b_mdd=bm['mdd'],excess=cm['cagr']-bm['cagr'],log_excess=diff.mean()*252,ci_low=np.quantile(boot,.025),ci_high=np.quantile(boot,.975)))
pd.DataFrame(rows).to_csv('metrics.csv',index=False);pd.DataFrame(matches).to_csv('matched.csv',index=False);pd.DataFrame(periods).to_csv('periods.csv',index=False)
# ETF premium and daily tracking: shared dates, returns between shared observations.
q=pd.concat([raw.rename('price'),nav.rename('nav'),sge.rename('sge')],axis=1).dropna().loc[start:end];q['premium']=q.price/q.nav-1;rr=q[['price','nav','sge']].pct_change().dropna();q.to_csv('etf_diagnostics.csv');print('ETF diagnostics',len(q),q.premium.describe(), 'TE ETF vs SGE', (rr.price-rr.sge).std()*np.sqrt(252),'NAV vs SGE',(rr.nav-rr.sge).std()*np.sqrt(252),'ETF vs NAV',(rr.price-rr.nav).std()*np.sqrt(252));print('start,end',start,end);print(pd.DataFrame(rows).query('cost==0.001').to_string(index=False));print(pd.DataFrame(matches).to_string(index=False));print(pd.DataFrame(periods).query("period=='extension' and model in ['A','B','C','hold']").to_string(index=False))
