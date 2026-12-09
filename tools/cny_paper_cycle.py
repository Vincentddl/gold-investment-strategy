"""Run isolated CNY paper evidence and control ledgers using the wall clock."""
from __future__ import annotations
import argparse
from contextlib import contextmanager
import os
import sqlite3
import tempfile
from unittest.mock import patch
from contextlib import closing
from datetime import date, datetime, timedelta, time, timezone
from decimal import Decimal
import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
HOME = None  # bound by main() to an isolated operator directory
sys.path.insert(0, str(REPO / 'engine/G7_8'))
import first_week as fw
from availability import known_response, sge_quotes
from cny_pilot import CHINA, ROOT, Pilot, calendar_for_pilot, observe_batch, iso, utc_now
from integration import FROZEN, Integrated, confirm, factors
from core import canon, dec, money

SOURCE = SHADOW = None
CONFIG=dict(lot='100',commission='0.00025',minimum='5',slippage='0.0005',
            buffer='0.03',max_jump='0.15',max_delay_hours=24,branch='CNY',
            frozen=FROZEN,cash_rate='0',mode='PAPER_ONLY_UNIFORM_COST')
NAMES=('B_WEEKLY','B_MONTHLY','FIXED70','FIXED80')


class AlignedLedger(Integrated):
    # G7's individual transactions become nested savepoints only inside
    # an explicit multi-book transaction. A failing account cannot leave
    # the other accounts with a partial fill or an unmatched NAV.
    @contextmanager
    def tx(self, op):
        if not self.db.in_transaction:
            with super().tx(op):
                yield
            return
        self.db.execute('SAVEPOINT aligned_substep')
        try:
            yield
        except BaseException:
            self.db.execute('ROLLBACK TO aligned_substep')
            raise
        finally:
            self.db.execute('RELEASE aligned_substep')


def registered():
    obj=json.loads((HOME/'cycle.json').read_text())
    start,plan,trade=map(date.fromisoformat,(obj['week_start'],obj['plan_day'],obj['trade_day']))
    if start.weekday()!=0 or plan!=start+timedelta(days=5) or trade<=plan:
        raise ValueError('invalid prospective calendar')
    registered_at = datetime.fromisoformat(obj['registered_at'])
    if registered_at.utcoffset() is None or registered_at>utc_now() or registered_at.astimezone(CHINA).date()>=start:
        raise ValueError('cycle must be registered before it starts')
    return start,plan,trade


def take(p, day, asset, here):
    if p.db.execute("SELECT 1 FROM pilot_gate WHERE asset=? AND day=? AND status='READY'",(asset,str(day))).fetchone():
        return {"status":"ALREADY_ADMITTED"}
    fw.capture_once(here,day,asset)
    return observe_batch(p,here,day)[asset]


def import_warmup(p, cutoff, folder):
    """Capture old official values with actual receipt times, never an active-week receipt."""
    response=known_response(folder,'sge_au9999')
    if response is None:
        return []
    now=utc_now()
    appended=[]
    for d,q in sorted(sge_quotes(response).items()):
        if not date(2026,12,8)<=d<cutoff or q.response.received_at.astimezone(CHINA).date()<=d:
            continue
        s=p.calendar.session('SGE',d)
        if not s.close or not s.close<q.response.received_at<=now:
            continue
        if p.db.execute("SELECT 1 FROM snapshots WHERE asset='Au99.99' AND close_at=?",(iso(s.close),)).fetchone():
            continue
        p.engine.snapshot('Au99.99',iso(s.close),iso(q.response.received_at),q.value,
                          'HISTORICAL_WARMUP_ONLY '+q.response.sha256,iso(now))
        p.event('historical_warmup','HISTORICAL_ONLY_NO_FORWARD_RECEIPT',
                dict(day=d,price=q.value,available_at=q.response.received_at,sha256=q.response.sha256))
        appended.append(d)
    return appended


