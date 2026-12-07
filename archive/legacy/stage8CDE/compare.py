"""Cross-market replay with explicit source signal date and next local close. Adjusted ETF prices are return proxies, not executable quotes."""
from pathlib import Path
import argparse, numpy as np, pandas as pd
from engine import simulate, metrics

def load(path, date, close):
    x=pd.read_csv(path); d=pd.to_datetime(x[date],errors='raise');
    if d.dt.tz is not None: d=d.dt.tz_convert('UTC').dt.tz_localize(None)
    s=pd.Series(pd.to_numeric(x[close],errors='coerce').values,index=pd.DatetimeIndex(d.dt.normalize()),name='price').dropna().sort_index()
    if not s.index.is_unique or (s<=0).any() or not np.isfinite(s).all(): raise ValueError(f'invalid data {path}')
    return s

def raw_signals(price, trend_price, cb):
    r=price.pct_change(fill_method=None);vol=pd.concat([r.rolling(k).std()*np.sqrt(252) for k in (20,60)],axis=1).max(axis=1,skipna=False)
    v=(.15/vol).clip(upper=1);ma=trend_price.rolling(200).mean();old=ma.shift(20)
    t=pd.Series(np.select([(trend_price>ma)&(ma>old),(trend_price<ma)&(ma<old)],[1.,.25],default=.5),index=price.index).where(ma.notna()&old.notna())
    q=cb.dropna(subset=['cb_supply_ratio']).sort_values('period').copy();med=q.cb_supply_ratio.shift().rolling(12,min_periods=8).median();q['gate']=np.where(q.cb_supply_ratio>=med,1.,.75);q.loc[med.isna(),'gate']=np.nan;q['available']=q.period+pd.Timedelta(days=60)
    gate=pd.merge_asof(pd.DataFrame({'date':price.index}),q[['available','gate']],left_on='date',right_on='available',tolerance=pd.Timedelta(days=150)).set_index('date').gate
    return pd.DataFrame({'A':v,'B':t*v,'C':t*v*gate.fillna(1),'gate':gate},index=price.index)

def schedule(raw, dates, cutoff):
    # Only completed calendar weeks. All cross-market orders strictly after signal date.
    s=raw.loc[:cutoff];weeks=s.groupby(s.index.to_period('W-FRI')).tail(1);weeks=weeks[weeks.index.to_period('W-FRI').end_time.normalize()<=cutoff]
    out=pd.Series(np.nan,index=dates);out.iloc[0]=.3;u=0.;prev=None; records=[]
    for d,z in weeks.items():
        if d<dates[0]:continue
        i=dates.searchsorted(d.to_period('W-FRI').end_time.normalize(),side='right')
        if i>=len(dates):break
        if not np.isfinite(z):prev=None;continue
        # Several weekly signals during long closure: retain latest order, but do not count unfilled orders as executed.
        if records and records[-1][1]==dates[i]:
            _,_,_,before,prev_before=records.pop();u=before;prev=prev_before
        before=u;prev_before=prev
        if prev is not None and (z-u)*(prev-u)>0:u+=float(np.clip(z-u,-.25,.25))
        prev=z;out.iloc[i]=.3+.7*u;records.append((d,dates[i],out.iloc[i],before,prev_before))
    return out,pd.DataFrame(records,columns=['signal_date','fill_date','target','prior_tactical','prior_raw'])

def main():
    p=argparse.ArgumentParser();p.add_argument('--input',default='normalized');p.add_argument('--output',default='results');p.add_argument('--cutoff',required=True);a=p.parse_args();root=Path(a.input);o=Path(a.output);o.mkdir(exist_ok=True);cut=pd.Timestamp(a.cutoff)
    gold=load(root/'XAUUSD.csv','Date','Close').loc[:cut];fx=load(root/'USDCNY.csv','Date','Close').loc[:cut];sge=load(root/'Au9999.csv','Date','Close').loc[:cut];etf=load(root/'518880_qfq.csv','Date','Close').loc[:cut]
    # Same 7-calendar-day FX publication lag as original research, 14 trading-row fill limit.
    fxlag=fx.copy();fxlag.index+=pd.Timedelta(days=7);lag=fxlag.reindex(gold.index,method='ffill',tolerance=pd.Timedelta(days=14));mark=fx.reindex(gold.index,method='ffill',tolerance=pd.Timedelta(days=14));syn=(gold*mark/31.1034768).dropna();signalp=(gold*lag/31.1034768).dropna();cb=pd.read_csv(Path(__file__).with_name('central_bank.csv'),parse_dates=['period'])
    frozen=raw_signals(signalp,gold.reindex(signalp.index),cb);local=raw_signals(sge,sge,cb)
    start=max(syn.index[0],sge.index[0],etf.index[0],frozen.B.first_valid_index(),local.B.first_valid_index());end=min(syn.index[-1],sge.index[-1],etf.index[-1],cut);assert (end-start).days>365
    rows=[]
    for label,price,signals in [('synthetic_frozen',syn,frozen),('sge_frozen',sge,frozen),('etf_frozen',etf,frozen),('sge_local',sge,local),('etf_local',etf,local)]:
        price=price.loc[start:end];dates=price.index
        for m in ['A','B','C','fixed70','hold']:
            if m in 'ABC':target,rec=schedule(signals[m],dates,end)
            else:
                target=pd.Series(np.nan,index=dates);target.iloc[0]=1 if m=='hold' else .7
                if m=='fixed70':
                    for i in range(1,len(dates)):
                        if dates[i].to_period('W-FRI')!=dates[i-1].to_period('W-FRI'):target.iloc[i]=.7
                rec=pd.DataFrame()
            for cost in [.001,.002,.005]:
                l=simulate(price,target,cost=cost,exact=True);rows.append(dict(asset=label,model=m,cost=cost,start=str(dates[0].date()),end=str(dates[-1].date()),n=len(dates),**metrics(l,start=str(dates[0].date()))))
                if cost==.001:l.assign(target=target).to_csv(o/f'{label}_{m}_ledger.csv');rec.to_csv(o/f'{label}_{m}_orders.csv',index=False)
    pd.DataFrame(rows).to_csv(o/'metrics.csv',index=False)
if __name__=='__main__':main()
