"""G7.1-G7.5 offline audit runner. Every run creates a new output directory.

Original Results ZIPs are optional evidence, never synthesized. No forward paths
are opened by the replay engine. All clocks below are historical assumptions.
"""
import argparse, hashlib, io, json, platform, shutil, sys, unittest, zipfile
from datetime import datetime, timezone
from pathlib import Path
import os
import numpy as np
import pandas as pd
from replay_engine import ResearchReplay, integer_reference, ROOT, ts
sys.path.insert(0,str(ROOT/'vendor'/'cde'))
import engine as legacy
import compare as cde
from integration import factors, confirm

START=pd.Timestamp('2017-11-13'); END=pd.Timestamp('2026-11-23')
MODELS=['A','B','C','HOLD','FIXED70']
PROTECTED = Path(os.environ.get("GOLD_PROTECTED_DB", str(ROOT / ".local/protected-db-unconfigured")))
EXPECTED={name:str(ROOT/"inputs/archives"/name)
    for name in ("Gold_Stage8G_Hotfix.zip","downloads_round8.zip",
                 "Gold_Stage8_CDE_Results.zip","Gold_Stage8F_Results.zip")}

def write_json(p,v): p.write_text(json.dumps(v,ensure_ascii=False,indent=2,default=str,allow_nan=False),encoding='utf-8')
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def stamp(d,hours=0): return ts((pd.Timestamp(d).tz_localize('UTC')+pd.Timedelta(hours=hours)).isoformat())

def normalize(out):
    zpath=ROOT/'inputs/archives/downloads_round8.zip';z=zipfile.ZipFile(zpath)
    stats=[]; excluded=[]; series={};manifest=[]
    specs={'XAUUSD':('timestamp','close'),'USDCNY':('observation_date','DEXCHUS'),
           'Au99.99':('date','close'),'518880':('日期','收盘'),'NAV':('净值日期','单位净值'),
           'QFQ':('日期','收盘')}
    for asset,(dc,pc) in specs.items():
        name=next(n for n in z.namelist() if (asset=='XAUUSD' and n.startswith('download/')) or
            Path(n).name=={'USDCNY':'USDCNY.csv','Au99.99':'Au9999.csv','518880':'518880_raw.csv',
                           'NAV':'518880_nav.csv','QFQ':'518880_qfq.csv'}.get(asset))
        raw=z.read(name);df=pd.read_csv(io.BytesIO(raw));manifest.append(dict(member=name,sha256=hashlib.sha256(raw).hexdigest(),bytes=len(raw)))
        dates=pd.to_datetime(df[dc],unit='ms',utc=True).dt.tz_localize(None) if asset=='XAUUSD' else pd.to_datetime(df[dc],errors='raise')
        prices=pd.to_numeric(df[pc],errors='coerce');s=pd.Series(prices.to_numpy(),index=pd.DatetimeIndex(dates),name=asset)
        if s.index.has_duplicates: raise ValueError('duplicate dates '+asset)
        if not s.index.is_monotonic_increasing: s=s.sort_index()
        if np.isinf(s).any() or (s.dropna()<=0).any(): raise ValueError('invalid price '+asset)
        for d in s[s.isna()].index: excluded.append(dict(asset=asset,date=d,reason='missing source value'))
        s=s.dropna()
        if asset=='XAUUSD':
            # Explicit research normalization: discard Sunday short bars, do not
            # silently merge them into Monday. Raw archive remains unchanged.
            for d in s[s.index.day_of_week>=5].index: excluded.append(dict(asset=asset,date=d,reason='weekend UTC bar excluded by research calendar'))
            s=s[s.index.day_of_week<5]
        series[asset]=s
        s.rename_axis('date').to_csv(out/'normalized'/f'{asset.replace(".","")}.csv')
        stats.append(dict(asset=asset,raw_rows=len(df),normalized_rows=len(s),first=s.index[0],last=s.index[-1]))
    fx=series['USDCNY'];gold=series['XAUUSD'];lag=fx.copy();lag.index+=pd.Timedelta(days=7)
    mark=fx.reindex(gold.index,method='ffill',tolerance=pd.Timedelta(days=14))
    # FX available at observation_date+7d 00:00 UTC, sampled at GOLD BAR CLOSE
    # (next UTC midnight), exactly matching Integrated.weekly's lookup.
    lagvalues=lag.reindex(gold.index+pd.Timedelta(days=1),method='ffill',tolerance=pd.Timedelta(days=14));lagvalues.index=gold.index
    series['SYN_CNY']=(gold*mark/31.1034768).dropna()
    series['GLOBAL_VOL']=(gold*lagvalues/31.1034768).dropna()
    for key in ('SYN_CNY','GLOBAL_VOL'):series[key].rename_axis('date').to_csv(out/'normalized'/f'{key}.csv')
    pd.DataFrame(stats).to_csv(out/'data_health.csv',index=False)
    pd.DataFrame(excluded).to_csv(out/'excluded_rows.csv',index=False)
    write_json(out/'archive_members.json',manifest)
    return series

