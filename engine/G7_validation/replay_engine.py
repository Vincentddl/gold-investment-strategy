"""Historical-only accounting adapters. Never open a forward database."""
import sys
from pathlib import Path
from decimal import Decimal as D, ROUND_DOWN, ROUND_HALF_UP
import json

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'inputs' / 'Gold_Stage8G_Hotfix'))
from integration import Integrated
from core import ts, dec, money


class ResearchReplay(Integrated):
    """Preserve the vendor engine; add explicit research profiles and cash events."""
    def __init__(self, path):
        super().__init__(path)
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS replay_meta(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE IF NOT EXISTS cash_events(account TEXT,close_at TEXT,interest TEXT,
          PRIMARY KEY(account,close_at));
        CREATE INDEX IF NOT EXISTS snapshot_history ON snapshots(asset,close_at,available_at);
        CREATE INDEX IF NOT EXISTS snapshot_availability ON snapshots(asset,available_at,close_at);
        CREATE INDEX IF NOT EXISTS account_orders ON orders(account,due);
        CREATE INDEX IF NOT EXISTS event_order ON events(order_id,seq);
        ''')

    def setup_profile(self, account, asset, profile, created, capital=100000):
        integer = profile.startswith('F_')
        cfg = dict(lot='100' if integer else '0.00000001',
                   commission='0.00025' if integer else '0.001',
                   minimum='5' if integer else '0', slippage='0.0005' if integer else '0',
                   buffer='0.03' if integer else '0', max_jump='0.15', max_delay_hours=24,
                   research_profile=profile, cash_rate=0.02 if profile=='F_2' else 0.0)
        self.version('RESEARCH_'+profile, cfg)
        self.account(account, 'RESEARCH_'+profile, asset, capital, created)

    def accrue(self, account, close_at):
        """Explicit assumed trading-session rate, BEFORE the session's fill."""
        close_at=ts(close_at)
        with self.tx('historical interest'):
            if self.db.execute('SELECT 1 FROM cash_events WHERE account=? AND close_at=?',
                               (account,close_at)).fetchone(): return
            _,cfg=self.config(account)
            pos=self.one('SELECT * FROM positions WHERE account=?',(account,))
            rate=D(str((1+cfg.get('cash_rate',0))**(1/252)-1))
            interest=money(dec(pos['cash'])*rate)
            self.db.execute('INSERT INTO cash_events VALUES(?,?,?)',(account,close_at,str(interest)))
            self.db.execute('UPDATE positions SET cash=? WHERE account=?',
                            (str(dec(pos['cash'])+interest),account))

    def execute(self, oid, snapshot, asof, fail=False):
        order=self.one('SELECT * FROM orders WHERE id=?',(oid,))
        _,cfg=self.config(order['account'])
        if cfg.get('research_profile') != 'CONTINUOUS_EXACT':
            return super().execute(oid,snapshot,asof,fail)
        # E1 reference uses binary64 continuous units and a post-fee weight equation.
        # No cent/lot quantization is used in this explicitly separate profile.
        t=ts(asof)
        with self.tx('research exact fill'):
            if self.state(oid)=='SETTLED': return dict(self.one('SELECT * FROM fills WHERE order_id=?',(oid,)))
            s=self.one('SELECT * FROM snapshots WHERE id=?',(snapshot,))
            a=self.one('SELECT * FROM accounts WHERE id=?',(order['account'],))
            if s['asset']!=a['asset'] or s['close_at']!=order['due'] or not s['available_at']<=t or t!=order['due']:
                raise ValueError('wrong historical session or future evidence')
            pos=self.one('SELECT * FROM positions WHERE account=?',(a['id'],))
            if pos['last_close'] and pos['last_close']>=t: raise ValueError('out of sequence')
            cash,units,p=map(float,(pos['cash'],pos['units'],s['price']))
            w=float(self.one('SELECT target FROM signals WHERE id=?',(order['signal'],))[0])
            h=units*p; wealth=cash+h; c=float(cfg['commission'])
            desired=(w*(wealth+c*h)/(1+w*c) if w*wealth>=h else w*(wealth-c*h)/(1-w*c))
            trade=desired-h; fee=c*abs(trade); q=desired/p-units
            cash-=trade+fee; units=desired/p
            if cash < -1e-7 or units < -1e-9: raise ValueError('negative exact balance')
            self.event(oid,'VALIDATED',t,'historical continuous exact profile')
            self.db.execute('INSERT INTO fills VALUES(?,?,?,?,?,?,?,?)',
                (oid,snapshot,repr(q),repr(p),repr(fee),repr(cash),repr(units),t))
            if fail: raise RuntimeError('injected failure')
            self.db.execute('UPDATE positions SET cash=?,units=?,last_close=? WHERE account=?',
                            (repr(cash),repr(units),t,a['id']))
            self.event(oid,'SETTLED',t,'historical exact fill')
            return dict(self.one('SELECT * FROM fills WHERE order_id=?',(oid,)))

    def mark(self, account, snapshot, asof):
        _,cfg=self.config(account)
        if cfg.get('research_profile')!='CONTINUOUS_EXACT': return super().mark(account,snapshot,asof)
        with self.tx('research exact mark'):
            s=self.one('SELECT * FROM snapshots WHERE id=?',(snapshot,))
            old=self.db.execute('SELECT * FROM nav WHERE account=? AND close_at=?',(account,s['close_at'])).fetchone()
            if old:
                if old['snapshot']!=snapshot: raise ValueError('valuation conflict')
                return dict(old)
            a,_=self.config(account)
            if s['asset']!=a['asset'] or s['available_at']>ts(asof): raise ValueError('wrong mark evidence')
            pending=self.db.execute("SELECT 1 FROM orders o WHERE account=? AND due<=? AND (SELECT state FROM events WHERE order_id=o.id ORDER BY seq DESC LIMIT 1) NOT IN ('SETTLED','SKIPPED','EXPIRED')",(account,s['close_at'])).fetchone()
            if pending: raise ValueError('pending mark')
            pos=self.one('SELECT * FROM positions WHERE account=?',(account,))
            nav=float(pos['cash'])+float(pos['units'])*float(s['price'])
            self.db.execute('INSERT INTO nav VALUES(?,?,?,?,?,?)',(account,s['close_at'],snapshot,pos['cash'],pos['units'],repr(nav)))
            self.db.execute('UPDATE positions SET last_close=? WHERE account=?',(s['close_at'],account))
            return dict(self.one('SELECT * FROM nav WHERE account=? AND close_at=?',(account,s['close_at'])))


def integer_reference(price, target, annual_rate=0, capital=100000):
    """Independent scalar reconstruction, NOT the missing original F engine.

    Decimals, cents half-up; desired total units floored to 100; affordability
    checked lot by lot. The common convention is shared, not vendor code calls.
    """
    import pandas as pd
    cash=D(str(capital)); units=D(0); rows=[]
    rate=D(str((1+annual_rate)**(1/252)-1))
    for date,p0 in price.items():
        p=D(str(p0)); interest=(cash*rate).quantize(D('.01'),rounding=ROUND_HALF_UP)
        cash+=interest; wealth=cash+units*p; w0=target.loc[date]
        q=D(0);fee=D(0); fill=p; state='NO_ORDER'
        if pd.notna(w0):
            w=D(str(w0)); state='SKIPPED'
            if abs(w-units*p/wealth)>=D('.03'):
                desired=(w*wealth/p/D(100)).to_integral_value(rounding=ROUND_DOWN)*100
                q=desired-units;fill=p*(D('1.0005') if q>0 else D('.9995'))
                # Different affordability implementation from core.execute.
                while q>0:
                    f=max(D(5),q*fill*D('.00025')).quantize(D('.01'),rounding=ROUND_HALF_UP)
                    if (q*fill).quantize(D('.01'),rounding=ROUND_HALF_UP)+f<=cash: break
                    q-=100
                if q:
                    fee=max(D(5),abs(q)*fill*D('.00025')).quantize(D('.01'),rounding=ROUND_HALF_UP)
                    cash-=(q*fill).quantize(D('.01'),rounding=ROUND_HALF_UP)+fee
                    units+=q;state='SETTLED'
        nav=(cash+units*p).quantize(D('.01'),rounding=ROUND_HALF_UP)
        rows.append(dict(date=date,nav=float(nav),cash=float(cash),units=float(units),
                         fee=float(fee),qty=float(q),fill_price=float(fill) if q else 0,
                         interest=float(interest),target=w0,state=state))
    return pd.DataFrame(rows).set_index('date')
