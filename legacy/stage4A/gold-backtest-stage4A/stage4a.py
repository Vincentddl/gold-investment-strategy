import numpy as np,pandas as pd,pathlib,argparse
p=argparse.ArgumentParser();p.add_argument('--stage1',default='/mnt/data/gold-backtest');p.add_argument('--output',default='/mnt/data/gold-backtest-stage4A');a=p.parse_args();o=pathlib.Path(a.output);o.mkdir(exist_ok=True,parents=True)
x=pd.read_csv(pathlib.Path(a.stage1)/'clean_factors.csv',index_col=0,parse_dates=True);idx=x.index;n=len(x);cap=np.where(x.macro>=.4,1,np.where(x.macro<=-.4,.25,.5));tim=np.where(x.trend==1,1,np.where(x.trend==-1,.25,.5));periods={'Full':('2006','2025-06-05'),'Train':('2006','2014-12-31'),'Validation':('2015','2019-12-31'),'Later':('2020','2025-06-05'),'Bear':('2012','2015-12-31')};slices={k:np.flatnonzero((idx>=pd.Timestamp(l))&(idx<=pd.Timestamp(h))) for k,(l,h) in periods.items()}
def schedule(freq):
 if freq=='daily':return np.arange(1,n)
 per={'weekly':'W-FRI','monthly':'M','biweekly':'W-FRI'}[freq];z=np.flatnonzero(~idx.to_period(per).duplicated(keep='last'))
 if freq=='biweekly':z=z[::2]
 return z[z+1<n]+1

def targets(raw,core=.3,freq='weekly',buffer=0):
 raw=np.asarray(raw);raw=np.nan_to_num(raw,nan=.5);raw=raw[:,None] if raw.ndim==1 else raw
 t=np.full((n,raw.shape[1]),np.nan);prev=np.zeros(raw.shape[1]);t[0]=core;last=None
 for j in schedule(freq):
  v=raw[j-1];delta=v-prev
  if last is not None:prev+=np.where((delta*(last-prev)>0)&(abs(delta)>buffer),np.clip(delta,-.25,.25),0)
  last=v;t[j]=core+(1-core)*prev
 return t

def sim(t,price,cost=.001):
 r=price.pct_change().fillna(0).values;w=np.zeros(t.shape[1]);wealth=np.ones_like(w);nav=np.empty_like(t);weights=nav.copy();turn=nav.copy()
 for i in range(n):
  gross=1+w*r[i];wealth*=gross;w=w*(1+r[i])/gross;mask=np.isfinite(t[i]);change=np.where(mask,abs(t[i]-w),0);wealth*=1-cost*change;w=np.where(mask,t[i],w);nav[i]=wealth;weights[i]=w;turn[i]=change
 return nav,weights,turn

def stats(nav,w,turn):
 ret=nav/np.vstack([np.ones(nav.shape[1]),nav[:-1]])-1;out={}
 for k,ids in slices.items():
  i,j=ids[0],ids[-1]+1;eq=np.vstack([nav[i-1] if i else np.ones(nav.shape[1]),nav[i:j]]);years=(idx[j-1]-idx[i]).days/365.25;rr=ret[i:j];sd=rr.std(axis=0,ddof=1);out[k]=pd.DataFrame(dict(CAGR=(eq[-1]/eq[0])**(1/years)-1,vol=sd*np.sqrt(252),MDD=(eq/np.maximum.accumulate(eq,axis=0)-1).min(axis=0),Sharpe=np.divide(rr.mean(axis=0)*np.sqrt(252),sd,out=np.full_like(sd,np.nan),where=sd>0),weight=w[i:j].mean(axis=0),turnover=turn[i:j].sum(axis=0)/years))
 return out,ret
