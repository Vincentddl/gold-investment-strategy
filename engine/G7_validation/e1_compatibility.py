"""Replay actual CDE source-rerun E1 schedules using identical FX convention."""
import argparse, json
from pathlib import Path
import pandas as pd
from replay_engine import ResearchReplay, ROOT
from run_validation import stamp, ts, START, differences, ledger_from_db

def main():
    p=argparse.ArgumentParser();p.add_argument('--run-name',required=True);a=p.parse_args()
    if Path(a.run_name).name!=a.run_name:raise ValueError('single directory name required')
    out=ROOT/'outputs'/a.run_name
    path=out/'e1_compatibility.db'
    if path.exists():raise FileExistsError(path)
    e=ResearchReplay(path)
    q=pd.read_csv(out/'normalized_quotes.csv');q=q[q.asset.isin(['XAUUSD','SYN_CNY'])]
    for asset,g in q.groupby('asset'):e.calendar(asset,g.close_at.tolist())
    with e.tx('archive source-rerun quotes'):
        for r in q.itertuples():e.snapshot(r.asset,r.close_at,r.available_at,str(r.price),r.source,r.available_at)
    e.db.execute('INSERT INTO replay_meta VALUES(?,?)',('mode','HISTORICAL_E1_COMPATIBILITY_TO_SUPPLIED_CDE_SOURCE_RERUN_NOT_MISSING_RESULTS'))
    events=[];refs={};created=stamp(START-pd.Timedelta(days=1))
    for model in ['A','B','C','HOLD','FIXED70']:
        oldm={'HOLD':'hold','FIXED70':'fixed70'}.get(model,model)
        l=pd.read_csv(out/'cde_scaffold'/f'synthetic_frozen_{oldm}_ledger.csv',index_col=0,parse_dates=True)
        for c in ('nav','cash','units','fee','trade'):l[c]*=100000
        l['qty']=l.units.diff().fillna(l.units.iloc[0]);l['state']=l.target.notna().map({True:'SETTLED',False:'NO_ORDER'})
        price=pd.read_csv(out/'normalized/SYN_CNY.csv',index_col=0,parse_dates=True).iloc[:,0]
        l['fill_price']=price.reindex(l.index).where(l.target.notna(),0)
        account='E1_'+model;refs[account]=l
        e.setup_profile(account,'SYN_CNY','CONTINUOUS_EXACT',created)
        for d,w in l.target.dropna().items():
            observed=created if d==l.index[0] else stamp(d.to_period('W-FRI').start_time,12)
            events.append((observed,0,account,d,float(w)))
        for d in l.index:events.append((stamp(d,24),1,account,d,None))
    events.sort(key=lambda x:(x[0],x[1],x[2]))
    from itertools import groupby
    for t,group in groupby(events,key=lambda x:x[0]):
        with e.tx('compatibility historical clock'):
            for _,kind,account,d,val in group:
                if kind==0:
                    sid=e.one('SELECT id FROM snapshots WHERE asset="XAUUSD" AND available_at<=? ORDER BY close_at DESC LIMIT 1',(t,))[0]
                    oid=e.signal(account,t,val,[sid],t)
                    assert e.one('SELECT due FROM orders WHERE id=?',(oid,))[0]==stamp(d,24)
                else:
                    sid=e.one('SELECT id FROM snapshots WHERE asset="SYN_CNY" AND close_at=?',(t,))[0]
                    for o in e.db.execute('SELECT id FROM orders WHERE account=? AND due=?',(account,t)).fetchall():e.execute(o[0],sid,t)
                    e.mark(account,sid,t)
    for table in ('signals','orders','fills','events','nav','positions'):
        pd.read_sql_query('SELECT * FROM '+table,e.db).to_csv(out/f'e1_{table}.csv',index=False)
    e.db.execute('PRAGMA wal_checkpoint(TRUNCATE)');e.close()
    allrows=[];checks=[]
    for account,ref in refs.items():
        actual=ledger_from_db(path,account,'GLOBAL');rows=differences(ref,actual,account,'E1_compatible_vs_CDE_source_rerun');allrows+=rows
        checks.append(dict(account=account,days=len(actual),differences=len(rows),max_nav_error=float((ref.nav-actual.nav).abs().max())))
    pd.DataFrame(allrows,columns=['comparison','account','date','field','reference','actual','delta']).to_csv(out/'e1_compatibility_differences.csv',index=False)
    (out/'e1_compatibility_summary.json').write_text(json.dumps(checks,ensure_ascii=False,indent=2),encoding='utf-8')
    assert all(c['differences']==0 for c in checks),checks
    print('E1 source-rerun compatibility passed',checks)

if __name__=='__main__':main()