def compare_phase(p, now, run):
    day=now.astimezone(CHINA).date()
    t=iso(now)
    if not SHADOW.exists():
        with tempfile.TemporaryDirectory(dir=SHADOW.parent) as folder:
            setup=Path(folder)/'comparison.db'
            with closing(AlignedLedger(setup)) as eng, eng.tx('create_comparison'):
                eng.version('CNY_FORWARD_COMPARE',CONFIG)
                for name in NAMES:
                    eng.account(name,'CNY_FORWARD_COMPARE','518880',100000,t)
            os.replace(setup,SHADOW)
        return dict(status='COMPARE_INITIALIZED',cash_yield=0,simulated_cash_per_book=100000)
    with closing(AlignedLedger(SHADOW)) as eng:
        if day>p.calendar.last_confirmed:
            return dict(status='HOLD_UNCONFIRMED_CALENDAR',day=day)
        rec={}
        for asset,market in (('Au99.99','SGE'),('518880','SSE')):
            close=p.calendar.session(market,day).close
            if close and now>=close:
                rec[asset]=take(p,day,asset,run/market)
        now=utc_now()
        t=iso(now)
        with eng.tx('copy_verified_evidence'):
            for r in p.db.execute('SELECT asset,close_at FROM calendar'):
                eng.db.execute("INSERT OR IGNORE INTO calendar VALUES(?,?)",tuple(r))
            for r in p.db.execute('SELECT * FROM snapshots WHERE available_at<=?',(t,)):
                eng.put('snapshots','id',tuple(r))
        if day.weekday()==5 and now.astimezone(CHINA).time()>=time(20):
            with eng.tx('uniform_weekly'):
                prior=eng.db.execute("SELECT * FROM weekly WHERE branch='CNY' ORDER BY week DESC LIMIT 1").fetchone()
                if not prior:
                    seed=p.db.execute("SELECT * FROM weekly WHERE branch='CNY' AND week<? ORDER BY week DESC LIMIT 1",(str(day),)).fetchone()
                else:
                    seed=None
                if prior and prior['week']==str(day):
                    return dict(status='COMPARE_PLAN_ALREADY_EXISTS',report=eng.report(t))
                sessions=[p.calendar.session('SGE',day-timedelta(days=i)) for i in range(5,0,-1)]
                active=[s.day for s in sessions if s.close]
                due=p.calendar.next_session('SSE',day)
                if not active or not due or any(not p.db.execute(
                        "SELECT 1 FROM pilot_gate WHERE asset='Au99.99' AND day=? AND status='READY'",
                        (str(d),)).fetchone() for d in active):
                    return dict(status='HOLD_WEEKLY_EVIDENCE_OR_CALENDAR',sessions=active)
                if any(s.status=='unconfirmed' for s in sessions):
                    return dict(status='HOLD_UNCONFIRMED_CALENDAR',day=day)
                try:
                    history=eng.history('Au99.99',t,220)
                except ValueError as exc:
                    return dict(status='HOLD_WARMUP_GAP',reason=str(exc))
                prices=[float(r['price']) for r in history]
                f=factors(prices,prices[-61:])
                previous=prior or seed
                if seed:
                    prev=json.loads(seed['payload'])['models']['B']
                else:
                    prev=json.loads(prior['payload']) if prior else {}
                con=bool(previous and date.fromisoformat(previous['week'])==day-timedelta(days=7))
                raw=f['T']*f['V']
                u=confirm(raw,prev.get('u',0),prev.get('raw') if con else None)
                models={}
                month=due.day.strftime('%Y-%m')
                for name,target in zip(NAMES,(.30+.70*u,.30+.70*u,.70,.80)):
                    _,cfg=eng.config(name)
                    if cfg!=CONFIG:
                        raise ValueError('cost/config changed')
                    planned=True
                    if name=='B_MONTHLY':
                        rows=eng.db.execute("SELECT id FROM orders WHERE account=? AND substr(due,1,7)=?",(name,month))
                        planned=not any(eng.state(r['id']) in {'SETTLED','SKIPPED','PENDING','BLOCKED'} for r in rows)
                    order=eng.signal(name,t,round(target,12),[r['id'] for r in history],t) if planned else None
                    models[name]=dict(target=target,order=order)
                week=dict(u=u,raw=raw,models=models,due=due.day,confirmation_source=previous['week'] if previous else None)
                data=canon(dict(week,due=str(due.day)))
                eng.db.execute('INSERT INTO weekly VALUES(?,?,?,?)',('CNY',str(day),t,data))
            return dict(status='COMPARE_PLAN_READY',plan=week)
        s=p.calendar.session('SSE',day)
        if s.close:
            evidence=p.db.execute("""SELECT e.snapshot FROM pilot_evidence e JOIN pilot_gate g USING(asset,day)
                         WHERE e.asset='518880' AND e.day=? AND g.status='READY'""",(str(day),)).fetchone()
            if not evidence:
                return dict(status='HOLD_OFFICIAL_ETF_QUOTE',evidence=rec)
            close=iso(s.close)
            created=eng.one('SELECT MAX(created) FROM accounts')[0]
            if close < created:
                return dict(status='COMPARE_AWAIT_FIRST_ELIGIBLE_CLOSE',evidence=rec)
            try:
                with eng.tx('aligned four-book settlement'):
                    last=eng.db.execute('SELECT MAX(close_at) FROM nav').fetchone()[0]
                    if last and close < last:
                        raise ValueError('cannot insert a valuation before the latest aligned session')
                    for name in NAMES:
                        if eng.config(name)[1]!=CONFIG:
                            raise ValueError('cost/config changed')
                    mark=eng.settle_session('518880',close,evidence[0],t)
                    if set(mark)!=set(NAMES) or any('error' in row for row in mark.values()):
                        raise ValueError(f'four-book mark incomplete: {mark}')
                    price=dec(eng.one('SELECT price FROM snapshots WHERE id=?',(evidence[0],))[0])
                    for name,row in mark.items():
                        if row['snapshot']!=evidence[0] or dec(row['cash'])<0 or dec(row['units'])%100 or money(dec(row['cash'])+dec(row['units'])*price)!=dec(row['value']):
                            raise ValueError(f'NAV reconciliation failed for {name}')
                        fill=eng.db.execute('SELECT f.* FROM fills f JOIN orders o ON o.id=f.order_id WHERE o.account=? AND o.due=?',(name,close)).fetchone()
                        if fill:
                            prev=eng.db.execute('SELECT cash,units FROM nav WHERE account=? AND close_at<? ORDER BY close_at DESC LIMIT 1',(name,close)).fetchone()
                            prior_cash,prior_units=(map(dec,prev) if prev else (Decimal(100000),Decimal(0)))
                            q,px,fee=map(dec,(fill['qty'],fill['price'],fill['fee']))
                            if (not q or q%100 or px!=price*(1+dec(CONFIG['slippage'])*(1 if q>0 else -1))
                                or fee!=money(max(dec(CONFIG['minimum']),abs(q)*px*dec(CONFIG['commission'])))
                                or prior_cash-money(q*px)-fee!=dec(row['cash']) or prior_units+q!=dec(row['units'])):
                                raise ValueError(f'fill reconciliation failed for {name}')
            except ValueError as exc:
                return dict(status='HOLD_COMPARE_ACCOUNTING',reason=str(exc),evidence=rec)
            summary=eng.report(t)
            for name in NAMES:
                fills=eng.db.execute('SELECT f.qty,f.fee,f.price,s.price AS close FROM fills f JOIN orders o ON o.id=f.order_id JOIN snapshots s ON s.id=f.snapshot WHERE o.account=?',(name,)).fetchall()
                summary['accounts'][name].update(fill_count=len(fills),fee=sum((dec(r['fee']) for r in fills),Decimal(0)),
                    slippage=money(sum((abs(dec(r['qty']))*abs(dec(r['price'])-dec(r['close'])) for r in fills),Decimal(0))))
            summary['coverage']=coverage(eng,created,close)
            return dict(status='COMPARE_PAPER_MARKED',evidence=rec,report=summary)
        return dict(status='NO_COMPARE_SESSION',evidence=rec)


