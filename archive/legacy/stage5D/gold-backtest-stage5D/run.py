import numpy as np,pandas as pd,pathlib,argparse
p=argparse.ArgumentParser();p.add_argument('--root',default='/mnt/data');a=p.parse_args();root=pathlib.Path(a.root);o=pathlib.Path(__file__).parent
# Reuse exact frozen execution engine definitions, not its experiment loop.
source=(root/'gold-backtest-stage4A/stage4a.py').read_text();x=pd.read_csv(root/'gold-backtest-stage5/clean_factors_extended.csv',index_col=0,parse_dates=True);idx=x.index;n=len(x)
exec(source[source.index('def schedule'):source.index('def stats')])
tim=np.where(x.trend==1,1,np.where(x.trend==-1,.25,.5));rng=np.random.default_rng(5026)
# Predefined candidate gates: CB above trailing 12 published quarters median (min 8, excluding current); MPT +/-25bp; uncertainty above past 126 daily observations median (min 63, excluding current).
cb=x.dropna(subset=['cb_supply_ratio']).drop_duplicates('cb_period').set_index('cb_period').cb_supply_ratio;cbmed=cb.shift().rolling(12,min_periods=8).median();cs=x.cb_period.map(cbmed);cg=pd.Series(np.where(x.cb_supply_ratio>=cs,1,.75),idx).where(cs.notna()&x.cb_supply_ratio.notna())
m=x.dropna(subset=['uncertainty_bp']).drop_duplicates('mpt_period').set_index('mpt_period').uncertainty_bp;um=m.shift().rolling(126,min_periods=63).median();us=x.mpt_period.map(um);ug=pd.Series(np.where(x.uncertainty_bp>us,.75,1),idx).where(us.notna()&x.uncertainty_bp.notna())
pg=pd.Series(np.where(x.policy_easing_change_bp>=25,1,np.where(x.policy_easing_change_bp<=-25,.75,.875)),idx).where(x.policy_easing_change_bp.notna())
gates={'D1_CB':cg,'D2_MPT':pg,'D3_Uncertainty':ug,'D4_Combined':(cg+pg+ug)/3};metrics=[];matches=[];boots=[];walk=[];navs=[];sens=[];repro=[]
def stat(r,w,t,ids):
 rr=r[ids];years=(idx[ids[-1]]-idx[ids[0]]).days/365.25;eq=np.r_[1,np.cumprod(1+rr)];return dict(CAGR=eq[-1]**(1/years)-1,vol=rr.std(ddof=1)*np.sqrt(252),MDD=(eq/np.maximum.accumulate(eq)-1).min(),Sharpe=rr.mean()/rr.std(ddof=1)*np.sqrt(252),weight=w[ids].mean(),turnover=t[ids].sum()/years)
def boot(d,block=60):
 N=len(d);starts=rng.integers(0,N,(2000,int(np.ceil(N/block))));z=d[((starts[:,:,None]+np.arange(block))%N).reshape(2000,-1)[:,:N]].mean(1)*252;return np.quantile(z,[.025,.975]),min(1,2*min((z<=0).mean(),(z>=0).mean()))