def source_calendar(series,out):
    quotes=[]
    for asset in ('XAUUSD','USDCNY','Au99.99','518880','SYN_CNY'):
        for d,p in series[asset].items():
            close=stamp(d,24 if asset in ('XAUUSD','SYN_CNY') else 7.5 if asset=='Au99.99' else 7 if asset=='518880' else 0)
            available=stamp(d+pd.Timedelta(days=7)) if asset=='USDCNY' else close
            quotes.append(dict(asset=asset,date=d.date().isoformat(),close_at=close,available_at=available,price=p,
                source='HISTORICAL_ASSUMPTION:'+asset,availability_basis='ASSUMED_NOT_PIT',vintage='latest supplied historical export'))
    q=pd.DataFrame(quotes).sort_values(['available_at','asset','close_at']).reset_index(drop=True)
    q.to_csv(out/'normalized_quotes.csv',index=False)
    q[['asset','date','close_at']].sort_values(['asset','close_at']).to_csv(out/'calendar.csv',index=False)
    # Observed rows define the simulated calendar, never an official holiday list.
    gaps=[]
    for a in ('XAUUSD','Au99.99','518880'):
        s=series[a].loc[START:END]
        for d in pd.bdate_range(s.index[0],s.index[-1]).difference(s.index):
            gaps.append(dict(asset=a,date=d,classification='absent_source_row_holiday_or_missing_unresolved'))
    pd.DataFrame(gaps).to_csv(out/'calendar_gaps.csv',index=False)
    return q

def independent_signals(series,cb):
    result={}
    for branch in ('GLOBAL','CNY'):
        trend=series['XAUUSD' if branch=='GLOBAL' else 'Au99.99']
        volp=series['GLOBAL_VOL'] if branch=='GLOBAL' else trend
        trend=trend.reindex(volp.index)
        ma=trend.rolling(200).mean();old=ma.shift(20)
        returns=volp.pct_change(fill_method=None)
        s20=returns.rolling(20).std()*np.sqrt(252);s60=returns.rolling(60).std()*np.sqrt(252)
        v=(.15/pd.concat([s20,s60],axis=1).max(axis=1,skipna=False)).clip(upper=1)
        t=pd.Series(np.select([(trend>ma)&(ma>old),(trend<ma)&(ma<old)],[1.,.25],default=.5),index=trend.index).where(old.notna())
        table=cde.raw_signals(volp,trend,cb)
        table['T']=t;table['V']=v;table['M']=table.gate.fillna(1)
        table['MA200']=ma;table['MA200_old']=old;table['sigma20']=s20;table['sigma60']=s60
        result[branch]=table
    return result

def planned_targets(series,sigs,out):
    plans={};records=[]
    for branch in ('GLOBAL','CNY'):
        price=series['SYN_CNY' if branch=='GLOBAL' else '518880'].loc[START:END]
        for model in MODELS:
            if model in ('A','B','C'):
                target,rec=cde.schedule(sigs[branch][model],price.index,END)
                rec['observed']=[stamp(d.to_period('W-FRI').end_time.normalize()+pd.Timedelta(days=1),12) for d in rec.signal_date]
                for row in rec.itertuples(): records.append(dict(branch=branch,model=model,signal_date=row.signal_date,fill_date=row.fill_date,target=row.target,observed=row.observed))
            else:
                target=pd.Series(np.nan,index=price.index);target.iloc[0]=1 if model=='HOLD' else .7
                if model=='FIXED70':
                    for i in range(1,len(price)):
                        if price.index[i].to_period('W-FRI')!=price.index[i-1].to_period('W-FRI'):target.iloc[i]=.7
                rec=pd.DataFrame()
            plans[(branch,model)]=(price,target,rec)
    pd.DataFrame(records).to_csv(out/'planned_orders.csv',index=False)
    for b in sigs:sigs[b].to_csv(out/f'{b}_independent_factors.csv',index_label='date')
    return plans

