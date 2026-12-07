"""Run deterministic test scenarios with no feeds or forward dates fabricated."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import argparse
import hashlib
import json
from pathlib import Path

from cny_pilot import Pilot,ROOT,PROTECTED,calendar_for_pilot,CHINA,days
from availability import Quote,Response


def localized(day,hour=16,minute=0):
    return datetime(day.year,day.month,day.day,hour,minute,tzinfo=CHINA)


class Clock:
    def __init__(self,at):
        self.at=at

    def __call__(self):
        return self.at

    def advance(self,at):
        if at<self.at:
            raise ValueError("rehearsal clock cannot run backward")
        self.at=at


def quote(source,asset,day,value,received):
    fingerprint=hashlib.sha256(f"{source}|{asset}|{day}|{value}|{received}".encode()).hexdigest()
    return Quote(source,asset,day,Decimal(str(value)),
                 Response("fixture://synthetic",received,fingerprint,b"",Path("synthetic_fixture")))


def fixture(path,cal,start):
    clock=Clock(localized(start,hour=12))
    pilot=Pilot(path,cal,clock,create_mode="SYNTHETIC_REHEARSAL")
    previous=[day for day in days(start-timedelta(days=400),start-timedelta(days=1))
              if cal.session("SGE",day).close][-225:]
    bars={day:Decimal(f"{700+n/3:.2f}") for n,day in enumerate(previous)}
    prior=previous[-1]
    etf=quote("SSE","518880",prior,"7.400",localized(start,hour=10))
    pilot.bootstrap(bars,etf,localized(start,hour=10),"SYNTHETIC_TEST_INPUT")
    return pilot,clock


def expect(test_checks,name,actual,expected):
    result=actual==expected
    test_checks.append(dict(check=name,passed=result,observed=actual,expected=expected))
    if not result:
        raise AssertionError(f"{name}: expected {expected!r}, got {actual!r}")


def scenario(out):
    cal=calendar_for_pilot()
    rows=[]
    path=out/"synthetic_paper_rehearsal.db"
    p,clock=fixture(path,cal,date(2026,9,17))
    for day in (date(2026,9,17),date(2026,9,18)):
        clock.advance(localized(day))
        q=quote("SGE","Au99.99",day,"779",localized(day,15,40))
        expect(rows,f"admit fixture SGE close {day}",
               p.observe("Au99.99",day,[q],[],fixture=True)["status"],"ADMITTED_TO_PAPER_ONLY")
    clock.advance(localized(date(2026,9,19),20))
    first=p.decide()
    expect(rows,"first weekly decision",first["status"],"PAPER_PLAN_READY")
    expect(rows,"five original G56 accounts schedule orders",p.report()["counts"]["orders"],5)
    expect(rows,"macro absent uses frozen neutral fallback",first["detail"]["factors"]["M"],1)
    expect(rows,"first core weight unchanged",first["detail"]["models"]["B"]["target"],.3)
    expect(rows,"same Saturday is idempotent",p.decide()["detail"]["week"],first["detail"]["week"])
    expect(rows,"weekly retry does not duplicate",p.report()["counts"]["orders"],5)
    due=date(2026,9,21)
    clock.advance(localized(due,15,5))
    expect(rows,"missing 518880 post-close evidence holds",
           p.settle(due)["status"],"HOLD_OFFICIAL_ETF_QUOTE")
    expect(rows,"missing evidence creates zero fills",p.report()["counts"]["fills"],0)
    clock.advance(localized(due,15,11))
    official=quote("SSE","518880",due,"7.550",localized(due,15,7))
    tls=quote("Tencent","518880",due,"7.550",localized(due,15,8))
    wrong=quote("Sina","518880",due,"7.551",localized(due,15,10))
    expect(rows,"corroborated post-close snapshot",p.observe("518880",due,[official],[tls],
                                                            fixture=True)["status"],
           "ADMITTED_TO_PAPER_ONLY")
    expect(rows,"later post-close price conflict revokes gate",
           p.observe("518880",due,[official],[tls,wrong],fixture=True)["status"],"HOLD_PRICE_CONFLICT")
    expect(rows,"conflict cannot use older accepted snapshot",
           p.settle(due)["status"],"HOLD_OFFICIAL_ETF_QUOTE")
    # Resolve the injected conflict against the official close. Only the now
    # corroborated fixture sources are supplied; the rejected event is still logged.
    clock.advance(localized(due,15,15))
    corrected=quote("Sina","518880",due,"7.550",localized(due,15,14))
    expect(rows,"resolution reuses immutable first close",
           p.observe("518880",due,[official],[tls,corrected],fixture=True)["status"],"ALREADY_ADMITTED")
    expect(rows,"corroborated due-session paper settlement",p.settle(due)["status"],"PAPER_MARKED")
    count=p.report()["counts"]
    expect(rows,"all five paper accounts filled and marked",(count["fills"],count["nav"]),(5,5))
    p.close()
    p=Pilot(path,cal,clock)
    expect(rows,"process restart settlement is idempotent",p.settle(due)["status"],"PAPER_MARKED")
    expect(rows,"restart cannot create a second fill",p.report()["counts"]["fills"],5)
    for day in days(due,date(2026,9,24)):
        clock.advance(localized(day))
        q=quote("SGE","Au99.99",day,"781",localized(day,15,50))
        expect(rows,f"SGE fixture close present {day}",p.observe("Au99.99",day,[q],[],
               fixture=True)["status"],"ADMITTED_TO_PAPER_ONLY")
    clock.advance(localized(date(2026,9,26),20))
    second=p.decide()
    expect(rows,"holiday Friday uses verified Thursday close",second["status"],"PAPER_PLAN_READY")
    expect(rows,"two-week confirmation keeps original target rule",
           second["detail"]["models"]["B"]["target"],.475)
    expect(rows,"HOLD account only init order",second["detail"]["models"]["HOLD"]["order"],None)
    second_due=date(2026,9,28)
    clock.advance(localized(second_due))
    expect(rows,"second due without quote holds",p.settle(second_due)["status"],"HOLD_OFFICIAL_ETF_QUOTE")
    clock.advance(localized(date(2026,9,29),15,10))
    report=p.settle(second_due)
    expect(rows,"late missing closing quote still holds",report["status"],"HOLD_OFFICIAL_ETF_QUOTE")
    terminal={row["state"] for row in p.db.execute("SELECT state FROM events")}
    expect(rows,"unfilled overdue orders expire","EXPIRED" in terminal,True)
    final=p.report()
    expect(rows,"no late fill in second week",final["counts"]["fills"],5)
    expect(rows,"rehearsal database remains valid",final["integrity"],"ok")
    p.close()
    p,holiday_clock=fixture(out/"synthetic_full_holiday.db",cal,date(2026,2,13))
    holiday_clock.advance(localized(date(2026,2,21),20))
    expect(rows,"full SGE holiday week stops at calendar gate",
           p.decide()["status"],"HOLD_NO_SGE_SESSION_THIS_WEEK")
    expect(rows,"full holiday produces no plan",p.report()["counts"]["orders"],0)
    p.close()
    return rows,final


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--name",default="rehearsal")
    args=parser.parse_args()
    if not args.name or Path(args.name).name!=args.name or args.name in {".",".."}:
        raise ValueError("isolated output directory name required")
    folder=ROOT/"outputs"/args.name
    folder.mkdir(parents=True,exist_ok=False)
    get_hash=lambda:hashlib.sha256(PROTECTED.read_bytes()).hexdigest() if PROTECTED.is_file() else None
    before=get_hash()
    checks,report=scenario(folder)
    after=get_hash()
    expect(checks,"protected database hash unchanged",before,after)
    report["protected_db_sha256"]=after
    report["acceptance_checks"]=checks
    (folder/"rehearsal_result.json").write_text(json.dumps(report,ensure_ascii=False,default=str,
                                                          indent=2),encoding="utf-8")
    print(f"{len(checks)}/{len(checks)} checks passed",flush=True)
    print("Synthetic rehearsal:",report["counts"],flush=True)


if __name__=="__main__":
    main()