def coverage(eng,created,close):
    expected=[r[0] for r in eng.db.execute(
        "SELECT close_at FROM calendar WHERE asset='518880' AND close_at BETWEEN ? AND ? ORDER BY close_at",
        (created,close))]
    common={r[0] for r in eng.db.execute(
        'SELECT close_at FROM nav GROUP BY close_at HAVING count(*)=4 AND count(DISTINCT snapshot)=1')}
    return dict(expected=len(expected),aligned=sum(c in common for c in expected),
                unmarked=[c for c in expected if c not in common])


def month_report(db, month, now):
    first=date.fromisoformat(month+'-01')
    if first.strftime('%Y-%m')!=month:
        raise ValueError('use YYYY-MM')
    end=(first.replace(day=28)+timedelta(days=4)).replace(day=1)
    start_at=iso(datetime.combine(first,time.min,CHINA))
    end_at=iso(datetime.combine(end,time.min,CHINA))
    created=db.execute('SELECT MAX(created) FROM accounts').fetchone()[0]
    if not created:
        raise ValueError('comparison is not initialized')
    asof=iso(now)
    closes=[r[0] for r in db.execute(
        "SELECT close_at FROM calendar WHERE asset='518880' AND close_at>=? AND close_at<? AND close_at<=? ORDER BY close_at",
        (max(start_at,created),end_at,asof))]
    aligned=[r[0] for r in db.execute(
        'SELECT close_at FROM nav WHERE close_at>=? AND close_at<? AND close_at<=? GROUP BY close_at '
        'HAVING count(*)=4 AND count(DISTINCT snapshot)=1 ORDER BY close_at',(start_at,end_at,asof))]
    # An empty report is never labeled a completed month.
    out=dict(month=month,as_of=asof,closed=now.astimezone(CHINA).date()>=end,
             began_in_month=start_at<=created<end_at,expected=len(closes),aligned=len(aligned),
             missing=[c for c in closes if c not in aligned],books={})
    if not aligned:
        return out
    for name in NAMES:
        prior=db.execute('SELECT value FROM nav WHERE account=? AND close_at<? ORDER BY close_at DESC LIMIT 1',
                         (name,start_at)).fetchone()
        baseline=dec(prior[0]) if prior else Decimal(100000)
        rows=db.execute('SELECT * FROM nav WHERE account=? AND close_at BETWEEN ? AND ? ORDER BY close_at',
                        (name,aligned[0],aligned[-1])).fetchall()
        peak=baseline
        dd=Decimal(0)
        exp=notional=fee=slip=Decimal(0)
        fills=0
        for r in rows:
            if r['close_at'] not in aligned:
                continue
            value=dec(r['value'])
            peak=max(peak,value)
            dd=min(dd,value/peak-1)
            exp+=1-dec(r['cash'])/value
            fill=db.execute('SELECT f.qty,f.price,f.fee,s.price AS close FROM fills f JOIN snapshots s ON s.id=f.snapshot '
               'JOIN orders o ON o.id=f.order_id WHERE o.account=? AND o.due=?',(name,r['close_at'])).fetchone()
            if fill:
                size=abs(dec(fill['qty']))
                notional+=size*dec(fill['price'])
                fee+=dec(fill['fee'])
                slip+=size*abs(dec(fill['price'])-dec(fill['close']))
                fills+=1
        last=dec(rows[-1]['value'])
        out['books'][name]=dict(start_nav=baseline,end_nav=last,net_return=last/baseline-1,
            marked_drawdown=dd,average_exposure=exp/len(aligned),fill_count=fills,
            turnover_on_start_nav=notional/baseline,fee=fee,slippage=money(slip))
    return out


