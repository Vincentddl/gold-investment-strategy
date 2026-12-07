"""CNY paper pilot using the original G56 engine and G7.7 evidence checks."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import os
import re
import sqlite3
import sys

ROOT = Path(__file__).resolve().parent
WORK = ROOT.parent
sys.path[:0] = [str(WORK / "G7_7"), str(WORK / "G7_6"),
                str(WORK / "G7_validation/inputs/Gold_Stage8G_Hotfix")]
from availability import (Quote, known_response, read_manifest, review_session, sge_quotes, sse_quotes)
from calendar_audit import CHINA, MarketCalendar, days
from integration import Integrated
from core import ts
from quote_shadow import Receipt, from_sina, from_tencent

DATA = WORK / "G7_7/outputs"
PROTECTED = Path(os.environ.get("GOLD_PROTECTED_DB", str(ROOT / ".local/protected-db-unconfigured")))
MARKETS = {"Au99.99":"SGE","518880":"SSE"}
IDENTITY = "G78_ISOLATED_CNY_PAPER_V1"
MODES = {"FORWARD_OBSERVATION_ONLY","SYNTHETIC_REHEARSAL"}
TERMINALS = {"SETTLED","SKIPPED","EXPIRED"}


def utc_now():
    return datetime.now(timezone.utc)


def iso(dt):
    return ts(dt.isoformat())


def stringify(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,default=str)


def calendar_for_pilot():
    return MarketCalendar(DATA/"official",sge_annual_overrides=DATA/"sge_notice_lookup")


def legal_path(folder, name):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,50}",name):
        raise ValueError("use a simple name for the isolated pilot")
    folder.mkdir(parents=True,exist_ok=True)
    path = (folder / f"{name}.db").resolve()
    if path.parent != folder.resolve():
        raise ValueError("pilot path escaped its isolated directory")
    return path


class Pilot:
    def __init__(self,path,calendar,clock=utc_now,*,create_mode=None):
        self.calendar=calendar
        self.clock=clock
        if create_mode is not None:
            if create_mode not in MODES:
                raise ValueError("unknown pilot mode")
            with path.open("xb"):
                pass
            self.mode=create_mode
            self.engine=Integrated(path)
            self.engine.db.executescript("""
              CREATE TABLE pilot_identity(id TEXT PRIMARY KEY, mode TEXT NOT NULL,
                bootstrap_at TEXT, completed INTEGER NOT NULL DEFAULT 0);
              CREATE TABLE pilot_events(id INTEGER PRIMARY KEY, at TEXT, kind TEXT,
                status TEXT, detail TEXT);
              CREATE TABLE pilot_evidence(asset TEXT, day TEXT, snapshot TEXT NOT NULL
                REFERENCES snapshots(id), gate_receipt TEXT, admitted_at TEXT,
                PRIMARY KEY(asset,day));
              CREATE TABLE pilot_gate(asset TEXT, day TEXT, status TEXT, checked_at TEXT,
                PRIMARY KEY(asset,day));
            """)
            self.engine.db.execute("INSERT INTO pilot_identity(id,mode) VALUES(?,?)",
                                   (IDENTITY,self.mode))
        else:
            with sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True) as proof:
                row=proof.execute("SELECT mode,completed FROM pilot_identity WHERE id=?",
                                  (IDENTITY,)).fetchone()
                if not row or row[0] not in MODES or row[1]!=1:
                    raise ValueError("not a completed G7.8 isolated database")
                self.mode=row[0]
            self.engine=Integrated(path)
        self.db=self.engine.db

    def close(self):
        self.engine.close()

    def event(self,kind,status,detail,at=None):
        self.db.execute("INSERT INTO pilot_events(at,kind,status,detail) VALUES(?,?,?,?)",
                        (iso(at or self.clock()),kind,status,stringify(detail)))
        return dict(status=status,detail=detail)

    def bootstrap(self, reference, etf_bar, capture_time, origin):
        """Historical closes seed the lookback and price guard, never a fill."""
        at=self.clock()
        if self.db.execute("SELECT completed FROM pilot_identity").fetchone()[0]:
            raise ValueError("completed pilot bootstrap cannot be repeated")
        if capture_time>at or etf_bar.response.received_at>at:
            raise ValueError("bootstrap refers to data fetched in the future")
        if (self.mode=="SYNTHETIC_REHEARSAL")!=(origin=="SYNTHETIC_TEST_INPUT"):
            raise ValueError("fixture history may only enter a rehearsal database")
        start=min(min(reference),etf_bar.day)
        with self.engine.tx("pilot bootstrap"):
            self.engine.setup("CNY",100000,iso(at))
            for asset,market in MARKETS.items():
                closes=[iso(s.close) for day in days(start,self.calendar.last_confirmed)
                        if (s:=self.calendar.session(market,day)).close is not None]
                self.engine.calendar(asset,closes)
            for day,value in sorted(reference.items()):
                close=self.calendar.session("SGE",day).close
                if not close or close>=capture_time:
                    raise ValueError("bootstrap close missing or in future")
                self.engine.snapshot("Au99.99",iso(close),iso(capture_time),value,
                                     "BOOTSTRAP_HISTORICAL "+origin,iso(at))
            close=self.calendar.session("SSE",etf_bar.day).close
            self.engine.snapshot("518880",iso(close),iso(etf_bar.response.received_at),
                                 etf_bar.value,"BOOTSTRAP_HISTORICAL "+etf_bar.response.sha256,iso(at))
            self.db.execute("UPDATE pilot_identity SET bootstrap_at=?,completed=1 WHERE id=?",
                            (iso(at),IDENTITY))
            self.event("bootstrap","ISOLATED_CASH_ONLY",
                       dict(historical_sge_rows=len(reference),last_sge_day=max(reference),
                            prior_etf_day=etf_bar.day,capital_per_account=100000,history_source=origin),at)

    def observe(self,asset,day,official,backup,*,fixture=False):
        at=self.clock()
        if fixture!=(self.mode=="SYNTHETIC_REHEARSAL"):
            raise ValueError("fixture and forward modes are isolated")
        session=self.calendar.session(MARKETS[asset],day)
        verdict=review_session(session,official,backup,at)
        if verdict["status"]!="ADMIT_SHADOW_EVIDENCE":
            with self.engine.tx("pilot review evidence"):
                self._gate(asset,day,verdict["status"],at)
                return self.event(asset,verdict["status"],dict(day=day,**verdict),at)
        evidence=[q for q in official if q.day==day and q.asset==asset
                  and q.response.sha256 in verdict["evidence_sha256"]]
        first=min(evidence,key=lambda q:q.response.received_at)
        with self.engine.tx("pilot receive close"):
            existing=self.db.execute("""SELECT e.snapshot,s.price FROM pilot_evidence e JOIN snapshots s
                ON e.snapshot=s.id WHERE e.asset=? AND e.day=?""",(asset,str(day))).fetchone()
            if existing:
                if Decimal(existing["price"])!=first.value:
                    self._gate(asset,day,"HOLD_IMMUTABLE_PRICE_CONFLICT",at)
                    return self.event(asset,"HOLD_IMMUTABLE_PRICE_CONFLICT",dict(day=day),at)
                self._gate(asset,day,"READY",at)
                return self.event(asset,"ALREADY_ADMITTED",dict(day=day,snapshot=existing["snapshot"]),at)
            sid=self.engine.snapshot(asset,iso(session.close),verdict["available_at"],first.value,
                                     self.mode+" "+",".join(verdict["evidence_sha256"]),iso(at))
            self.db.execute("INSERT INTO pilot_evidence VALUES(?,?,?,?,?)",
                            (asset,str(day),sid,stringify(verdict),iso(at)))
            self._gate(asset,day,"READY",at)
            return self.event(asset,"ADMITTED_TO_PAPER_ONLY",dict(day=day,snapshot=sid,**verdict),at)

    def _gate(self,asset,day,status,at):
        self.db.execute("""INSERT INTO pilot_gate VALUES(?,?,?,?)
            ON CONFLICT(asset,day) DO UPDATE SET status=excluded.status,checked_at=excluded.checked_at
            WHERE excluded.checked_at>=pilot_gate.checked_at""",(asset,str(day),status,iso(at)))

    def decide(self):
        at=self.clock()
        local=at.astimezone(CHINA)
        if local.weekday()!=5 or local.hour<20:
            return self.event("weekly","HOLD_DECISION_WINDOW",dict(local_time=local),at)
        this_week=[self.calendar.session("SGE",d) for d in
                   days(local.date()-timedelta(days=5),local.date()-timedelta(days=1))]
        expected=[s for s in this_week if s.close]
        if not expected:
            return self.event("weekly","HOLD_NO_SGE_SESSION_THIS_WEEK",{},at)
        latest=expected[-1].day
        due=self.calendar.next_session("SSE",local.date())
        if not due or not self.calendar.next_session("SGE",local.date()):
            return self.event("weekly","HOLD_UNCONFIRMED_NEXT_CALENDAR",{},at)
        if not self.db.execute("""SELECT 1 FROM pilot_evidence e JOIN pilot_gate g USING(asset,day)
            WHERE e.asset='Au99.99' AND e.day=? AND g.status='READY'""",(str(latest),)).fetchone():
            return self.event("weekly","HOLD_LATEST_OFFICIAL_SGE_QUOTE",dict(expected=latest),at)
        try:
            history=self.engine.history("Au99.99",iso(at),220)
        except ValueError as error:
            return self.event("weekly","HOLD_WARMUP_GAP",str(error),at)
        oldest=history[0]["close_at"][:10]
        held=self.db.execute("""SELECT day,status FROM pilot_gate
            WHERE asset='Au99.99' AND day BETWEEN ? AND ? AND status<>'READY'""",
            (oldest,str(latest))).fetchall()
        if held:
            return self.event("weekly","HOLD_SIGNAL_INPUT_UNDER_REVIEW",
                              [dict(row) for row in held],at)
        with self.engine.tx("pilot weekly"):
            week=self.engine.weekly("CNY",iso(at),iso(at))
            for entry in week["models"].values():
                if entry["order"]:
                    row=self.engine.one("SELECT due FROM orders WHERE id=?",(entry["order"],))
                    if row["due"]!=iso(due.close):
                        raise ValueError("pilot and engine next-session calendars differ")
            return self.event("weekly","PAPER_PLAN_READY",week,at)

    def settle(self,day):
        at=self.clock()
        s=self.calendar.session("SSE",day)
        if not s.close or at<s.close:
            return self.event("settle","HOLD_BEFORE_SESSION_CLOSE_OR_UNKNOWN",dict(day=day),at)
        self.engine.expire(iso(at))
        admitted=self.db.execute("""SELECT snapshot FROM pilot_evidence e JOIN pilot_gate g USING(asset,day)
            WHERE e.asset='518880' AND e.day=? AND g.status='READY'""",(str(day),)).fetchone()
        if not admitted:
            return self.event("settle","HOLD_OFFICIAL_ETF_QUOTE",dict(day=day),at)
        created=self.engine.one("SELECT bootstrap_at FROM pilot_identity WHERE id=?",(IDENTITY,))[0]
        if iso(s.close)<created:
            return self.event("settle","HOLD_SESSION_PREDATES_PILOT",dict(day=day),at)
        latest=self.db.execute("SELECT MAX(close_at) FROM nav").fetchone()[0]
        if latest and iso(s.close)<latest:
            return self.event("settle","HOLD_OUT_OF_SEQUENCE",dict(day=day),at)
        result=self.engine.settle_session("518880",iso(s.close),admitted["snapshot"],iso(at))
        errors={k:v["error"] for k,v in result.items() if "error" in v}
        return self.event("settle","HOLD_ENGINE_CHECK" if errors else "PAPER_MARKED",
                          dict(day=day,results=result),at)

    def report(self):
        at=self.clock()
        report=self.engine.report(iso(at))
        report.update(mode=self.mode,branch="CNY",production_orders_enabled=False,
                      pilot_events=[dict(row) for row in self.db.execute(
                          "SELECT * FROM pilot_events ORDER BY id DESC LIMIT 30")],
                      integrity=self.db.execute("PRAGMA integrity_check").fetchone()[0],
                      counts={t:self.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                              for t in ("accounts","pilot_evidence","weekly","orders","fills","nav")})
        return report


def warmup_from_verified_archive():
    chart=known_response(DATA/"sge_chart_observation","sge_chart_au9999")
    result=json.loads(chart.raw,parse_float=Decimal)["time"]
    latest=max(date.fromisoformat(r[0]) for r in result)
    prices={date.fromisoformat(row[0]):row[2] for row in result
            if date.fromisoformat(row[0])>=latest-timedelta(days=400)}
    if len(prices)<220:
        raise ValueError("fewer than 220 official chart history rows")
    sse=known_response(DATA/"live","sse_dayk_today","market_fx_early_manifest.json")
    marks=sse_quotes(sse)
    return prices,marks[latest],chart.received_at,chart.sha256


def from_batch(folder):
    def backup(source,name,parser):
        raw=known_response(folder,name)
        if not raw:
            return []
        Receipt(source.lower(),raw.raw,url=raw.url).verify_request()
        return [Quote(source,"518880",day,price,raw) for day,price in parser(raw.raw).items()]
    sse=known_response(folder,"sse_518880")
    sge=known_response(folder,"sge_au9999")
    return (list(sse_quotes(sse).values()) if sse else [],
            list(sge_quotes(sge).values()) if sge else [],
            backup("Tencent","tencent_518880",from_tencent)+backup("Sina","sina_518880",from_sina))


def observe_batch(pilot,folder,day):
    attempted={item["name"] for item in read_manifest(folder)}
    sse,sge,backup=from_batch(folder)
    results={}
    if attempted & {"sse_518880","tencent_518880","sina_518880"}:
        results["518880"]=pilot.observe("518880",day,sse,backup)
    if "sge_au9999" in attempted:
        results["Au99.99"]=pilot.observe("Au99.99",day,sge,[])
    if not results:
        raise ValueError("batch contains no recognized CNY day-quote requests")
    return results


def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["init","observe","weekly","settle","report"])
    p.add_argument("--name",default="cny_forward_trial")
    p.add_argument("--batch",type=Path)
    p.add_argument("--day",type=date.fromisoformat)
    p.add_argument("--output",type=Path)
    args=p.parse_args()
    path=legal_path(ROOT/"state",args.name)
    with_create="FORWARD_OBSERVATION_ONLY" if args.action=="init" else None
    pilot=Pilot(path,calendar_for_pilot(),create_mode=with_create)
    try:
        if args.action=="init":
            pilot.bootstrap(*warmup_from_verified_archive())
            result=pilot.report()
        elif args.action=="observe":
            if not args.batch or not args.day:
                p.error("observe requires --batch and --day")
            result=observe_batch(pilot,args.batch,args.day)
        elif args.action=="weekly":
            result=pilot.decide()
        elif args.action=="settle":
            if not args.day:
                p.error("settle requires --day")
            result=pilot.settle(args.day)
        else:
            result=pilot.report()
        raw=json.dumps(result,ensure_ascii=False,indent=2,default=str)
        if args.output:
            with args.output.open("x",encoding="utf-8") as stream:
                stream.write(raw+"\n")
        print(raw)
    finally:
        pilot.close()


if __name__=="__main__":
    main()