def init_calendar(e,q):
    for asset,g in q.groupby('asset'):e.calendar(asset,g.close_at.tolist())

def load_snapshot(e,row):
    return e.snapshot(row.asset,row.close_at,row.available_at,str(row.price),row.source,row.available_at)

def native_replay(q,cb,out):
    path=out/'g56_native.db';e=ResearchReplay(path);init_calendar(e,q)
    e.db.execute('INSERT INTO replay_meta VALUES(?,?)',('mode','HISTORICAL_SIMULATION_ASSUMED_TIMESTAMPS'))
    created=stamp(START-pd.Timedelta(days=1))
    for b in ('GLOBAL','CNY'):e.setup(b,100000,created)
    warmup_start=stamp(START-pd.Timedelta(days=800))
    events=[(r.available_at,0,r) for r in q.itertuples() if warmup_start<=r.available_at<=stamp(END,24)]
    for r in cb.dropna(subset=['cb_supply_ratio']).itertuples():
        a=stamp(pd.Timestamp(r.period)+pd.Timedelta(days=60))
        if a<=stamp(END,24):events.append((a,1,r))
    events.append((created,2,None))
    for d in pd.date_range(START,END,freq='W-SAT'):events.append((stamp(d,12),3,None))
    events.sort(key=lambda x:(x[0],x[1]))
    weekly=[];errors=[]
    from itertools import groupby
    for t,group in groupby(events,key=lambda x:x[0]):
        for _,kind,row in group:
            if kind==0:
                # Quotes are inserted only when the simulated clock reaches availability.
                with e.tx('historical quote and mark'):
                    sid=load_snapshot(e,row)
                    if row.asset in ('518880','SYN_CNY') and START<=pd.Timestamp(row.date)<=END:
                        result=e.settle_session(row.asset,row.close_at,sid,t)
                        for a,v in result.items():
                            if 'error' in v:errors.append(dict(at=t,branch=a,operation='settle',error=v['error']))
            elif kind==1:
                e.add_cb(str(row.period.date()),t,row.cb_supply_ratio,'REVISED_CDE_CB_ASSUMED_PLUS60D',t)
            elif kind==2:
                # Match reference first-session core initialization explicitly.
                for b in ('GLOBAL','CNY'):
                    trend='XAUUSD' if b=='GLOBAL' else 'Au99.99'
                    evidence=e.one('SELECT id FROM snapshots WHERE asset=? AND available_at<=? ORDER BY close_at DESC LIMIT 1',(trend,t))[0]
                    for m in MODELS:e.signal(b+'_'+m,t,1 if m=='HOLD' else .7 if m=='FIXED70' else .3,[evidence],t)
            else:
                for b in ('GLOBAL','CNY'):
                    try:weekly.append(e.weekly(b,t,t))
                    except Exception as ex:errors.append(dict(at=t,branch=b,operation='weekly',error=str(ex)))
    write_json(out/'native_weekly.json',weekly)
    pd.DataFrame(errors,columns=['at','branch','operation','error']).to_csv(out/'native_errors.csv',index=False)
    for table in ('orders','signals','fills','events','nav','alerts','positions','weekly'):
        pd.read_sql_query('SELECT * FROM '+table,e.db).to_csv(out/f'native_{table}.csv',index=False)
    e.db.execute('PRAGMA wal_checkpoint(TRUNCATE)');e.close()
    return weekly,errors

