"""Explicit verified inputs; fetch output is quarantine, never automatically tradable."""
import argparse,json,csv,hashlib,subprocess,sys
from pathlib import Path
from datetime import datetime,timezone,timedelta
from integration import Integrated
from core import now,ts
from hotfix import Cache

def fetch(root):
    import urllib.request
    root=Path(root)/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ');root.mkdir(parents=True)
    results={}; end=(datetime.now(timezone.utc).date()-timedelta(days=1)).isoformat()
    def run(name,fn):
        try:
            fn(); results[name]={'status':'quarantined','retrieved_at':now()}
        except Exception as e: results[name]={'status':'failed','error':str(e),'retrieved_at':now()}
    def fx():
        with urllib.request.urlopen('https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXCHUS',timeout=20) as r: (root/'USDCNY.csv').write_bytes(r.read())
    def akfile(name,fn):
        import akshare as ak
        df=fn(ak)
        if df.empty: raise ValueError('empty response')
        df.to_csv(root/name,index=False,encoding='utf-8-sig')
    run('FX',fx)
    run('Au99.99',lambda:akfile('Au9999.csv',lambda ak:ak.spot_hist_sge(symbol='Au99.99')))
    run('518880',lambda:akfile('518880_raw.csv',lambda ak:ak.fund_etf_hist_em(symbol='518880',period='daily',start_date='20130101',end_date=end.replace('-',''),adjust='')))
    run('NAV',lambda:akfile('518880_nav.csv',lambda ak:ak.fund_exchange_nav_hist_em(fund='518880',start_date='20130101',end_date=end.replace('-',''))))
    run('XAUUSD',lambda:subprocess.run(['npx.cmd' if sys.platform=='win32' else 'npx','--yes','dukascopy-node','-i','xauusd','-from','2004-06-01','-to',end,'-t','d1','-f','csv','-v'],cwd=root,check=True,timeout=1800))
    manifest={'results':results,'files':{str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*.csv')},'warning':'verify publication timestamps and complete sessions; not order input'}
    (root/'manifest.json').write_text(json.dumps(manifest,indent=2,ensure_ascii=False),encoding='utf-8'); return manifest

def ingest(e,path,t):
    obj=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if obj.get('verified') is not True or not obj.get('provenance'): raise ValueError('explicit verified provenance required')
    with e.tx('ingest'):
        for asset,closes in obj.get('calendar',{}).items(): e.calendar(asset,closes)
        for row in obj.get('quotes',[]): e.snapshot(**row,asof=t)
        for row in obj.get('cb',[]): e.add_cb(**row,asof=t)
    return {'quotes':len(obj.get('quotes',[])),'cb':len(obj.get('cb',[]))}

def main():
    p=argparse.ArgumentParser();p.add_argument('--db',required=True);p.add_argument('--replay-at');p.add_argument('command',choices=['setup','ingest','weekly','settle','report','backup','fetch','expire','seed-cache','health','setup-all']);p.add_argument('--branch',choices=['GLOBAL','CNY']);p.add_argument('--capital',type=str,default='100000');p.add_argument('--input');p.add_argument('--output');p.add_argument('--cache',default='quarantine/cache');a=p.parse_args(); t=ts(a.replay_at) if a.replay_at else now()
    if a.command in ('fetch','seed-cache','health') and a.replay_at: raise ValueError('cache operations require wall clock')
    if True:
        # replay and wall-clock accounts MUST be in distinct databases.
        path=Path(a.db);path.parent.mkdir(parents=True,exist_ok=True); e=Integrated(path)
        try:
            with e.tx('clock mode'):
                e.db.execute('CREATE TABLE IF NOT EXISTS runtime_mode(mode TEXT PRIMARY KEY)')
                mode='replay' if a.replay_at else 'wall-clock'; row=e.db.execute('SELECT mode FROM runtime_mode').fetchone()
                if row and row[0]!=mode: raise ValueError('clock mode mismatch')
                if not row: e.db.execute('INSERT INTO runtime_mode VALUES(?)',(mode,))
            cache=Cache(e.db,a.cache)
            cutoff=(datetime.now(timezone.utc).date()-timedelta(days=1)).isoformat()
            if a.command=='seed-cache': result=cache.seed(a.input,cutoff)
            elif a.command=='fetch': result=cache.update(cutoff)
            elif a.command=='health': result=cache.health()
            elif a.command=='setup-all':
                with e.tx('setup-all'):
                    for b in ('GLOBAL','CNY'):
                        rows=e.db.execute('SELECT id,initial FROM accounts WHERE id LIKE ?',(b+'_%',)).fetchall()
                        if not rows: e.setup(b,a.capital,t)
                        elif len(rows)!=5 or any(float(r[1])!=float(a.capital) for r in rows): raise ValueError('existing account conflict; no reset')
                result={'accounts':10,'mode':'paper'}
            elif a.command=='setup': e.setup(a.branch,a.capital,t);result={'branch':a.branch,'created':t}
            elif a.command=='ingest': result=ingest(e,a.input,t)
            elif a.command=='weekly': result=e.weekly(a.branch,t,t)
            elif a.command=='settle': result=e.settle_session(**json.loads(Path(a.input).read_text()),asof=t)
            elif a.command=='expire': result=e.expire(t)
            elif a.command=='backup': e.backup(a.output);result={'backup':a.output}
            else: result=e.report(t);result['data_health']=cache.health()
        finally:e.close()
    s=json.dumps(result,ensure_ascii=False,indent=2)
    if a.output and a.command=='report': Path(a.output).write_text(s,encoding='utf-8')
    print(s)
if __name__=='__main__':main()
