import numpy as np,pandas as pd,pathlib
root=pathlib.Path('/mnt/data');o=pathlib.Path(__file__).parent
x=pd.read_csv(root/'gold-backtest-stage5/clean_factors_extended.csv',index_col=0,parse_dates=True);idx=x.index;n=len(x)
s=(root/'gold-backtest-stage4A/stage4a.py').read_text();exec(s[s.index('def schedule'):s.index('def stats')])
cb=pd.read_csv(root/'gold-backtest-stage5/central_bank.csv',parse_dates=['period']).dropna(subset=['cb_supply_ratio'])
def gate(win=12,lag=60,strength=.25):
 q=cb.copy();med=q.cb_supply_ratio.shift().rolling(win,min_periods=8).median();q['g']=np.where(q.cb_supply_ratio>=med,1,1-strength);q.loc[med.isna(),'g']=np.nan;q['available']=q.period+pd.to_timedelta(lag,unit='D');return pd.merge_asof(pd.DataFrame({'date':idx}),q[['available','g']],left_on='date',right_on='available',tolerance=pd.Timedelta(days=150)).g.fillna(1).values
# Two weekly observations for either execution frequency.
def monthly(raw,c=.3):
 raw=np.asarray(raw);raw=raw[:,None] if raw.ndim==1 else raw;t=np.full_like(raw,np.nan);t[0]=c;prev=np.zeros(raw.shape[1]);w=schedule('weekly')-1
 for j in schedule('monthly'):
  z=w[w<j]
  if len(z)<2:continue
  v,last=raw[z[-1]],raw[z[-2]];d=v-prev;prev+=np.where(d*(last-prev)>0,np.clip(d,-.25,.25),0);t[j]=c+(1-c)*prev
 return t
def simulate(t,price,cost=.001,cash=0):
 r=price.pct_change().fillna(0).values;cash=np.broadcast_to(cash,(n,));w=np.zeros(t.shape[1]);wealth=np.ones_like(w);nav=np.empty_like(t);weights=nav.copy();turn=nav.copy()
 for i in range(n):
  gross=1+w*r[i]+(1-w)*cash[i];wealth*=gross;w=w*(1+r[i])/gross;mask=np.isfinite(t[i]);change=np.where(mask,abs(t[i]-w),0);wealth*=1-cost*change;w=np.where(mask,t[i],w);nav[i]=wealth;weights[i]=w;turn[i]=change
 return nav,weights,turn,nav/np.vstack([np.ones(t.shape[1]),nav[:-1]])-1
periods={'full':('2013-03-05','2025-06-05'),'early':('2013-03-05','2019-12-31'),'later':('2020-01-01','2025-06-05')};ids={k:np.flatnonzero((idx>=a)&(idx<=b)) for k,(a,b) in periods.items()}
def stat(r,w,t,i):
 rr=r[i];yr=(idx[i[-1]]-idx[i[0]]).days/365.25;eq=np.vstack([np.ones(rr.shape[1]),np.cumprod(1+rr,axis=0)]);sd=rr.std(axis=0,ddof=1);return pd.DataFrame(dict(cagr=eq[-1]**(1/yr)-1,vol=sd*np.sqrt(252),mdd=(eq/np.maximum.accumulate(eq,axis=0)-1).min(axis=0),sharpe=rr.mean(axis=0)*np.sqrt(252)/sd,weight=w[i].mean(axis=0),turnover=t[i].sum(axis=0)/yr))