def reference_ledgers(plans,out):
    refs={}
    for (branch,m),(price,target,rec) in plans.items():
        # Normalize initial capital to 100000 to compare all absolute fields.
        l=legacy.simulate(price,target,cost=.001,exact=True,cash_rate=0)
        for col in ('nav','cash','units','fee','trade'):l[col]*=100000
        l['qty']=l.units.diff().fillna(l.units.iloc[0]);l['fill_price']=np.where(target.notna(),price,0)
        l['target']=target;l['state']=np.where(target.notna(),'SETTLED','NO_ORDER');l['interest']=0.
        key=branch+'_CONT_'+m;refs[key]=l
        if branch=='CNY':
            for rate in (0,.02):refs[f'CNY_F{int(rate*100)}_{m}']=integer_reference(price,target,rate)
    for key,l in refs.items():l.to_csv(out/f'reference_{key}.csv',index_label='date')
    return refs

def execution_replay(q,plans,refs,out):
    e=ResearchReplay(out/'aligned_replay.db');init_calendar(e,q)
    e.db.execute('INSERT INTO replay_meta VALUES(?,?)',('mode','HISTORICAL_RESEARCH_PROFILES_NOT_ORIGINAL_RESULTS'))
    # Only direct replay-specific profiles use these tables. They never touch vendor configs.
    created=stamp(START-pd.Timedelta(days=1));events=[]
    with e.tx('archive historical quotes'):
        for row in q.itertuples():
            # Preload archived historical input, retaining available_at checks.
            load_snapshot(e,row)
    for account,ref in refs.items():
        branch=account.split('_')[0];m=account.split('_')[-1];price,target,rec=plans[(branch,m)]
        profile='CONTINUOUS_EXACT' if '_CONT_' in account else 'F_2' if '_F2_' in account else 'F_0'
        asset='SYN_CNY' if branch=='GLOBAL' else '518880'
        e.setup_profile(account,asset,profile,created)
        for d,w in target.dropna().items():
            if d==price.index[0]:observed=created
            else:observed=stamp(d.to_period('W-FRI').start_time,12)
            # Use scheduled record's actual observation when available.
            if not rec.empty:
                hit=rec[rec.fill_date==d]
                if not hit.empty:observed=stamp(hit.iloc[-1].signal_date.to_period('W-FRI').end_time.normalize()+pd.Timedelta(days=1),12)
            events.append((observed,0,account,d,float(w)))
        for d,p in price.items():events.append((stamp(d,24 if branch=='GLOBAL' else 7),1,account,d,float(p)))
    events.sort(key=lambda x:(x[0],x[1],x[2]))
    for t,kind,account,d,val in events:
        asset='SYN_CNY' if account.startswith('GLOBAL') else '518880'
        if kind==0:
            trend='XAUUSD' if asset=='SYN_CNY' else 'Au99.99'
            evidence=e.one('SELECT id FROM snapshots WHERE asset=? AND available_at<=? ORDER BY close_at DESC LIMIT 1',(trend,t))[0]
            oid=e.signal(account,t,val,[evidence],t)
            expected_due=stamp(d,24 if asset=='SYN_CNY' else 7)
            if e.one('SELECT due FROM orders WHERE id=?',(oid,))[0]!=expected_due:
                raise AssertionError('planned fill date differs from calendar: '+account+' '+str(d))
        else:
            s=e.one('SELECT id FROM snapshots WHERE asset=? AND close_at=?',(asset,t))[0]
            with e.tx('replay daily session'):
                e.accrue(account,t)
                for o in e.db.execute('SELECT id FROM orders WHERE account=? AND due=?',(account,t)).fetchall():e.execute(o[0],s,t)
                e.mark(account,s,t)
    for table in ('orders','signals','fills','events','nav','cash_events','positions'):
        pd.read_sql_query('SELECT * FROM '+table,e.db).to_csv(out/f'aligned_{table}.csv',index=False)
    write_json(out/'aligned_integrity.json',dict(integrity=e.db.execute('PRAGMA integrity_check').fetchone()[0],foreign_keys=[list(r) for r in e.db.execute('PRAGMA foreign_key_check')]))
    e.db.execute('PRAGMA wal_checkpoint(TRUNCATE)');e.close()