for curr,price in [('USD',x.Close),('CNY',x.CNY)]:
 signal=x.Close if curr=='USD' else x.Close*x.DEXCHUS/31.1034768;r=signal.pct_change();vols=pd.concat([r.rolling(20).std()*np.sqrt(252),r.rolling(60).std()*np.sqrt(252)],axis=1).max(axis=1).fillna(x[['vol20','vol60']].max(axis=1)).values if curr=='CNY' else x[['vol20','vol60']].max(axis=1).values
 base=tim*np.minimum(1,.15/vols);grid=np.linspace(0,1,101);T=targets(base[:,None]*grid,.3);bn,bw,bt=sim(T,price);br=bn/np.vstack([np.ones(bn.shape[1]),bn[:-1]])-1
 old=pd.read_csv(root/f'gold-backtest-stage4A/nav_{curr}.csv',index_col=0)['B_C30'].values;repro.append((curr,np.max(abs(old-bn[:,-1]))))
 for name,g in gates.items():
  # Missing means no overlay, never backfill; evaluation starts only after first available signal and execution opportunity.
  start=np.flatnonzero(g.notna())[0];first=next(j for j in schedule('weekly') if j>start);ids0=np.arange(first+1,n)
  for strength in [.5,1,2]:
   gate=(1-strength*(1-g)).clip(0,1).fillna(1).values;tt=targets(base*gate,.3);nn,ww,tr=sim(tt,price);rr=(nn/np.vstack([np.ones(1),nn[:-1]])-1)[:,0]
   periods={'full':ids0,'pre2020':ids0[idx[ids0].year<2020],'2020plus':ids0[idx[ids0].year>=2020]}
   for period,ids in periods.items():
    if len(ids)<63:continue
    s=stat(rr,ww[:,0],tr[:,0],ids);j=int(np.argmin(abs(br[ids].std(axis=0,ddof=1)*np.sqrt(252)-s['vol'])));b=stat(br[:,j],bw[:,j],bt[:,j],ids);u=stat(br[:,-1],bw[:,-1],bt[:,-1],ids)
    sens.append(dict(currency=curr,model=name,strength=strength,period=period,excess=s['CAGR']-b['CAGR'],**s))
    if strength!=1:continue
    for label,z in [('overlay',s),('B_unscaled',u),('B_matched',b)]:metrics.append(dict(currency=curr,model=name,period=period,variant=label,start=idx[ids[0]],end=idx[ids[-1]],days=len(ids),**z))
    matches.append(dict(currency=curr,model=name,period=period,k=grid[j],excess=s['CAGR']-b['CAGR'],vol_gap=s['vol']-b['vol'],mdd_diff=s['MDD']-b['MDD']))
    if period=='full':
     d=np.log1p(rr[ids])-np.log1p(br[ids,j]);
     for block in [20,60,120]:
      ci,pv=boot(d,block);boots.append(dict(currency=curr,model=name,block=block,annual_log_diff=d.mean()*252,lower=ci[0],upper=ci[1],p=pv))
     navs.append(pd.DataFrame(dict(currency=curr,model=name,date=idx[ids],overlay=np.cumprod(1+rr[ids]),matched=np.cumprod(1+br[ids,j]),unscaled=np.cumprod(1+br[ids,-1]))))
   if strength!=1:continue
   # prior 3 years overlay-specific observations, require 504 days. Continuous benchmark execution including changes.
   tb=T[:,-1:].copy();sels=[]
   for year in range(idx[first].year+1,2026):
    train=np.flatnonzero((idx.year>=year-3)&(idx.year<year)&(np.arange(n)>first));test=np.flatnonzero(idx.year==year)
    if len(train)<504 or not len(test):continue
    j=int(np.argmin(abs(br[train].std(axis=0)-rr[train].std())));tb[test,0]=T[test,j];sels.append((year,j,test))
   if sels:
    wn,_,_=sim(tb,price);wr=(wn/np.vstack([np.ones(1),wn[:-1]])-1)[:,0]
    for year,j,ids in sels:walk.append(dict(currency=curr,model=name,year=year,k=grid[j],days=len(ids),log_diff=np.log1p(rr[ids]).sum()-np.log1p(wr[ids]).sum(),strategy_vol=rr[ids].std()*np.sqrt(252),benchmark_vol=wr[ids].std()*np.sqrt(252)))
for nm,data in [('metrics',metrics),('matched',matches),('sensitivity',sens),('walk',walk)]:pd.DataFrame(data).to_csv(o/f'{nm}.csv',index=False)
b=pd.DataFrame(boots);b['holm_p']=np.nan;ii=b.loc[b.block==60,'p'].sort_values().index;b.loc[ii,'holm_p']=np.minimum(1,np.maximum.accumulate(b.loc[ii,'p'].values*np.arange(len(ii),0,-1)));b.to_csv(o/'bootstrap.csv',index=False);pd.concat(navs).to_csv(o/'nav.csv',index=False);pd.DataFrame(repro,columns=['currency','max_abs_error']).to_csv(o/'reproduction.csv',index=False)