rows=[];matches=[];grid=np.linspace(0,1,101);repro=[];walk=[];boots=[];rng=np.random.default_rng(606)
for curr,price in [('USD',x.Close),('CNY',x.CNY)]:
 signal=x.Close if curr=='USD' else x.Close*x.DEXCHUS/31.1034768;r=signal.pct_change();vol=pd.concat([r.rolling(20).std(),r.rolling(60).std()],axis=1).max(axis=1)*np.sqrt(252);vol=vol.fillna(x[['vol20','vol60']].max(axis=1)).values
 if curr=='USD':vol=x[['vol20','vol60']].max(axis=1).values
 v=np.minimum(1,.15/vol);tr=np.where(x.trend==1,1,np.where(x.trend==-1,.25,.5));b=v*tr;base={'A':v,'B':b,'C':b*gate()}
 for freq,cost,cm in [('weekly',.001,'zero'),('monthly',.001,'zero'),('weekly',.0005,'zero'),('weekly',.002,'zero'),('weekly',.005,'zero'),('weekly',.001,'cash')]:
  fn=targets if freq=='weekly' else monthly;cash=0 if cm=='zero' else (x.DTB3.shift(1).fillna(0).values/100/252 if curr=='USD' else 1.02**(1/252)-1);label=f'{freq}_{cost}_{cm}'
  specs=list(base.items())
  if label=='weekly_0.001_zero':
   specs += [(f'C_window{w}',b*gate(win=w)) for w in [8,16,20]]+[(f'C_lag{l}',b*gate(lag=l)) for l in [45,90,120]]+[(f'C_strength{k}',b*gate(strength=k)) for k in [.125,.5]]
  T=np.column_stack([fn(z,.3) for _,z in specs]);nv,w,tu,rr=simulate(T,price,cost,cash)
  fixed=np.full((n,101),np.nan);fixed[0]=grid;fixed[schedule(freq)]=grid
  G=np.column_stack([fixed,fn(v[:,None]*grid,.3),fn(b[:,None]*grid,.3)]);bn,bw,bt,br=simulate(G,price,cost,cash)
  for k,i in ids.items():
   st=stat(rr,w,tu,i);bs=stat(br,bw,bt,i)
   for j,(m,_) in enumerate(specs):
    a=st.iloc[j];offset={'A':0,'B':101,'C':202}[m[0]];q=offset+int(np.argmin(abs(bs.vol.iloc[offset:offset+101].values-a.vol)));h=bs.iloc[q];rows.append(dict(currency=curr,model=m,scenario=label,period=k,**a));matches.append(dict(currency=curr,model=m,scenario=label,period=k,k=grid[q-offset],excess=a.cagr-h.cagr,vol_gap=a.vol-h.vol,benchmark_cagr=h.cagr,benchmark_mdd=h.mdd,benchmark_vol=h.vol))
    if label=='weekly_0.001_zero' and k=='full' and m in base:
     d=np.log1p(rr[i,j])-np.log1p(br[i,q]);N=len(d);starts=rng.integers(0,N,(2000,int(np.ceil(N/60))));sample=d[((starts[:,:,None]+np.arange(60))%N).reshape(2000,-1)[:,:N]].mean(1)*252;lo,hi=np.quantile(sample,[.025,.975]);boots.append(dict(currency=curr,model=m,annual_log_diff=d.mean()*252,lower=lo,upper=hi,p=min(1,2*min((sample<=0).mean(),(sample>=0).mean()))))
     if m in ['A','B']:
      old=pd.read_csv(root/f'gold-backtest-stage4A/nav_{curr}.csv',index_col=0)[f'{m}_C30'].values;repro.append((curr,m,np.max(abs(old-nv[:,j]))))
     tb=G[:,offset+100:offset+101].copy();sel=[]
     for year in range(2016,2026):
      train=np.flatnonzero((idx.year>=year-3)&(idx.year<year)&(idx>=periods['full'][0]));test=np.flatnonzero(idx.year==year)
      if len(train)<504 or not len(test):continue
      qq=offset+int(np.argmin(abs(br[train,offset:offset+101].std(axis=0)-rr[train,j].std())));tb[test,0]=G[test,qq];sel.append((year,qq,test))
     _,_,_,wr=simulate(tb,price,cost,cash)
     for year,qq,test in sel:walk.append(dict(currency=curr,model=m,year=year,k=grid[qq-offset],days=len(test),log_diff=(np.log1p(rr[test,j])-np.log1p(wr[test,0])).sum(),strategy_vol=rr[test,j].std()*np.sqrt(252),benchmark_vol=wr[test,0].std()*np.sqrt(252)))
for name,data in [('metrics',rows),('matched',matches),('walk',walk),('bootstrap',boots)]:pd.DataFrame(data).to_csv(o/f'{name}.csv',index=False)
pd.DataFrame(repro,columns=['currency','model','max_abs_error']).to_csv(o/'reproduction.csv',index=False)