rng=np.random.default_rng(4026);allm=[];matches=[];boots=[];walk=[];sensitivity=[]
for currency,price in [('USD',x.Close),('CNY',x.CNY)]:
 signal=x.Close if currency=='USD' else x.Close*x.DEXCHUS/31.1034768
 r=signal.pct_change();vol=r.rolling(20).std()*np.sqrt(252);v60=r.rolling(60).std()*np.sqrt(252)
 vols=pd.concat([vol,v60],axis=1).max(axis=1).fillna(x[['vol20','vol60']].max(axis=1)).values if currency=='CNY' else x[['vol20','vol60']].max(axis=1).values
 vk=np.minimum(1,.15/vols);raw={'A':vk,'B':tim*vk,'C':cap*tim*vk};names=[];ts=[]
 for c in [0,.3,.6]:
  for model,v in raw.items():
   names.append(f'{model}_C{int(c*100)}');ts.append(targets(v,c));grid=np.linspace(0,1,41);ts.append(targets(v[:,None]*grid,c));names.extend([f'{model}_C{int(c*100)}_k{k:.3f}' for k in grid])
 T=np.column_stack(ts);nav,w,turn=sim(T,price);st,ret=stats(nav,w,turn)
 for k,s in st.items():
  s.index=names;allm.append(s.loc[[z for z in names if '_k' not in z]].assign(currency=currency,period=k,strategy=lambda d:d.index))
 for c in [0,30,60]:
  for model,base in [('B','A'),('C','B'),('C','A')]:
   name=f'{model}_C{c}';mi=names.index(name);gi=[i for i,z in enumerate(names) if z.startswith(f'{base}_C{c}_k')]
   for k,s in st.items():
    for mode in ['vol','weight','MDD']:
     qi=min(gi,key=lambda i:abs(s.iloc[i][mode]-s.iloc[mi][mode]));v,b=s.iloc[mi],s.iloc[qi];matches.append(dict(currency=currency,period=k,strategy=name,base=base,mode=mode,benchmark=names[qi],excess=v.CAGR-b.CAGR,CAGR=v.CAGR,benchmark_CAGR=b.CAGR,vol=v.vol,benchmark_vol=b.vol,MDD=v.MDD,benchmark_MDD=b.MDD,weight=v.weight,benchmark_weight=b.weight))
     if k=='Full' and mode=='vol':
      d=np.log1p(ret[:,mi])-np.log1p(ret[:,qi]);m=len(d)
      for block in [20,60,120]:
       starts=rng.integers(0,m,(2000,int(np.ceil(m/block))));ids=(starts[:,:,None]+np.arange(block))%m;sample=d[ids.reshape(2000,-1)[:,:m]].mean(axis=1)*252;lo,hi=np.quantile(sample,[.025,.975]);pv=min(1,2*min((sample<=0).mean(),(sample>=0).mean()));boots.append(dict(currency=currency,strategy=name,base=base,block=block,annual_log_diff=d.mean()*252,lower=lo,upper=hi,p=pv))
   tb=T[:,gi[0]:gi[0]+1].copy();selection=[]
   for year in range(2010,2026):
    train=(idx.year>=year-3)&(idx.year<year);test=idx.year==year
    if not test.any():continue
    q=min(gi,key=lambda i:abs(ret[train,i].std()-ret[train,mi].std()));tb[test,0]=T[test,q];selection.append((year,q))
   bn,bw,bt=sim(tb,price);br=bn[:,0]/np.r_[1,bn[:-1,0]]-1
   for year,q in selection:
    test=idx.year==year;walk.append(dict(currency=currency,strategy=name,base=base,year=year,benchmark=names[q],days=test.sum(),log_diff=np.log1p(ret[test,mi]).sum()-np.log1p(br[test]).sum(),strategy_vol=ret[test,mi].std()*np.sqrt(252),benchmark_vol=br[test].std()*np.sqrt(252)))
 pd.DataFrame(nav[:,[names.index(z) for z in names if '_k' not in z]],index=idx,columns=[z for z in names if '_k' not in z]).to_csv(o/f'nav_{currency}.csv')
 specs=[]
 def add(group,val,v=vk,trend=tim,c=.3,f='weekly',buf=0,cost=.001):
  for model,rr in [('A',v),('B',v*trend)]:specs.append((group,str(val),model,c,f,buf,cost,rr))
 for target in [.08,.10,.12,.15,.18,.20,.25]:add('target',target,np.minimum(1,target/vols))
 for win in [10,20,40,60,120]:add('vol_window',win,np.minimum(1,.15/(r.rolling(win).std()*np.sqrt(252)).fillna(pd.Series(vols,index=idx)).values))
 for span in [20,60]:add('EWMA',span,np.minimum(1,.15/(r.ewm(span=span,min_periods=span).std()*np.sqrt(252)).fillna(pd.Series(vols,index=idx)).values))
 for c in np.arange(0,.81,.1):add('core',round(c,2),c=c)
 for f in ['daily','weekly','biweekly','monthly']:add('frequency',f,f=f)
 for b in [0,.05,.10,.15]:add('buffer',b,buf=b)
 for cost in [.0005,.001,.002,.005]:add('cost',cost,cost=cost)
 for win in [120,150,180,200,220,250,300]:
  ma=x.Close.rolling(win).mean();t=np.where((x.Close>ma)&(ma>ma.shift(20)),1,np.where((x.Close<ma)&(ma<ma.shift(20)),.25,.5));t=np.where(ma.shift(20).notna(),t,tim);add('trend_MA',win,trend=t)
 for win in [63,126,189,252]:
  m=x.Close.pct_change(win);t=np.where(m>0,1,.25);t=np.where(m.notna(),t,tim);add('momentum',win,trend=t)
 for fast,slow in [(50,200),(60,250)]:
  f=x.Close.rolling(fast).mean();s=x.Close.rolling(slow).mean();t=np.where(f>s,1,.25);t=np.where(s.notna(),t,tim);add('dual_MA',f'{fast}/{slow}',trend=t)
 for slope in [20,40,60]:
  ma=x.Close.rolling(200).mean();t=np.where((x.Close>ma)&(ma>ma.shift(slope)),1,np.where((x.Close<ma)&(ma<ma.shift(slope)),.25,.5));t=np.where(ma.shift(slope).notna(),t,tim);add('slope',slope,trend=t)
 for cost in sorted(set(z[6] for z in specs)):
  ss=[z for z in specs if z[6]==cost];tt=np.column_stack([targets(z[7],z[3],z[4],z[5]) for z in ss]);nn,ww,tr=sim(tt,price,cost);stat,_=stats(nn,ww,tr)
  for k,s in stat.items():
   for j,z in enumerate(ss):sensitivity.append(dict(currency=currency,period=k,group=z[0],value=z[1],model=z[2],**s.iloc[j].to_dict()))
 print(currency,'done',flush=True)
pd.concat(allm).to_csv(o/'metrics.csv',index=False);pd.DataFrame(matches).to_csv(o/'matched.csv',index=False);b=pd.DataFrame(boots);b['holm_p']=np.nan;ii=b.index[b.block==60];order=b.loc[ii,'p'].sort_values().index;b.loc[order,'holm_p']=np.minimum(1,np.maximum.accumulate(b.loc[order,'p'].values*np.arange(len(order),0,-1)));b.to_csv(o/'bootstrap.csv',index=False);pd.DataFrame(walk).to_csv(o/'walk.csv',index=False);pd.DataFrame(sensitivity).to_csv(o/'sensitivity.csv',index=False)
