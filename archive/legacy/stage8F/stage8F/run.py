import numpy as np,pandas as pd,itertools,zipfile, pathlib
from numba import njit
P=pathlib.Path(__file__).resolve().parent
@njit
def sim(price,days,target,amount,rate,minimum,slip,buffer,yieldrate,lot=100):
    cash=amount; units=0.; peak=amount; dd=0.; prev=amount; s=0.; s2=0.; fees=0.; slips=0.; turnover=0.; trades=0; interest=0.; weights=0.; gaps=0.; skips=0
    out=np.empty((len(price),7))
    for i in range(len(price)):
        p=price[i]; inc=cash*((1+yieldrate)**(days[i]/365.25)-1); cash+=inc; interest+=inc
        pre=cash+units*p; w=units*p/pre; t=target[i]; fee=0.; q=0.; sc=0.
        if not np.isnan(t):
            if abs(t-w)>=buffer:
                # closest lot below desired value, with buy affordability and exact fees
                desired=np.floor(t*pre/p/lot)*lot
                q=desired-units
                if q>0:
                    fill=p*(1+slip)
                    cap=min(cash/(fill*(1+rate)),max(0.,cash-minimum)/fill)
                    q=min(q,np.floor(cap/lot)*lot)
                if q!=0:
                    fill=p*(1+slip if q>0 else 1-slip)
                    fee=max(minimum,abs(q)*fill*rate); sc=abs(q)*p*slip
                    # do not sell if proceeds plus cash cannot cover fee
                    if cash-q*fill-fee>=-1e-8:
                        cash-=q*fill+fee; units+=q; fees+=fee; slips+=sc; turnover+=abs(q)*p/pre; trades+=1
                    else: q=0.; fee=0.; sc=0.
            if q==0: skips+=1
        nav=cash+units*p; w=units*p/nav; weights+=w
        if not np.isnan(t): gaps+=abs(t-w)
        peak=max(peak,nav); dd=min(dd,nav/peak-1); r=nav/prev-1; prev=nav; s+=r; s2+=r*r
        out[i]=np.array([nav,cash,units,fee,q,sc,w])
    n=len(price); vol=np.sqrt(max(0.,(s2-s*s/n)/(n-1))*252); years=days.sum()/365.25
    return np.array([(prev/amount)**(1/years)-1,dd,vol,s/n*252/vol if vol>0 else 0,prev,fees,slips,turnover/years,trades,interest,weights/n,gaps/max(1,np.sum(~np.isnan(target))),skips]),out

def main():
    src=P/'inputs'; raw=pd.read_csv(src/'price.csv',parse_dates=['Date']).set_index('Date').Close
    dates=raw.index; price=raw.to_numpy(float); days=np.r_[0,np.diff(dates.values).astype('timedelta64[D]').astype(int)].astype(float)
    targets={}
    for m in ['A','B','C','fixed70','hold']:
        t=pd.read_csv(src/f'{m}.csv',parse_dates=['Date']).set_index('Date').target.reindex(dates)
        for freq in ['weekly','monthly']:
            u=t.copy()
            if freq=='monthly':
                v=t.iloc[1:].dropna(); keep=v.groupby(v.index.to_period('M')).head(1).index; u.iloc[1:]=np.nan; u.loc[keep]=t.loc[keep]
            targets[m,freq]=u.to_numpy(float)
    cols=['capital','commission','minimum','slippage','buffer','frequency','cash_yield','model']; met=['cagr','mdd','vol','sharpe_zero_rf','final_value','fees','slippage_cost','annual_turnover','trades','cash_interest','mean_weight','mean_order_gap','skipped_orders']
    rows=[]
    for a,r,f,s,b,fr,y,m in itertools.product([10000,30000,50000,100000,300000,1000000],[.0001,.00025,.0003,.0005],[0,5],[0,.0002,.0005,.001],[0,.01,.03,.05,.10],['weekly','monthly'],[0,.01,.02,.03],['A','B','C','fixed70','hold']):
        stats,_=sim(price,days,targets[m,fr],a,r,f,s,b,y); rows.append([a,r,f,s,b,fr,y,m,*stats])
    df=pd.DataFrame(rows,columns=cols+met); df.to_csv(P/'metrics.csv',index=False)
    base=df[(df.commission==.00025)&(df.minimum==5)&(df.slippage==.0005)&(df.buffer==.03)&(df.frequency=='weekly')&(df.cash_yield==.02)]; base.to_csv(P/'base.csv',index=False)
    for m in ['A','B','C','fixed70','hold']:
        st,o=sim(price,days,targets[m,'weekly'],100000,.00025,5,.0005,.03,.02); pd.DataFrame(o,index=dates,columns=['nav','cash','units','fee','trade_units','slippage_cost','weight']).to_csv(P/f'ledger_{m}.csv')
        assert np.min(o[:,1])>=-1e-8 and np.min(o[:,2])>=0 and np.all(o[:,2]%100==0)
        assert np.max(np.abs(o[:,0]-o[:,1]-o[:,2]*price))<1e-7
    st,o=sim(np.array([2.,2.]),np.array([0.,1.]),np.array([1.,np.nan]),1000.,.00025,5.,0.,0.,0.); assert o[0,2]==400 and o[0,1]==195 and o[0,0]==995
    print('runs',len(df),'dates',dates[0],dates[-1],len(dates)); print(base[['capital','model','cagr','mdd','fees','trades','mean_order_gap']].to_string(index=False))
    q=df[(df.capital==100000)&(df.commission==.00025)&(df.minimum==5)&(df.slippage==.0005)&(df.cash_yield==.02)&df.model.isin(['A','B','C'])]; print(q[['model','frequency','buffer','cagr','mdd','trades']].to_string(index=False))
if __name__=='__main__': main()