def ledger_from_db(db,account,branch,initial=100000):
    import sqlite3
    con=sqlite3.connect(f'file:{db.as_posix()}?mode=ro',uri=True)
    l=pd.read_sql_query('''SELECT n.close_at,n.cash,n.units,n.value AS nav,
       COALESCE(f.fee,0) AS fee,COALESCE(f.qty,0) AS qty,COALESCE(f.price,0) AS fill_price,
       s.target,COALESCE((SELECT state FROM events WHERE order_id=o.id ORDER BY seq DESC LIMIT 1),'NO_ORDER') AS state
       FROM nav n LEFT JOIN orders o ON o.account=n.account AND o.due=n.close_at
       LEFT JOIN signals s ON s.id=o.signal LEFT JOIN fills f ON f.order_id=o.id
       WHERE n.account=? ORDER BY n.close_at''',con,params=(account,))
    con.close()
    if l.empty:return l
    d=pd.to_datetime(l.close_at,utc=True).dt.tz_localize(None)
    if branch=='GLOBAL':d-=pd.Timedelta(days=1)
    l.index=pd.DatetimeIndex(d.dt.normalize());l.index.name='date'
    for c in ('nav','cash','units','fee','qty','fill_price','target'):l[c]=pd.to_numeric(l[c],errors='coerce')
    return l

def differences(a,b,account,comparison,tol=1e-6):
    rows=[]
    for d in a.index.union(b.index):
        if d not in a.index or d not in b.index:
            rows.append(dict(comparison=comparison,account=account,date=d,field='missing_row',reference=d in a.index,actual=d in b.index,delta=np.nan));continue
        for c in ('target','state','qty','fill_price','fee','units','cash','nav'):
            x,y=a.loc[d,c],b.loc[d,c]
            if c=='fill_price' and abs(float(a.loc[d,'qty']))<1e-10 and abs(float(b.loc[d,'qty']))<1e-10:continue
            if pd.isna(x) and pd.isna(y):continue
            match=x==y if c=='state' else pd.notna(x) and pd.notna(y) and abs(float(x)-float(y))<=tol
            if not match:rows.append(dict(comparison=comparison,account=account,date=d,field=c,reference=x,actual=y,delta=float(y)-float(x) if c!='state' else np.nan))
    return rows

def audit_signals(weekly,sigs,out):
    rows=[]
    for w in weekly:
        branch=w['branch'];dt=pd.Timestamp(w['observed']).tz_localize(None)
        available=sigs[branch].loc[:dt.normalize()-pd.Timedelta(days=1)]
        # Saturday decision uses the last gold source date through Friday.
        if available.empty:continue
        ref=available.iloc[-1]
        for field in ('T','V','M','MA200','MA200_old','sigma20','sigma60'):
            x=float(ref[field]);y=float(w['factors'][field]);rows.append(dict(branch=branch,observed=w['observed'],source_date=available.index[-1],field=field,reference=x,native=y,delta=y-x,within_tolerance=abs(y-x)<=1e-10))
        for model in ('A','B','C'):
            x=float(ref[model]);y=w['models'][model]['raw'];rows.append(dict(branch=branch,observed=w['observed'],source_date=available.index[-1],field='raw_'+model,reference=x,native=y,delta=y-x,within_tolerance=abs(y-x)<=1e-10))
    pd.DataFrame(rows).to_csv(out/'signal_comparison.csv',index=False)
    return rows

