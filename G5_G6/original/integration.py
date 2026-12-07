"""G5/G6 paper-only integration. Verified timestamped input, no implicit historical availability."""
import json, math, statistics, sqlite3
from pathlib import Path
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from core import Engine, ts, now, digest, canon, dec
FROZEN=json.loads(Path(__file__).with_name('frozen_reference.json').read_text())
ASSETS={'GLOBAL':('XAUUSD','SYN_CNY'),'CNY':('Au99.99','518880')}

def factors(trend, vol):
    if len(trend)<220 or len(vol)<61: raise ValueError('insufficient warmup')
    if any(not math.isfinite(x) or x<=0 for x in trend+vol): raise ValueError('invalid price')
    ma=statistics.mean(trend[-200:]); old=statistics.mean(trend[-220:-20]); p=trend[-1]
    t=1 if p>ma>old else .25 if p<ma<old else .5
    r=[b/a-1 for a,b in zip(vol,vol[1:])]; s20=statistics.stdev(r[-20:])*math.sqrt(252); s60=statistics.stdev(r[-60:])*math.sqrt(252)
    v=min(1,.15/max(s20,s60)) if max(s20,s60)>0 else 1
    return dict(T=t,V=v,MA200=ma,MA200_old=old,sigma20=s20,sigma60=s60)

def confirm(raw,u,prev):
    if prev is not None and (raw-u)*(prev-u)>0: u+=max(-.25,min(.25,raw-u))
    return min(1,max(0,u))

