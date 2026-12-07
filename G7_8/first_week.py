"""Execute the bounded first CNY shadow week from the real local market clock."""
from __future__ import annotations

import argparse
from datetime import date, datetime, time
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from urllib.parse import urlencode

from cny_pilot import (CHINA, PROTECTED, ROOT, Pilot, calendar_for_pilot, legal_path,
                       observe_batch, utc_now)
from core import dec, money
from capture_evidence import captures, quote_targets

WARM_DAYS = tuple(date(2026,12,d) for d in range(7,12))
PLAN_DAY = date(2026,12,12)
TRADE_DAY = date(2026,12,14)
PLAN_AT = time(20,0)
OUTPUT = ROOT/"outputs/first_actual_week"


def action_at(at: datetime) -> str:
    if at.utcoffset() is None:
        raise ValueError("real clock must have a timezone")
    local = at.astimezone(CHINA)
    day = local.date()
    if day in WARM_DAYS:
        return "collect" if local.time() >= time(15,30) else "await_sge_close"
    if day == PLAN_DAY:
        return "plan" if local.time() >= PLAN_AT else "await_weekly_window"
    if day == TRADE_DAY:
        return "settle" if local.time() >= time(15) else "await_etf_close"
    if day > TRADE_DAY:
        return "past_window"
    return "outside_window"


def get_gates(pilot):
    rows={r["day"]:r for r in pilot.db.execute("""SELECT g.day,g.status,g.checked_at,e.snapshot,s.price,
            s.available_at,e.gate_receipt FROM pilot_gate g LEFT JOIN pilot_evidence e USING(asset,day)
            LEFT JOIN snapshots s ON e.snapshot=s.id WHERE g.asset='Au99.99'""")}
    return [dict(rows[str(d)]) if str(d) in rows else
            dict(day=str(d),status="NOT_OBSERVED") for d in WARM_DAYS]


def week_order_rows(pilot):
    return pilot.db.execute("""SELECT o.id,o.account,o.due,s.observed,s.target,a.initial,
        (SELECT state FROM events WHERE order_id=o.id ORDER BY seq DESC LIMIT 1) AS state
        FROM orders o JOIN signals s ON s.id=o.signal JOIN accounts a ON a.id=o.account
        ORDER BY o.account""").fetchall()


def reconcile_first_settlement(pilot):
    """Compare all first-week paper orders and positions with G56 accounting."""
    orders=week_order_rows(pilot)
    checks=[]
    prior=pilot.db.execute("SELECT bootstrap_at FROM pilot_identity").fetchone()[0]
    if len(orders)!=5:
        return dict(passed=False,reason="expected first five-account plan",rows=[])
    for order in orders:
        fill=pilot.db.execute("""SELECT f.*,s.price AS close_price,s.asset,s.close_at,s.available_at
                FROM fills f JOIN snapshots s ON s.id=f.snapshot WHERE order_id=?""",
                              (order["id"],)).fetchone()
        nav=pilot.db.execute("""SELECT n.*,s.price AS close_price,s.available_at
                    FROM nav n JOIN snapshots s ON s.id=n.snapshot
                    WHERE n.account=? AND n.close_at=?""",(order["account"],order["due"])).fetchone()
        local_due=datetime.fromisoformat(order["due"]).astimezone(CHINA).date()
        date_ok=(local_due==TRADE_DAY and prior<=order["observed"]<order["due"]
                 and datetime.fromisoformat(order["observed"]).astimezone(CHINA).date()==PLAN_DAY)
        row=dict(account=order["account"],order=order["id"],state=order["state"],date_ok=date_ok)
        if nav is None or order["state"] not in {"SETTLED","SKIPPED"}:
            row.update(passed=False,reason="pending, expired, or missing due-session NAV")
        elif order["state"]=="SKIPPED":
            passed=bool(fill is None and date_ok and dec(nav["units"])==0
                        and dec(nav["cash"])==dec(order["initial"]))
            row.update(passed=passed,qty=0,fee=0,nav=nav["value"])
        elif fill is None:
            row.update(passed=False,reason="settled order without fill")
        else:
            q,execution,fee,total_cash,units,close=map(dec,(fill["qty"],fill["price"],fill["fee"],
                fill["cash_after"],fill["units_after"],fill["close_price"]))
            passed=(date_ok and fill["asset"]=="518880" and fill["close_at"]==order["due"]
                    and order["due"]<=fill["available_at"]<=fill["at"]
                    and q>0 and q%100==0 and q==units and total_cash>=0
                    and execution==close*Decimal("1.0005")
                    and fee==money(max(Decimal(5),q*execution*Decimal(".00025")))
                    and total_cash==dec(order["initial"])-money(q*execution)-fee
                    and money(total_cash+units*close)==dec(nav["value"])
                    and dec(nav["cash"])==total_cash and dec(nav["units"])==units
                    and nav["snapshot"]==fill["snapshot"])
            row.update(passed=bool(passed),qty=str(q),fee=str(fee),cash=str(total_cash),
                       units=str(units),nav=nav["value"],quote_available_at=fill["available_at"])
        checks.append(row)
    return dict(passed=all(r["passed"] for r in checks) and
                any(r["state"]=="SETTLED" for r in checks),rows=checks)


