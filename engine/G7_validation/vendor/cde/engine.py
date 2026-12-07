"""Independent scalar reference engine; legacy and exact self-financing modes."""
import numpy as np
import pandas as pd

def signals(x, cb, currency, strict=False):
    p=x.Close if currency=='USD' else x.Close*x.DEXCHUS/31.1034768
    r=p.pct_change(fill_method=None)
    vols=pd.concat([r.rolling(k).std()*np.sqrt(252) for k in (20,60)],axis=1)
    vol=vols.max(axis=1,skipna=not strict)
    if not strict:
        old=x[['vol20','vol60']].max(axis=1)
        vol=old if currency=='USD' else vol.fillna(old)
    v=(.15/vol).clip(upper=1)
    ma=x.Close.rolling(200).mean() if strict else x.ma200
    slope=ma.shift(20)
    t=pd.Series(np.select([(x.Close>ma)&(ma>slope),(x.Close<ma)&(ma<slope)],[1.,.25],default=.5),index=x.index)
    if strict: t=t.where(ma.notna()&slope.notna())
    else: t=x.trend.map({1:1.,0:.5,-1:.25})
    q=cb.dropna(subset=['cb_supply_ratio']).sort_values('period').copy()
    med=q.cb_supply_ratio.shift(1).rolling(12,min_periods=8).median()
    q['gate']=pd.Series(np.where(q.cb_supply_ratio>=med,1.,.75),index=q.index).where(med.notna())
    q['available']=q.period+pd.Timedelta(days=60)
    g=pd.merge_asof(pd.DataFrame({'date':x.index}),q[['available','gate']],left_on='date',right_on='available',tolerance=pd.Timedelta(days=150)).set_index('date').gate
    return pd.DataFrame({'A':v,'B':v*t,'C':v*t*g.fillna(1),'gate':g,'vol':vol,'trend':t})

def orders(raw, core=.3):
    """Historical replay: first close initializes core; completed week signals execute next close."""
    out=pd.Series(np.nan,index=raw.index);out.iloc[0]=core
    u=0.;previous=None
    for i in range(1,len(raw)):
        if raw.index[i].to_period('W-FRI')==raw.index[i-1].to_period('W-FRI'): continue
        z=raw.iloc[i-1]
        if not np.isfinite(z): previous=None;continue
        if previous is not None and (z-u)*(previous-u)>0: u+=float(np.clip(z-u,-.25,.25))
        previous=z;out.iloc[i]=core+(1-core)*u
    return out

def simulate(price, target, cost=.001, exact=True, cash_rate=0.):
    if not price.index.equals(target.index) or not price.index.is_monotonic_increasing or not price.index.is_unique or not np.isfinite(price).all() or (price<=0).any(): raise ValueError('invalid prices/index')
    units=0.; cash=1.; rows=[]; prev=1.
    for date,p in price.items():
        cash*=1+cash_rate; h=units*p; wealth=h+cash; w=target.loc[date];fee=trade=0.
        if pd.notna(w):
            if not 0<=w<=1: raise ValueError('target outside [0,1]')
            if exact:
                # H' = w*(wealth - cost*abs(H'-H)); solve each side analytically.
                desired=(w*(wealth+cost*h)/(1+w*cost) if w*wealth>=h else w*(wealth-cost*h)/(1-w*cost))
                trade=desired-h;fee=cost*abs(trade);cash-=trade+fee;units=desired/p
            else:
                fee=wealth*cost*abs(w-h/wealth);wealth-=fee;desired=w*wealth;trade=desired-h;units=desired/p;cash=wealth-desired
        nav=units*p+cash
        assert cash>=-1e-12 and units>=-1e-12
        rows.append((nav,units*p/nav,cash,units,fee,trade,nav/prev-1));prev=nav
    return pd.DataFrame(rows,index=price.index,columns=['nav','weight','cash','units','fee','trade','return'])

def metrics(ledger,start='2013-03-05'):
    z=ledger.loc[start:];r=z['return'];eq=np.r_[1.,np.cumprod(1+r)];years=(z.index[-1]-z.index[0]).days/365.25
    return dict(cagr=eq[-1]**(1/years)-1,mdd=(eq/np.maximum.accumulate(eq)-1).min(),vol=r.std()*np.sqrt(252),sharpe=r.mean()/r.std()*np.sqrt(252))