def main():
    p=argparse.ArgumentParser();p.add_argument('--run-name',default=datetime.now(timezone.utc).strftime('run_%Y%m%dT%H%M%SZ'));a=p.parse_args()
    if Path(a.run_name).name!=a.run_name:raise ValueError('run-name must be a single directory name')
    out=ROOT/'outputs'/a.run_name;out.mkdir(parents=True,exist_ok=False);(out/'normalized').mkdir()
    print('OUTPUT',out,flush=True)
    before=sha(PROTECTED) if PROTECTED.is_file() else None
    manifest=[]
    for name,original in EXPECTED.items():
        local=ROOT/'inputs/archives'/name;path=Path(original)
        manifest.append(dict(name=name,requested_path=original,exists_at_requested_path=path.is_file(),bundled=local.is_file(),sha256=sha(local) if local.is_file() else None,status='available' if local.is_file() else 'MISSING'))
    write_json(out/'input_manifest.json',manifest)
    stream=io.StringIO();loader=unittest.TestLoader();suite=unittest.TestSuite()
    for name in ('test_core','test_integration','test_hotfix'):suite.addTests(loader.loadTestsFromName(name))
    result=unittest.TextTestRunner(stream=stream,verbosity=2).run(suite)
    (out/'tests_vendor.log').write_text(stream.getvalue(),encoding='utf-8')
    print('Vendor tests',result.testsRun,'passed',result.wasSuccessful(),flush=True)
    adapter_stream=io.StringIO()
    adapter_result=unittest.TextTestRunner(stream=adapter_stream,verbosity=2).run(loader.loadTestsFromName('test_replay'))
    (out/'tests_replay.log').write_text(adapter_stream.getvalue(),encoding='utf-8')
    s=normalize(out);q=source_calendar(s,out)
    cb=pd.read_csv(ROOT/'vendor/cde/central_bank.csv',parse_dates=['period'])
    sigs=independent_signals(s,cb);plans=planned_targets(s,sigs,out)
    print('Normalized data and schedules ready',flush=True)
    weekly,errors=native_replay(q,cb,out)
    print('Native replay',len(weekly),'weekly decisions;',len(errors),'errors',flush=True)
    refs=reference_ledgers(plans,out);execution_replay(q,plans,refs,out)
    print('Aligned execution replay finished',flush=True)
    allrows=[];summaries=[]
    for key,ref in refs.items():
        branch=key.split('_')[0];model=key.split('_')[-1]
        actual=ledger_from_db(out/'aligned_replay.db',key,branch)
        rows=differences(ref,actual,key,'aligned_vs_reference');allrows+=rows
        summaries.append(dict(comparison='aligned_vs_reference',account=key,reference_rows=len(ref),actual_rows=len(actual),differences=len(rows),first_difference=str(rows[0]) if rows else None,max_nav_error=float((actual.nav-ref.nav).abs().max())))
        if '_CONT_' in key:
            native=ledger_from_db(out/'g56_native.db',branch+'_'+model,branch)
            # For CNY, the native profile is the integer F0 convention.
            reference=refs['CNY_F0_'+model] if branch=='CNY' else ref
            rows=differences(reference,native,branch+'_'+model,'native_vs_common_reference');allrows+=rows
            summaries.append(dict(comparison='native_vs_common_reference',account=branch+'_'+model,reference_rows=len(reference),actual_rows=len(native),differences=len(rows),first_difference=str(rows[0]) if rows else None,max_nav_error=float((native.nav-reference.nav).abs().max())))
    df=pd.DataFrame(allrows,columns=['comparison','account','date','field','reference','actual','delta']);df.to_csv(out/'differences.csv',index=False)
    if not df.empty:df.sort_values(['date','comparison','account']).groupby(['comparison','account'],sort=False).head(1).to_csv(out/'first_differences.csv',index=False)
    else:df.to_csv(out/'first_differences.csv',index=False)
    signalrows=audit_signals(weekly,sigs,out)
    after=sha(PROTECTED) if PROTECTED.is_file() else None
    write_json(out/'protection.json',dict(path=str(PROTECTED),before=before,after=after,unchanged=before==after,forward_tasks='not accessed or modified'))
    summary=dict(status='PARTIAL_MISSING_ORIGINAL_RESULTS',start=str(START.date()),end=str(END.date()),vendor_tests=result.testsRun,vendor_tests_passed=result.wasSuccessful(),native_weekly=len(weekly),native_errors=len(errors),
        signal_fields_compared=len(signalrows),signal_field_differences=sum(not r['within_tolerance'] for r in signalrows),comparisons=summaries,
        missing_original_results=[m['name'] for m in manifest if m['status']=='MISSING'],protected_db_unchanged=before==after,
        replay_tests=adapter_result.testsRun,replay_tests_passed=adapter_result.wasSuccessful(),
        environment=dict(python=sys.version,pandas=pd.__version__,numpy=np.__version__,platform=platform.platform()))
    write_json(out/'summary.json',summary)
    print(json.dumps(summary,ensure_ascii=False,default=str),flush=True)
    print('Reproducible audit outputs written',flush=True)
    if not result.wasSuccessful() or not adapter_result.wasSuccessful():raise SystemExit(1)

if __name__=='__main__': main()