def save_json(path,value):
    with path.open("x",encoding="utf-8") as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2,default=str)
        stream.write("\n")


def capture_once(folder,day,asset):
    if asset=="Au99.99":
        url="https://www.sge.com.cn/sjzx/quotation_daily_new?"+urlencode(
            {"inst_ids":"Au99.99","start_date":str(day),"end_date":str(day)})
        targets={"sge_au9999":url}
    else:
        targets={name:url for name,url in quote_targets(str(day)).items()
                 if name in {"sse_518880","tencent_518880","sina_518880"}}
    captures(folder,targets)


def protected_digest():
    return hashlib.sha256(PROTECTED.read_bytes()).hexdigest() if PROTECTED.is_file() else None


def execute():
    for completed in sorted(OUTPUT.glob("*/result.json")):
        if json.loads(completed.read_text(encoding="utf-8"))["status"]=="FIRST_WEEK_PASS":
            print(json.dumps(dict(status="ALREADY_PASSED",report=str(completed)),ensure_ascii=False))
            return
    now=utc_now()
    day=now.astimezone(CHINA).date()
    step=action_at(now)
    run=OUTPUT/now.strftime("%Y%m%dT%H%M%S%fZ")
    run.mkdir(parents=True,exist_ok=False)
    before=protected_digest()
    pilot=Pilot(legal_path(ROOT/"state","cny_forward_trial"),calendar_for_pilot())
    try:
        initial=get_gates(pilot)
        ready=all(x["status"]=="READY" for x in initial)
        result=dict(step=step,actual_start=now,local_date=day)
        if step=="collect":
            item=next(r for r in initial if r["day"]==str(day))
            if item["status"]=="READY":
                result["status"]="ALREADY_COLLECTED"
            else:
                folder=run/"capture"
                capture_once(folder,day,"Au99.99")
                observed=observe_batch(pilot,folder,day)
                result.update(status=observed["Au99.99"]["status"],observation=observed["Au99.99"])
        elif step=="plan":
            if not ready:
                result["status"]="HOLD_MISSING_WEEKLY_EVIDENCE"
            else:
                result["plan"]=pilot.decide()
                result["status"]=result["plan"]["status"]
        elif step=="settle":
            if not ready or len(week_order_rows(pilot))!=5:
                result["status"]="HOLD_NO_FIRST_WEEK_PAPER_PLAN"
            else:
                checks=reconcile_first_settlement(pilot)
                if not checks["passed"]:
                    folder=run/"capture"
                    capture_once(folder,day,"518880")
                    result["observation"]=observe_batch(pilot,folder,day)["518880"]
                    result["settlement"]=pilot.settle(day)
                    checks=reconcile_first_settlement(pilot)
                result["ledger_checks"]=checks
                if checks["passed"]:
                    counts_before=pilot.report()["counts"]
                    retry=pilot.settle(day)
                    counts_after=pilot.report()["counts"]
                    result["idempotent_repeat"]=(retry["status"]=="PAPER_MARKED" and counts_before==counts_after)
                    result["status"]="FIRST_WEEK_PASS" if result["idempotent_repeat"] else "HOLD_RETRY_REVIEW"
                else:
                    result["status"]="HOLD_SETTLEMENT_EVIDENCE_OR_ACCOUNTING"
        elif step=="past_window":
            result["status"]="ENDED_WITH_PASS" if reconcile_first_settlement(pilot)["passed"] else "ENDED_WITHOUT_PASS"
        else:
            result["status"]=step.upper()
        result["required_sge_receipts"]=get_gates(pilot)
        result["protected_db"]=dict(before=before,after=protected_digest(),used_as_pilot=False)
        result["pilot_report"]=pilot.report()
        result["asof"]=utc_now()
        if result["status"]=="FIRST_WEEK_PASS":
            if result["protected_db"]["before"]!=result["protected_db"]["after"]:
                result["status"]="HOLD_PROTECTED_PATH_CHANGED"
            else:
                pilot.engine.backup(run/"cny_first_week_paper_backup.db")
        save_json(run/"result.json",result)
    finally:
        pilot.close()
    print(json.dumps(dict(status=result["status"],step=step,report=str(run/"result.json"),
                          day=day),ensure_ascii=False,default=str),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    execute()
