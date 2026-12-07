from pathlib import Path
import argparse, pandas as pd, numpy as np
from engine import signals,orders,simulate,metrics
p=argparse.ArgumentParser();p.add_argument('--root',default='/mnt/data');a=p.parse_args();root=Path(a.root);out=Path(__file__).parent
x=pd.read_csv(root/'gold-backtest-stage5/clean_factors_extended.csv',index_col=0,parse_dates=True);cb=pd.read_csv(root/'gold-backtest-stage5/central_bank.csv',parse_dates=['period']);ref=pd.read_csv(root/'gold-backtest-stage6/metrics.csv'); rows=[];checks=[]
for cur,price in [('USD',x.Close),('CNY',x.CNY)]:
 s=signals(x,cb,cur);strict=signals(x,cb,cur,True)
 for m in 'ABC':
  for mode,raw,exact in [('legacy',s[m],False),('exact',s[m],True),('strict',strict[m],True)]:
   target=orders(raw);l=simulate(price,target,exact=exact);l['target']=target;l.to_csv(out/f'ledger_{cur}_{m}_{mode}.csv');stat=metrics(l);rows.append(dict(currency=cur,model=m,mode=mode,**stat))
   if mode=='legacy':
    old=ref.query('currency==@cur and model==@m and scenario=="weekly_0.001_zero" and period=="full"').iloc[0]
    err=max(abs(stat[k]-old[k]) for k in stat);d=dict(currency=cur,model=m,max_metric_error=err)
    if m in 'AB':
     oldnav=pd.read_csv(root/f'gold-backtest-stage4A/nav_{cur}.csv',index_col=0)[f'{m}_C30'].values;d['max_nav_error']=max(abs(oldnav-l.nav.values))
    checks.append(d)
pd.DataFrame(rows).to_csv(out/'metrics.csv',index=False);pd.DataFrame(checks).to_csv(out/'reproduction.csv',index=False)
print(pd.DataFrame(rows).to_string(index=False));print(pd.DataFrame(checks).to_string(index=False))
