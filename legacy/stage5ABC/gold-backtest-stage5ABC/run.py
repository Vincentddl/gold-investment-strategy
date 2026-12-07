from pathlib import Path
import numpy as np,pandas as pd,statsmodels.api as sm
from statsmodels.stats.multitest import multipletests
import sys
P=Path(sys.argv[1]) if len(sys.argv)>1 else Path('/mnt/data/gold-backtest-stage5'); O=Path(__file__).parent
D=pd.read_csv(P/'clean_factors_extended.csv',parse_dates=['Date']).set_index('Date').sort_index(); dates=D.index
# Native publication observations, conservative next close after availability. FOMC already next business day: use same or later close.
specs=[('FOMC','fomc_events.csv','Date','dovish_surprise_bp',0,0,0,'direction'),('ETF','etf.csv','period','etf_flow_ratio_3m',0,0,0,'direction'),('CB_change','central_bank.csv','period','cb_change_yoy',0,0,0,'direction'),('CB_ratio','central_bank.csv','period','cb_supply_ratio',None,None,0,'continuous'),('COT','cot.csv','period','cot_percentile',.9,.1,0,'crowding'),('MPT','mpt_daily.csv','date','policy_easing_change_bp',25,-25,0,'direction'),('MPT_level','mpt_daily.csv','date','easing_bp',0,0,0,'direction'),('MPT_uncertainty','mpt_daily.csv','date','uncertainty_bp',None,None,0,'continuous')]
# MPT daily observations are serially correlated, HAC horizons account for overlap. Compare proxy on identical dates.
rows=[]; obs=[]; comparisons=[]
for name,file,period,col,hi,lo,_,kind in specs:
 s=pd.read_csv(P/file,parse_dates=['available',period]).dropna(subset=[col]).sort_values('available')
 for lag in [0,5,15]:
  # additional business days beyond prior engineering's proxy; skip extra lag for FOMC? still sensitivity.
  av=s.available+pd.offsets.BDay(lag)
  ix=dates.searchsorted(av,side='left' if name=='FOMC' else 'right')
  valid=(av>=dates[0])&(ix<len(dates)); a=s.loc[valid].copy(); ix=ix[valid]; a['entry']=dates[ix]; a['i']=ix
  # if multiple observations map to a single trading day use latest; FOMC retain event records (normally unique)
  a=a.drop_duplicates('entry',keep='last'); ix=a.i.to_numpy(); a['x']=a[col]; a['proxy']=D.policy_change.iloc[ix].to_numpy(); a['mom']=D.Close.pct_change(60).iloc[ix].to_numpy(); a['real']=D.real_change.iloc[ix].to_numpy(); a['group']=np.where(a.x>=hi,'high',np.where(a.x<=lo,'low','mid')) if hi is not None else 'continuous'
  for h in ([1,5,20,60] if name=='FOMC' else [5,20,60,120]):
   b=a.loc[a.i+h<len(D)].copy(); j=b.i.to_numpy(); price=D.Close.to_numpy(); b['y']=100*(price[j+h]/price[j]-1); b['dd']= [100*(np.min(price[k+1:k+h+1])/price[k]-1) for k in j]; b['rv']= [100*np.std(np.diff(np.log(price[k:k+h+1])),ddof=0)*np.sqrt(252) for k in j]; b['name']=name;b['h']=h;b['lag']=lag
   if lag==0:obs.append(b[['name','entry','h','x','group','y','dd','rv','proxy','mom','real']])
   for part,start,end in [('all','1900','2100'),('early','1900','2015'),('middle','2015','2020'),('late','2020','2100')]:
    q=b[(b.entry>=start)&(b.entry<end)].copy(); n=len(q)
    if n<12:continue
    # HAC in observation units, conservative at least one lag, cover return overlap + serial dependence
    spacing=max(1,np.median(np.diff(q.i))) if n>1 else 1; lags=min(n//4,max(1,int(np.ceil(h/spacing)),int(np.ceil(20/spacing))))
    # Group difference exclude mid; continuous slope per sample SD; winsorization not used
    z=q[q.group.isin(['high','low'])].copy() if hi is not None else q.copy(); z['signal']=(z.group=='high').astype(float) if hi is not None else (z.x-z.x.mean())/z.x.std()
    if len(z)<12 or z.signal.nunique()<2 or (hi is not None and min(z.group.value_counts())<5):continue
    for outcome in ['y','dd','rv'] if name in ['COT','MPT_uncertainty'] else ['y']:
     fit=sm.OLS(z[outcome],sm.add_constant(z.signal)).fit(cov_type='HAC',cov_kwds={'maxlags':min(lags,len(z)//4)})
     ci=fit.conf_int().loc['signal']; gr=z.groupby('group')[outcome].agg(['mean','size']); nonoverlap=0; last=-1
     for k in z.i:
      if k>=last:nonoverlap+=1;last=k+h
     rows.append(dict(factor=name,h=h,lag=lag,part=part,outcome=outcome,n=len(z),nonoverlap=nonoverlap,high_n=gr.loc['high','size'] if 'high' in gr.index else np.nan,low_n=gr.loc['low','size'] if 'low' in gr.index else np.nan,high_mean=gr.loc['high','mean'] if 'high' in gr.index else np.nan,low_mean=gr.loc['low','mean'] if 'low' in gr.index else np.nan,unconditional=q[outcome].mean(),effect=fit.params['signal'],ci_low=ci.iloc[0],ci_high=ci.iloc[1],p=fit.pvalues['signal'],hac_lags=lags))
    # Incremental conditional slope, all continuous observations, control lagged momentum and real yield change. MPT also proxy comparison.
    q=q.dropna(subset=['x','mom','real','proxy']); cols=['x','mom','real']+(['proxy'] if name=='MPT' else [])
    if len(q)>=25 and all(q[c].std()>0 for c in cols):
     X=(q[cols]-q[cols].mean())/q[cols].std(); f=sm.OLS(q.y,sm.add_constant(X)).fit(cov_type='HAC',cov_kwds={'maxlags':min(lags,len(q)//4)})
     for c in ['x']+(['proxy'] if name=='MPT' else []):
      ci=f.conf_int().loc[c]; comparisons.append(dict(factor=name,h=h,lag=lag,part=part,term=c,n=len(q),beta=f.params[c],ci_low=ci.iloc[0],ci_high=ci.iloc[1],p=f.pvalues[c],r2=f.rsquared))
r=pd.DataFrame(rows); r['holm']=np.nan; m=(r.lag==0)&(r.part=='all');r.loc[m,'holm']=multipletests(r.loc[m,'p'],method='holm')[1];r.to_csv(O/'results.csv',index=False);pd.concat(obs).to_csv(O/'observations.csv',index=False); pd.DataFrame(comparisons).to_csv(O/'conditional.csv',index=False)
# Interaction at quarterly publication, future 60 and 120 days vs known real yield trend, interaction with CB ratio.
s=pd.read_csv(P/'central_bank.csv',parse_dates=['available']).dropna(subset=['cb_supply_ratio']);ix=dates.searchsorted(s.available,side='right');s=s[(ix<len(D))&(s.available>=dates[0])].copy();ix=dates.searchsorted(s.available,side='right');s['i']=ix;s['real']=D.real_change.iloc[ix].values;s['cb']=s.cb_supply_ratio;s['mom']=D.Close.pct_change(60).iloc[ix].values; out=[]
for h in [60,120]:
 q=s[s.i+h<len(D)].dropna().copy();j=q.i.values; y=100*(D.Close.values[j+h]/D.Close.values[j]-1); X=(q[['real','cb','mom']]-q[['real','cb','mom']].mean())/q[['real','cb','mom']].std();X['interaction']=X.real*X.cb; f=sm.OLS(y,sm.add_constant(X)).fit(cov_type='HAC',cov_kwds={'maxlags':2});
 for c in X.columns:
  ci=f.conf_int().loc[c];out.append(dict(h=h,n=len(q),term=c,beta=f.params[c],ci_low=ci.iloc[0],ci_high=ci.iloc[1],p=f.pvalues[c]))
pd.DataFrame(out).to_csv(O/'interaction.csv',index=False)
print(r[m][['factor','h','outcome','n','nonoverlap','high_n','low_n','high_mean','low_mean','effect','ci_low','ci_high','p','holm']].round(3).to_string(index=False));print('\nCONDITIONAL\n',pd.DataFrame(comparisons).query("lag==0 and part=='all' and h==60").round(3).to_string(index=False));print('\nINTERACTION\n',pd.DataFrame(out).round(3).to_string(index=False))