def run():
    start,plan,trade=registered()
    now=utc_now()
    day=now.astimezone(CHINA).date()
    fw.WARM_DAYS=tuple(start+timedelta(days=i) for i in range(5))
    fw.PLAN_DAY=plan
    fw.TRADE_DAY=trade
    fw.OUTPUT=HOME/'first_cycle'/str(start)
    complete=any(json.loads(f.read_text())['status']=='FIRST_WEEK_PASS' for f in fw.OUTPUT.glob('*/result.json'))
    audit=HOME/'cycles'/now.strftime('%Y%m%dT%H%M%S%fZ')
    if complete or day<start:
        audit.mkdir(parents=True)
        with closing(Pilot(SOURCE,calendar_for_pilot())) as p:
            if p.mode!='FORWARD_OBSERVATION_ONLY':
                raise ValueError('not real-input paper')
            if complete:
                result=compare_phase(p,now,audit)
            elif day<start:
                # Pre-cycle captures remain same-day evidence when timely, but are not counted
                # among the pre-registered week's required five evidence receipts.
                if p.calendar.session('SGE',day).close and now>=p.calendar.session('SGE',day).close:
                    q=take(p,day,'Au99.99',audit/'sge')
                    result=dict(status='PRE_CYCLE_CAPTURE',quote=q)
                else:
                    result=dict(status='AWAIT_PRE_CYCLE_CLOSE')
            else:
                result=None
            if result is not None:
                result['checked_at']=utc_now()
                fw.save_json(audit/'result.json',result)
                print(json.dumps(dict(status=result['status'],report=str(audit/'result.json')),ensure_ascii=False))
                return
    # Reuse first-week acceptance unchanged with a strictly local ledger path.
    # The patched function is scoped to this single synchronous call.
    with patch.object(fw,'legal_path',lambda *_: SOURCE):
        fw.execute()


