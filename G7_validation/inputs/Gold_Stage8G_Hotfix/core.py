"""Offline paper execution core. Inputs are explicit, never fetched or traded live."""
import sqlite3, json, hashlib, math
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
D=Decimal

def dec(v):
    x=D(str(v))
    if not x.is_finite(): raise ValueError('nonfinite number')
    return x

def ts(v):
    x=datetime.fromisoformat(v.replace('Z','+00:00'))
    if x.tzinfo is None: raise ValueError('timezone required')
    return x.astimezone(timezone.utc).isoformat(timespec='microseconds')

def now(): return ts(datetime.now(timezone.utc).isoformat())
def canon(x): return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def digest(x): return hashlib.sha256(canon(x).encode()).hexdigest()
def money(x): return x.quantize(D('.01'),rounding=ROUND_HALF_UP)
SCHEMA='''
CREATE TABLE IF NOT EXISTS versions(id TEXT PRIMARY KEY, config TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY, version TEXT NOT NULL REFERENCES versions(id), asset TEXT NOT NULL, initial TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS calendar(asset TEXT, close_at TEXT, PRIMARY KEY(asset,close_at));
CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY, asset TEXT NOT NULL, close_at TEXT NOT NULL, available_at TEXT NOT NULL, price TEXT NOT NULL, source TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS signals(id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(id), observed TEXT NOT NULL, target TEXT NOT NULL, evidence TEXT NOT NULL, UNIQUE(account,observed));
CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, signal TEXT NOT NULL UNIQUE REFERENCES signals(id), account TEXT NOT NULL REFERENCES accounts(id), due TEXT NOT NULL, UNIQUE(account,due));
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT REFERENCES orders(id), state TEXT NOT NULL, at TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fills(order_id TEXT PRIMARY KEY REFERENCES orders(id), snapshot TEXT NOT NULL REFERENCES snapshots(id), qty TEXT NOT NULL, price TEXT NOT NULL, fee TEXT NOT NULL, cash_after TEXT NOT NULL, units_after TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS positions(account TEXT PRIMARY KEY REFERENCES accounts(id), cash TEXT NOT NULL, units TEXT NOT NULL, last_close TEXT);
CREATE TABLE IF NOT EXISTS nav(account TEXT REFERENCES accounts(id), close_at TEXT, snapshot TEXT REFERENCES snapshots(id), cash TEXT, units TEXT, value TEXT, PRIMARY KEY(account,close_at));
CREATE TABLE IF NOT EXISTS alerts(seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, operation TEXT, detail TEXT);
'''
IMMUTABLE=('versions','accounts','calendar','snapshots','signals','orders','events','fills','nav','alerts')
class Engine:
    def __init__(self,path):
        self.db=sqlite3.connect(path,timeout=15,isolation_level=None)
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON'); self.db.execute('PRAGMA journal_mode=WAL'); self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript(SCHEMA)
        for table in IMMUTABLE:
            for op in ('UPDATE','DELETE'):
                self.db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{op}_{table} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'immutable record'); END")
    def close(self): self.db.close()
    @contextmanager
    def tx(self,op):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.execute('COMMIT')
        except Exception as e:
            self.db.execute('ROLLBACK')
            self.db.execute('INSERT INTO alerts(at,operation,detail) VALUES(?,?,?)',(now(),op,str(e)))
            raise
    def one(self,q,args=()):
        r=self.db.execute(q,args).fetchone()
        if r is None: raise ValueError('record not found')
        return r
    def put(self,table,key,values):
        old=self.db.execute(f'SELECT * FROM {table} WHERE {key}=?',(values[0],)).fetchone()
        if old:
            if tuple(old)!=tuple(values): raise ValueError('immutable identity conflict: '+table)
            return False
        self.db.execute(f'INSERT INTO {table} VALUES({",".join("?" for _ in values)})',values); return True
    def version(self,id,config):
        for k in ('lot','commission','minimum','slippage','buffer','max_jump','max_delay_hours'):
            if k not in config: raise ValueError('missing config '+k)
        if dec(config['lot'])<=0 or any(not 0<=dec(config[k])<1 for k in ('commission','slippage','buffer','max_jump')) or dec(config['minimum'])<0 or dec(config['max_delay_hours'])<=0: raise ValueError('bad config')
        with self.tx('version'): self.put('versions','id',(id,canon(config),digest(config)))
    def account(self,id,version,asset,capital,created):
        capital=money(dec(capital)); created=ts(created)
        if capital<=0: raise ValueError('capital must be positive')
        with self.tx('account'):
            if self.put('accounts','id',(id,version,asset,str(capital),created)):
                self.db.execute('INSERT INTO positions VALUES(?,?,?,NULL)',(id,str(capital),'0'))
    def calendar(self,asset,closes):
        with self.tx('calendar'):
            for c in closes: self.db.execute('INSERT OR IGNORE INTO calendar VALUES(?,?)',(asset,ts(c)))
    def snapshot(self,asset,close_at,available_at,price,source,asof):
        c,a,t=map(ts,(close_at,available_at,asof)); p=dec(price)
        with self.tx('snapshot'):
            if not c<=a<=t or p<=0 or not source.strip(): raise ValueError('invalid/unavailable quote')
            self.one('SELECT * FROM calendar WHERE asset=? AND close_at=?',(asset,c))
            payload={'asset':asset,'close_at':c,'available_at':a,'price':str(p),'source':source}; id=digest(payload)
            self.put('snapshots','id',(id,asset,c,a,str(p),source,canon(payload))); return id
    def config(self,account):
        a=self.one('SELECT * FROM accounts WHERE id=?',(account,)); v=self.one('SELECT * FROM versions WHERE id=?',(a['version'],)); cfg=json.loads(v['config'])
        if digest(cfg)!=v['hash']: raise ValueError('config hash mismatch')
        return a,cfg
    def signal(self,account,observed,target,evidence,asof):
        o,t=map(ts,(observed,asof)); w=dec(target)
        with self.tx('signal'):
            a,cfg=self.config(account)
            if not a['created']<=o<=t or not 0<=w<=1 or not evidence: raise ValueError('invalid signal')
            # Evidence references archived quotes; upstream factor availability remains external.
            for sid in evidence:
                s=self.one('SELECT * FROM snapshots WHERE id=?',(sid,))
                if s['available_at']>o: raise ValueError('future evidence')
            payload=[account,o,str(w),sorted(set(evidence))]; sid=digest(payload)
            self.put('signals','id',(sid,account,o,str(w),canon(payload[-1])))
            due=self.one('SELECT close_at FROM calendar WHERE asset=? AND close_at>? ORDER BY close_at LIMIT 1',(a['asset'],o))[0]
            oid=digest([sid,due]); old=self.db.execute('SELECT id FROM orders WHERE id=?',(oid,)).fetchone()
            if not old:
                if due<=t: raise ValueError('cannot create historical order after execution time')
                self.put('orders','id',(oid,sid,account,due)); self.event(oid,'PENDING',t,'created')
            return oid
    def event(self,oid,state,at,detail): self.db.execute('INSERT INTO events(order_id,state,at,detail) VALUES(?,?,?,?)',(oid,state,at,detail))
    def state(self,oid): return self.one('SELECT state FROM events WHERE order_id=? ORDER BY seq DESC LIMIT 1',(oid,))[0]
    def execute(self,oid,snapshot,asof,fail=False):
        t=ts(asof)
        with self.tx('execute'):
            order=self.one('SELECT * FROM orders WHERE id=?',(oid,)); state=self.state(oid)
            if state=='SETTLED': return dict(self.one('SELECT * FROM fills WHERE order_id=?',(oid,)))
            if state in ('SKIPPED','EXPIRED'): return {'state':state}
            a,cfg=self.config(order['account']); s=self.one('SELECT * FROM snapshots WHERE id=?',(snapshot,)); pos=self.one('SELECT * FROM positions WHERE account=?',(a['id'],)); due=order['due']
            if t<due or s['available_at']>t or s['close_at']!=due or s['asset']!=a['asset']: raise ValueError('wrong session or unavailable quote')
            if (datetime.fromisoformat(t)-datetime.fromisoformat(due)).total_seconds()>float(cfg['max_delay_hours'])*3600:
                self.event(oid,'EXPIRED',t,'execution window elapsed'); return {'state':'EXPIRED'}
            if pos['last_close'] and due<=pos['last_close']: raise ValueError('out of sequence or already marked')
            earlier=self.db.execute("SELECT o.id FROM orders o WHERE o.account=? AND o.due<? AND (SELECT state FROM events WHERE order_id=o.id ORDER BY seq DESC LIMIT 1) NOT IN ('SETTLED','SKIPPED','EXPIRED')",(a['id'],due)).fetchone()
            if earlier: raise ValueError('earlier unresolved order')
            p=dec(s['price']); prev=self.db.execute('SELECT price FROM snapshots WHERE asset=? AND close_at<? AND available_at<=? ORDER BY close_at DESC,available_at DESC LIMIT 1',(a['asset'],due,t)).fetchone()
            if prev and abs(p/dec(prev[0])-1)>dec(cfg['max_jump']):
                self.event(oid,'BLOCKED',t,'abnormal price jump'); self.db.execute('INSERT INTO alerts(at,operation,detail) VALUES(?,?,?)',(t,'execute','abnormal price jump '+oid)); return {'state':'BLOCKED'}
            cash,units=dec(pos['cash']),dec(pos['units']); nav=cash+units*p; w=dec(self.one('SELECT target FROM signals WHERE id=?',(order['signal'],))[0]); lot=dec(cfg['lot']); rate=dec(cfg['commission']); minimum=dec(cfg['minimum']); slip=dec(cfg['slippage'])
            if abs(w-units*p/nav)<dec(cfg['buffer']): q=D(0)
            else: q=(w*nav/p/lot).to_integral_value(rounding=ROUND_DOWN)*lot-units
            fill=p*(1+slip if q>0 else 1-slip)
            if q>0:
                cap=min(cash/(fill*(1+rate)),max(D(0),cash-minimum)/fill)
                q=min(q,(cap/lot).to_integral_value(rounding=ROUND_DOWN)*lot)
            fee=money(max(minimum,abs(q)*fill*rate)) if q else D(0)
            debit=money(q*fill)+fee
            if q and (cash-debit<0 or units+q<0): raise ValueError('insufficient funds')
            if not q:
                self.event(oid,'SKIPPED',t,'buffer or lot constraint'); return {'state':'SKIPPED'}
            cash-=debit; units+=q
            self.event(oid,'VALIDATED',t,'checks passed')
            self.db.execute('INSERT INTO fills VALUES(?,?,?,?,?,?,?,?)',(oid,snapshot,str(q),str(fill),str(fee),str(cash),str(units),t))
            if fail: raise RuntimeError('injected failure')
            self.db.execute('UPDATE positions SET cash=?,units=?,last_close=? WHERE account=?',(str(cash),str(units),due,a['id']))
            self.event(oid,'SETTLED',t,'atomic fill and position update')
            return dict(self.one('SELECT * FROM fills WHERE order_id=?',(oid,)))
    def mark(self,account,snapshot,asof):
        t=ts(asof)
        with self.tx('mark'):
            a,_=self.config(account); s=self.one('SELECT * FROM snapshots WHERE id=?',(snapshot,)); p=self.one('SELECT * FROM positions WHERE account=?',(account,)); c=s['close_at']
            existing=self.db.execute('SELECT * FROM nav WHERE account=? AND close_at=?',(account,c)).fetchone()
            if existing:
                if existing['snapshot']!=snapshot: raise ValueError('immutable valuation conflict')
                return dict(existing)
            if s['asset']!=a['asset'] or s['available_at']>t or c<a['created'] or (p['last_close'] and c<p['last_close']): raise ValueError('invalid valuation sequence')
            pending=self.db.execute("SELECT o.id FROM orders o WHERE o.account=? AND o.due<=? AND (SELECT state FROM events WHERE order_id=o.id ORDER BY seq DESC LIMIT 1) NOT IN ('SETTLED','SKIPPED','EXPIRED')",(account,c)).fetchone()
            if pending: raise ValueError('unresolved order before mark')
            value=money(dec(p['cash'])+dec(p['units'])*dec(s['price']))
            self.db.execute('INSERT INTO nav VALUES(?,?,?,?,?,?)',(account,c,snapshot,p['cash'],p['units'],str(value)))
            self.db.execute('UPDATE positions SET last_close=? WHERE account=?',(c,account)); return dict(self.one('SELECT * FROM nav WHERE account=? AND close_at=?',(account,c)))
    def backup(self,path):
        dest=sqlite3.connect(path)
        try: self.db.backup(dest)
        finally: dest.close()