class Integrated(Engine):
    def __init__(self,path):
        super().__init__(path)
        self.db.executescript('''CREATE TABLE IF NOT EXISTS cb(id TEXT PRIMARY KEY, period TEXT, available TEXT, ratio REAL, source TEXT);
        CREATE TABLE IF NOT EXISTS weekly(branch TEXT, week TEXT, observed TEXT, payload TEXT, PRIMARY KEY(branch,week));''')
        for table in ('cb','weekly'):
            for op in ('UPDATE','DELETE'):
                self.db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{op}_{table} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'immutable record'); END")
    @contextmanager
    def tx(self,op):
        # outer weekly operation commits all accounts and confirmation state together
        if self.db.in_transaction:
            yield
        else:
            with super().tx(op): yield
    def setup(self,branch,capital,created):
        _,asset=ASSETS[branch]
        cfg=dict(lot='0.00000001' if branch=='GLOBAL' else '100',commission='0.001' if branch=='GLOBAL' else '0.00025',minimum='0' if branch=='GLOBAL' else '5',slippage='0' if branch=='GLOBAL' else '0.0005',buffer='0' if branch=='GLOBAL' else '0.03',max_jump='0.15',max_delay_hours=24, frozen=FROZEN,branch=branch)
        with self.tx('setup'):
            self.version(branch+'-G56',cfg)
            for m in ('A','B','C','HOLD','FIXED70'): self.account(branch+'_'+m,branch+'-G56',asset,capital,created)
    def add_cb(self,period,available,ratio,source,asof):
        a,t=ts(available),ts(asof); p=datetime.fromisoformat(period).date()
        if a>t or p>=datetime.fromisoformat(a).date() or not math.isfinite(float(ratio)) or not source.strip(): raise ValueError('bad CB release')
        val=(period,a,float(ratio),source); id=digest(val)
        with self.tx('cb'): self.put('cb','id',(id,*val))
    def gate(self,observed):
        rows=self.db.execute('SELECT * FROM cb WHERE available<=? ORDER BY period,available,id',(observed,)).fetchall(); latest={r['period']:r for r in rows}; q=list(latest.values())
        if len(q)<9: return 1,{'fallback':'insufficient CB history','ids':[r['id'] for r in q]}
        cur=q[-1]; med=statistics.median([r['ratio'] for r in q[-13:-1]])
        if datetime.fromisoformat(observed)-datetime.fromisoformat(cur['available'])>timedelta(days=150): return 1,{'fallback':'stale CB','ids':[r['id'] for r in q[-13:]]}
        return (.75 if cur['ratio']<med else 1),{'ratio':cur['ratio'],'median':med,'ids':[r['id'] for r in q[-13:]]}
    def history(self,asset,observed,n):
        sessions=[r[0] for r in self.db.execute('SELECT close_at FROM calendar WHERE asset=? AND close_at<=? ORDER BY close_at DESC LIMIT ?',(asset,observed,n))][::-1]
        if len(sessions)<n: raise ValueError('calendar warmup insufficient '+asset)
        rows=[]
        for c in sessions:
            r=self.db.execute('SELECT * FROM snapshots WHERE asset=? AND close_at=? AND available_at<=? ORDER BY available_at DESC,id DESC LIMIT 1',(asset,c,observed)).fetchone()
            if r is None: raise ValueError('missing expected session '+asset+' '+c)
            rows.append(r)
        return rows
    def weekly(self,branch,observed,asof):
        o,t=ts(observed),ts(asof); dt=datetime.fromisoformat(o); week=dt.date().isoformat(); trend,asset=ASSETS[branch]
        # Explicit Saturday decision, source calendar must contain next week's sessions.
        if dt.weekday()!=5 or o!=t: raise ValueError('Saturday UTC decision required')
        with self.tx('weekly'):
            existing=self.db.execute('SELECT payload FROM weekly WHERE branch=? AND week=?',(branch,week)).fetchone()
            if existing: return json.loads(existing[0])
            prior=self.db.execute('SELECT * FROM weekly WHERE branch=? ORDER BY week DESC LIMIT 1',(branch,)).fetchone()
            if prior and (datetime.fromisoformat(week)-datetime.fromisoformat(prior['week'])).days<=0: raise ValueError('out of sequence weekly state')
            tr=self.history(trend,o,220)
            if dt-datetime.fromisoformat(tr[-1]['close_at'])>timedelta(days=7): raise ValueError('stale trend')
            if not self.db.execute('SELECT 1 FROM calendar WHERE asset=? AND close_at>?',(trend,o)).fetchone(): raise ValueError('future calendar missing')
            if branch=='GLOBAL':
                vol=[]; fxids=[]
                for r in tr[-61:]:
                    # FX must already have been available on that historical gold close, not today's vintage.
                    fx=self.db.execute('SELECT * FROM snapshots WHERE asset="USDCNY" AND available_at<=? AND close_at<=? ORDER BY close_at DESC,available_at DESC,id DESC LIMIT 1',(r['close_at'],r['close_at'])).fetchone()
                    if fx is None or datetime.fromisoformat(r['close_at'])-datetime.fromisoformat(fx['close_at'])>timedelta(days=14): raise ValueError('missing/stale FX')
                    vol.append(float(r['price'])*float(fx['price'])/31.1034768); fxids.append(fx['id'])
            else: vol=[float(r['price']) for r in tr[-61:]]; fxids=[]
            f=factors([float(r['price']) for r in tr],vol); m,cb=self.gate(o); f.update(M=m,cb=cb)
            prev=json.loads(prior['payload']) if prior else None; consecutive=prior and (datetime.fromisoformat(week)-datetime.fromisoformat(prior['week'])).days==7
            raw={'A':f['V'],'B':f['T']*f['V'],'C':f['T']*f['V']*m}; result=dict(branch=branch,week=week,observed=o,factors=f,models={})
            ids=[r['id'] for r in tr]+fxids
            for model in ('A','B','C','HOLD','FIXED70'):
                name=branch+'_'+model; a,cfg=self.config(name)
                if cfg.get('frozen')!=FROZEN: raise ValueError('frozen config mismatch')
                old=prev['models'][model] if prev else {}; u=old.get('u',0); z=raw.get(model)
                if z is not None:
                    u=confirm(z,u,old.get('raw') if consecutive else None); target=.3+.7*u
                else: target=1 if model=='HOLD' else .7
                oid=None if model=='HOLD' and prior else self.signal(name,o,round(target,12),ids,t)
                result['models'][model]=dict(raw=z,u=u,target=target,order=oid)
            self.db.execute('INSERT INTO weekly VALUES(?,?,?,?)',(branch,week,o,canon(result))); return result
    def expire(self,asof):
        t=ts(asof); expired=[]
        with self.tx('expire'):
            for r in self.db.execute('SELECT * FROM orders ORDER BY due').fetchall():
                if self.state(r['id']) not in ('PENDING','BLOCKED'): continue
                _,cfg=self.config(r['account'])
                if datetime.fromisoformat(t)-datetime.fromisoformat(r['due'])>timedelta(hours=float(cfg['max_delay_hours'])):
                    self.event(r['id'],'EXPIRED',t,'missing or late quote; no fill'); expired.append(r['id'])
        return expired
    def settle_session(self,asset,close_at,snapshot,asof):
        c=ts(close_at); t=ts(asof); out={}
        self.expire(t)
        for a in self.db.execute('SELECT id FROM accounts WHERE asset=? ORDER BY id',(asset,)).fetchall():
            name=a[0]
            try:
                orders=self.db.execute('SELECT id FROM orders WHERE account=? AND due=?',(name,c)).fetchall()
                for order in orders: self.execute(order[0],snapshot,t)
                out[name]=self.mark(name,snapshot,t)
            except Exception as exc: out[name]={'error':str(exc)}
        return out
    def report(self,asof):
        t=ts(asof); result={'asof':t,'mode':'paper','accounts':{},'signals':{},'alerts':[]}
        for a in self.db.execute('SELECT * FROM accounts ORDER BY id'):
            rows=self.db.execute('SELECT n.* FROM nav n JOIN snapshots s ON s.id=n.snapshot WHERE n.account=? AND n.close_at<=? AND s.available_at<=? ORDER BY n.close_at',(a['id'],t,t)).fetchall(); peak=float(a['initial']); dd=0
            for r in rows: peak=max(peak,float(r['value'])); dd=min(dd,float(r['value'])/peak-1)
            last=dict(rows[-1]) if rows else None
            if last: last['weight']=1-float(last['cash'])/float(last['value'])
            result['accounts'][a['id']]={'last_nav':last,'return':float(last['value'])/float(a['initial'])-1 if last else None,'max_drawdown':dd if last else None,'orders':[dict(r) for r in self.db.execute('SELECT o.id,o.due,(SELECT state FROM events WHERE order_id=o.id AND at<=? ORDER BY seq DESC LIMIT 1) state FROM orders o WHERE account=? AND EXISTS(SELECT 1 FROM events WHERE order_id=o.id AND at<=?)',(t,a['id'],t))]}
        for b in ASSETS:
            r=self.db.execute('SELECT payload FROM weekly WHERE branch=? AND observed<=? ORDER BY week DESC LIMIT 1',(b,t)).fetchone(); result['signals'][b]=json.loads(r[0]) if r else None
        result['alerts']=[dict(r) for r in self.db.execute('SELECT * FROM alerts WHERE at<=? ORDER BY seq DESC LIMIT 50',(t,))]; return result