def main():
    global HOME,SOURCE,SHADOW
    arg=argparse.ArgumentParser(description=__doc__)
    arg.add_argument('--workdir',required=True,type=Path,help='isolated candidate directory')
    arg.add_argument('--seed',type=Path,help='one-time verified G7.8 isolated forward DB')
    arg.add_argument('--warmup-only',type=Path)
    arg.add_argument('--month',help='read-only aligned monthly report, YYYY-MM')
    a=arg.parse_args()
    HOME=a.workdir.resolve()
    if HOME==REPO or REPO in HOME.parents or HOME in REPO.parents:
        arg.error('use a separate directory outside the checkout and its parents')
    HOME.mkdir(parents=True,exist_ok=True)
    SOURCE=HOME/'candidate_pilot.db'
    SHADOW=HOME/'comparison.db'
    if SOURCE.is_symlink() or SHADOW.is_symlink():
        arg.error('ledger paths may not be symlinks')
    if a.month:
        if a.seed or a.warmup_only:
            arg.error('--month cannot be combined with --seed or --warmup-only')
        with closing(sqlite3.connect(SHADOW.as_uri()+'?mode=ro',uri=True)) as db:
            db.row_factory=sqlite3.Row
            print(json.dumps(month_report(db,a.month,utc_now()),ensure_ascii=False,indent=2,default=str))
        return
    lock=HOME/'operation.running'
    try:
        lock.mkdir()
    except FileExistsError:
        arg.error('another run is active; remove a stale lock only after checking')
    try:
        registered()
        if a.seed:
            if SOURCE.exists():
                arg.error('the candidate pilot already exists; seed does not overwrite')
            with tempfile.TemporaryDirectory(dir=HOME) as temp:
                tmp=Path(temp)/'pilot.db'
                src=a.seed.resolve()
                if src==ROOT/'state/cny_forward_trial.db':
                    arg.error('seed only from a separate verified forward backup')
                wal=src.with_name(src.name+'-wal')
                if not src.is_file() or (wal.exists() and wal.stat().st_size):
                    arg.error('seed must be a standalone backup, not a live database with a WAL')
                with closing(sqlite3.connect(src.as_uri()+'?mode=ro&immutable=1',uri=True)) as original, closing(sqlite3.connect(tmp)) as target:
                    original.backup(target)
                with closing(Pilot(tmp,calendar_for_pilot())) as p:
                    if p.mode!='FORWARD_OBSERVATION_ONLY' or p.db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                        raise ValueError('seed must be a verified real-input paper ledger')
                    if any(p.db.execute(f'SELECT 1 FROM {t} LIMIT 1').fetchone() for t in ('orders','fills','nav','weekly')):
                        raise ValueError('seed must precede the first paper cycle')
                os.replace(tmp,SOURCE)
        if not SOURCE.is_file() or SOURCE.stat().st_nlink!=1 or (SHADOW.exists() and SHADOW.stat().st_nlink!=1):
            arg.error('independent local ledgers required; use --seed first')
        with closing(sqlite3.connect(SOURCE.as_uri()+'?mode=ro',uri=True)) as db:
            mode=db.execute('SELECT mode FROM pilot_identity').fetchone()
            if not mode or mode[0]!='FORWARD_OBSERVATION_ONLY':
                arg.error('candidate requires a real-input paper ledger')
        if a.warmup_only:
            start,_,_=registered()
            with closing(Pilot(SOURCE,calendar_for_pilot())) as p:
                print('Imported history, not prior-day receipt:',import_warmup(p,start,a.warmup_only))
        else:
            run()
    finally:
        lock.rmdir()


if __name__=='__main__':
    main()
