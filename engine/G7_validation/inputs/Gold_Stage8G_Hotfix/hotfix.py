"""Unverified cache only. Never supplies order evidence automatically."""
import csv, io, json, hashlib, zipfile, sqlite3, time, tempfile, subprocess, sys, urllib.request
from pathlib import Path
from datetime import datetime, timezone, timedelta, date
from decimal import Decimal
from core import now
SPECS={'FX':('USDCNY.csv','observation_date','DEXCHUS'),'Au99.99':('Au9999.csv','date','close'),'518880':('518880_raw.csv','日期','收盘'),'NAV':('518880_nav.csv','净值日期','单位净值'),'XAUUSD':('XAUUSD.csv','timestamp','close')}
START={'FX':'2004-01-01','Au99.99':'2016-01-01','518880':'2013-01-01','NAV':'2013-01-01','XAUUSD':'2004-06-01'}
def parse(asset,raw):
    _,dk,pk=SPECS[asset]; out={}
    for row in csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))):
        d=row[dk]; d=datetime.fromtimestamp(int(d)/1000,timezone.utc).date().isoformat() if asset=='XAUUSD' else date.fromisoformat(d).isoformat()
        p=row[pk].strip()
        if asset=='FX' and p in ('','.'): continue
        v=Decimal(p)
        if not v.is_finite() or v<=0: raise ValueError('invalid price '+d)
        if d in out: raise ValueError('duplicate date '+d)
        out[d]=v
    if not out: raise ValueError('empty data')
    return out
class Cache:
    def __init__(self,db,root):
        self.root=Path(root); self.root.mkdir(parents=True,exist_ok=True); self.db=db
        db.executescript('''CREATE TABLE IF NOT EXISTS raw_cache(asset TEXT, day TEXT, price TEXT, source TEXT, PRIMARY KEY(asset,day)); CREATE TABLE IF NOT EXISTS fetch_health(seq INTEGER PRIMARY KEY,asset TEXT,at TEXT,status TEXT,detail TEXT);''')
    def log(self,a,status,detail):
        with self.db:
            self.db.execute('INSERT INTO fetch_health(asset,at,status,detail) VALUES(?,?,?,?)',(a,now(),status,detail))
            if status=='failed': self.db.execute('INSERT INTO alerts(at,operation,detail) VALUES(?,?,?)',(now(),'fetch:'+a,detail))
    def merge(self,a,raw,source,cutoff):
        h=hashlib.sha256(raw).hexdigest(); p=self.root/(h+'.csv')
        if not p.exists():
            with tempfile.NamedTemporaryFile(dir=self.root,delete=False) as f: f.write(raw); tmp=Path(f.name)
            tmp.replace(p)
        rows={d:v for d,v in parse(a,raw).items() if d<=cutoff}
        if not rows: raise ValueError('no completed-date candidates')
        existing={r[0]:(Decimal(r[1]),r[2]) for r in self.db.execute('SELECT day,price,source FROM raw_cache WHERE asset=?',(a,))}
        overlap=existing.keys() & rows.keys()
        if existing and not overlap: raise ValueError('no overlap; manual review required')
        if any(existing[d][0]!=rows[d] for d in overlap): raise ValueError('overlap price conflict; archived for review '+h)
        if any(s!=source for _,s in existing.values()): raise ValueError('source change requires manual review')
        with self.db:
            self.db.executemany('INSERT OR IGNORE INTO raw_cache VALUES(?,?,?,?)',[(a,d,str(v),source) for d,v in rows.items()])
        return {'new':len(rows.keys()-existing.keys()),'overlap':len(overlap),'sha256':h}
    def health(self):
        result={}
        for a in SPECS:
            n,lo,hi=self.db.execute('SELECT count(*),min(day),max(day) FROM raw_cache WHERE asset=?',(a,)).fetchone()
            r=self.db.execute('SELECT at,status,detail FROM fetch_health WHERE asset=? ORDER BY seq DESC LIMIT 1',(a,)).fetchone()
            result[a]={'rows':n,'first':lo,'last':hi,'last_attempt':dict(r) if r else None,'calendar_days_since_last':(datetime.now(timezone.utc).date()-date.fromisoformat(hi)).days if hi else None,'verified_for_orders':False}
        return result
    def start(self,a):
        hi=self.db.execute('SELECT max(day) FROM raw_cache WHERE asset=?',(a,)).fetchone()[0]
        return (date.fromisoformat(hi)-timedelta(days=14)).isoformat() if hi else START[a]
    def seed(self,path,cutoff):
        out={}
        with zipfile.ZipFile(path) as z:
            for a,(name,_,_) in SPECS.items():
                try:
                    names=[n for n in z.namelist() if (n.replace('\\','/').split('/')[-1]==name or a=='XAUUSD' and n.replace('\\','/').split('/')[-1].startswith('xauusd-') and n.endswith('.csv'))]
                    if len(names)!=1: raise ValueError('missing or ambiguous file')
                    out[a]=self.merge(a,z.read(names[0]),source_for(a),cutoff); self.log(a,'cached',json.dumps(out[a]))
                except Exception as e: self.log(a,'failed',str(e)); out[a]={'error':str(e)}
        return out
    def update(self,cutoff,provider=None,sleep=time.sleep):
        provider=provider or download; out={}
        for a in SPECS:
            last=self.db.execute('SELECT at,status FROM fetch_health WHERE asset=? ORDER BY seq DESC LIMIT 1',(a,)).fetchone()
            if last and last[1]=='failed' and datetime.now(timezone.utc)-datetime.fromisoformat(last[0])<timedelta(minutes=15):
                out[a]={'status':'cooldown'}; continue
            try:
                for attempt in range(2):
                    try: raw=provider(a,self.start(a),cutoff); break
                    except Exception:
                        if attempt or a=='518880': raise
                        sleep(3)
                out[a]=self.merge(a,raw,source_for(a),cutoff); self.log(a,'cached',json.dumps(out[a]))
            except Exception as e: self.log(a,'failed',str(e)); out[a]={'error':str(e)}
        return out
def source_for(a): return {'FX':'FRED DEXCHUS','Au99.99':'AKShare SGE','518880':'AKShare Eastmoney raw','NAV':'AKShare Eastmoney NAV','XAUUSD':'Dukascopy UTC bid D1'}[a]
def download(a,start,end):
    if a=='FX':
        with urllib.request.urlopen('https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXCHUS&cosd='+start+'&coed='+end,timeout=25) as r: return r.read()
    if a=='XAUUSD':
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(['npx.cmd' if sys.platform=='win32' else 'npx','--yes','dukascopy-node','-i','xauusd','-from',start,'-to',end,'-t','d1','-f','csv','-v'],cwd=d,check=True,timeout=300)
            files=list(Path(d).rglob('*.csv'))
            if len(files)!=1: raise ValueError('unexpected download files')
            return files[0].read_bytes()
    import akshare as ak
    s,e=start.replace('-',''),end.replace('-','')
    if a=='Au99.99': df=ak.spot_hist_sge(symbol='Au99.99') # endpoint full history
    elif a=='518880': df=ak.fund_etf_hist_em(symbol='518880',period='daily',start_date=s,end_date=e,adjust='')
    else: df=ak.fund_exchange_nav_hist_em(fund='518880',start_date=s,end_date=e)
    return df.to_csv(index=False).encode('utf-8-sig')
