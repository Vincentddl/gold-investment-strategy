"""Reproduce the 2026-12-07 calendar and time-evidence audit from raw receipts."""
import argparse
from collections import Counter
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import io
import json
from pathlib import Path
import os
import sqlite3
import sys
import zipfile

from bs4 import BeautifulSoup
from availability import (Quote, known_response, load_response, read_manifest, release_h10,
                          review_session, sge_legacy_quote, sge_quotes, sse_quotes)
from calendar_audit import CHINA, MarketCalendar, days

ROOT=Path(__file__).resolve().parent
WORK=ROOT.parent
sys.path.insert(0,str(WORK/"G7_6"))
from quote_shadow import from_sina, from_tencent

ARCHIVE=WORK/"G7_validation/inputs/archives/downloads_round8.zip"
PROTECTED = Path(os.environ.get("GOLD_PROTECTED_DB", str(ROOT / ".local/protected-db-unconfigured")))
END=date(2026,12,4)
DAY=date(2026,12,7)
START=date(2017,1,1)
G7_6=WORK/"G7_6/outputs"
INPUTS=ROOT/"outputs"
LIVE_BATCHES=("late_observed","before_sge_close_edge","at_sge_close","after_sge_close",
              "after_sge_close_followup","after_sge_close_range")


def write_csv(path, rows, columns=None):
    with path.open("w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=columns or list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def protected_hash():
    return hashlib.sha256(PROTECTED.read_bytes()).hexdigest() if PROTECTED.is_file() else None


def from_zip(out, archive_path):
    names={"sse":"518880_raw.csv","sge":"Au9999.csv","fx":"USDCNY.csv"}
    with zipfile.ZipFile(archive_path) as z:
        if z.testzip() is not None:
            raise ValueError("damaged Round 8 archive")
        result={}
        for key,name in names.items():
            raw=z.read(name)
            result[key]=list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
        gold_name=next(n for n in z.namelist() if "xauusd" in n.lower() and n.endswith(".csv"))
        result["xau"]=list(csv.DictReader(io.StringIO(z.read(gold_name).decode("utf-8-sig"))))
    digest=hashlib.sha256(archive_path.read_bytes()).hexdigest()
    (out/"reference_hash.txt").write_text(digest+"  downloads_round8.zip\n",encoding="utf-8")
    return result


def audit_calendar(out, archive):
    calendar=MarketCalendar(INPUTS/"official",sge_annual_overrides=INPUTS/"sge_notice_lookup")
    rows=[]
    differences=[]
    projected={}
    all_dates={m:set() for m in ("SSE","SGE")}
    for source,t,z in (("SSE","sse","日期"),("SGE","sge","date")):
        history={date.fromisoformat(r[z]) for r in archive[t]}
        history={d for d in history if START<=d<=END}
        last_daytime=None
        for day in days(START,date(2027,1,5)):
            s=calendar.session(source,day)
            prior=last_daytime
            if s.close:
                last_daytime=day
                if day<=END:
                    all_dates[source].add(day)
            if source=="SSE" or not prior or not s.close:
                night=""
            elif prior in calendar.canceled_nights:
                night="explicitly_cancelled"
            else:
                night="not_asserted_by_this_audit"
            rows.append(dict(exchange=source,date=day,status=s.status,
                             scheduled_close=s.close.isoformat() if s.close else "",
                             previous_trading_day=prior or "",previous_night=night,
                             calendar_source=s.source))
        missing=sorted(all_dates[source]-history)
        unexpected=sorted(history-all_dates[source])
        differences.extend(dict(exchange=source,date=d,type="missing_in_archive") for d in missing)
        differences.extend(dict(exchange=source,date=d,type="archive_row_on_closed_day") for d in unexpected)
        projected[source]=dict(expected=len(all_dates[source]),archive=len(history),
                               missing=missing,unexpected=unexpected)
    write_csv(out/"official_calendar.csv",rows)
    write_csv(out/"archive_calendar_differences.csv",differences,["exchange","date","type"])
    write_csv(out/"sge_explicit_night_cancellations.csv",
              [dict(date=d) for d in sorted(calendar.canceled_nights)])
    preview=[]
    for saturday in (date(2026,12,12),date(2026,12,19),date(2026,12,26),date(2027,1,2)):
        source_days=[day for day in days(saturday-timedelta(days=5),saturday-timedelta(days=1))
                     if calendar.session("SGE",day).close]
        etf=calendar.next_session("SSE",saturday)
        preview.append(dict(weekly_decision_at=f"{saturday}T20:00:00+08:00",
                            last_sge_day=source_days[-1] if source_days else None,
                            next_etf_scheduled_close=etf.close.isoformat() if etf else None,
                            order_data="PENDING_REAL_POSTCLOSE_OBSERVATION" if etf and source_days
                            else "HOLD_UNCONFIRMED_CALENDAR"))
    write_csv(out/"cny_upcoming_weekly_calendar.csv",preview)
    starts=WORK/"G7_validation/outputs/final_audit/native_errors.csv"
    with starts.open(encoding="utf-8-sig",newline="") as f:
        records=list(csv.DictReader(f))
    stale=[]
    for problem in records:
        if (problem["branch"],problem["error"])!=("CNY","stale trend"):
            continue
        observed=datetime.fromisoformat(problem["at"]).astimezone(CHINA)
        week=observed.date()-timedelta(days=observed.weekday())
        states=[calendar.session("SGE",day) for day in days(week,week+timedelta(days=4))]
        upcoming=calendar.next_session("SGE",observed.date())
        stale.append(dict(previous_audit_observed=observed.isoformat(),
                          scheduled_sge_sessions_in_week=sum(s.close is not None for s in states),
                          classification="EXPECTED_FULL_WEEK_HOLIDAY" if all(s.status=="holiday"
                                         for s in states) else "CHECK_DATE_COVERAGE",
                          next_sge_session=upcoming.day if upcoming else None,
                          holidays=";".join(str(s.day) for s in states if s.status=="holiday")))
    write_csv(out/"g75_stale_trend_calendar_review.csv",stale)
    return calendar,projected


def audit_historical_prices(out,archive,calendar,projected):
    folder=INPUTS/"sse_history"
    authoritative={}
    for row in read_manifest(folder):
        response=load_response(folder,row)
        for day,bar in sse_quotes(response).items():
            if day in authoritative:
                raise ValueError("duplicate across official SSE request windows")
            authoritative[day]=bar
    primary={date.fromisoformat(r["日期"]):Decimal(r["收盘"]) for r in archive["sse"]}
    with (G7_6/"final/overlap_all.csv").open(encoding="utf-8-sig",newline="") as f:
        alternatives={date.fromisoformat(r["date"]):r for r in csv.DictReader(f)}
    if set(authoritative)!=set(primary) or set(primary)!=set(alternatives):
        raise AssertionError("full official/reference date coverage differs")
    rows=[]
    for day,quote in sorted(authoritative.items()):
        tx=Decimal(alternatives[day]["tencent"])
        sina=Decimal(alternatives[day]["sina"])
        rows.append(dict(date=day,sse_close=quote.value,eastmoney_archive=primary[day],
                         tencent=tx,sina=sina,official_equal_eastmoney=quote.value==primary[day],
                         official_equal_tencent=quote.value==tx,official_equal_sina=quote.value==sina,
                         official_capture_time=quote.response.received_at.isoformat(),
                         official_sha256=quote.response.sha256,official_url=quote.response.url))
    mismatches=[r for r in rows if not all(r[k] for k in
                ("official_equal_eastmoney","official_equal_tencent","official_equal_sina"))]
    write_csv(out/"sse_518880_full_price_comparison.csv",rows)
    write_csv(out/"sse_518880_corrections.csv",mismatches,list(rows[0]))
    found=[]
    legacy_quotes=[]
    for day in projected["SGE"]["missing"]:
        proof=known_response(INPUTS/"sge_legacy_dates",f"sge_legacy_{day}")
        if proof is None:
            continue
        quote=sge_legacy_quote(proof,day)
        if not calendar.session("SGE",day).close:
            raise AssertionError("legacy quote date conflicts with official calendar")
        legacy_quotes.append(quote)
        found.append(dict(date=day,asset=quote.asset,official_close=quote.value,
                          observed_at=proof.received_at.isoformat(),source_url=proof.url,
                          source_sha256=proof.sha256,historical_reference_only=True))
    write_csv(out/"sge_au9999_missing_official_prices.csv",found,
              ["date","asset","official_close","observed_at","source_url","source_sha256",
               "historical_reference_only"])
    chart=known_response(INPUTS/"sge_chart_observation","sge_chart_au9999")
    fresh={date.fromisoformat(r[0]):Decimal(str(r[2]))
           for r in json.loads(chart.raw,parse_float=Decimal)["time"]}
    old={date.fromisoformat(r["date"]):Decimal(r["close"]) for r in archive["sge"]}
    common=fresh.keys() & old.keys()
    chart_audit=dict(compared=len(common),
                     equal=sum(old[d]==fresh[d] for d in common),
                     missing_from_fresh=sorted(old.keys()-fresh.keys()),
                     new_in_fresh=sorted(fresh.keys()-old.keys()),
                     lost_dates_still_absent=[r.day for r in legacy_quotes if r.day not in fresh],
                     latest=max(fresh),retrieved_at=chart.received_at,sha256=chart.sha256,
                     source_url=chart.url)
    (out/"sge_chart_crosscheck.json").write_text(json.dumps(chart_audit,default=str,indent=2,
                                                          ensure_ascii=False),encoding="utf-8")
    counts=dict(compared=len(rows),eastmoney_disputes=len(mismatches),
                official_tencent_equal=sum(r["official_equal_tencent"] for r in rows),
                official_sina_equal=sum(r["official_equal_sina"] for r in rows),
                sge_missing_recovered=len(found),sge_chart_checks=chart_audit)
    return counts,legacy_quotes


def load_live_rows():
    rows=[]
    g76=known_response(G7_6/"probe","tencent")
    if g76:
        tx=from_tencent(g76.raw)
        rows.append(Quote("Tencent","518880",DAY,tx[DAY],g76))

    def collect(folder,name,parser,manifest="manifest.json"):
        response=known_response(folder,name,manifest)
        if response is None:
            return
        rows.extend(parser(response).values())

    def backup_parser(source,decoder):
        return lambda r:{d:Quote(source,"518880",d,v,r) for d,v in decoder(r.raw).items()
                         if date(2026,12,4)<=d<=DAY}

    tx,sina=backup_parser("Tencent",from_tencent),backup_parser("Sina",from_sina)
    early=INPUTS/"live"
    collect(early,"sse_dayk_today",sse_quotes,"market_fx_early_manifest.json")
    collect(early,"sge_daily_preclose",sge_quotes,"market_fx_early_manifest.json")
    collect(early,"tencent",tx,"early_manifest.json")
    collect(early,"sina",sina,"early_manifest.json")
    for batch in LIVE_BATCHES:
        folder=INPUTS/batch
        if not (folder/"manifest.json").is_file():
            continue
        for name,parser in (("sse_518880",sse_quotes),("sge_au9999",sge_quotes),
                            ("tencent_518880",tx),("sina_518880",sina)):
            collect(folder,name,parser)
    return rows


def audit_live(out, calendar, legacy):
    scope=load_live_rows()
    rows=[]
    for q in scope+legacy:
        market="SGE" if q.asset=="Au99.99" else "SSE"
        session=calendar.session(market,q.day)
        if not session.close:
            stage="NON_SESSION_REFERENCE"
        elif q.response.received_at<session.close:
            stage="PRE_CLOSE"
        elif q.response.received_at.astimezone(CHINA).date()==q.day:
            stage="SAME_DAY_POST_CLOSE_OBSERVATION"
        else:
            stage="HISTORICAL_REFERENCE_ONLY"
        rows.append(dict(asset=q.asset,trade_date=q.day,source=q.source,close=q.value,
                         scheduled_close_at=session.close.isoformat() if session.close else "",
                         received_at=q.response.received_at.astimezone(CHINA).isoformat(),
                         evidence_class=stage,sha256=q.response.sha256,url=q.response.url))
    rows.sort(key=lambda r:(r["received_at"],r["source"],r["trade_date"]))
    write_csv(out/"quote_observations.csv",rows)
    snapshots=[]
    attempt_clocks={q.response.received_at for q in scope}
    sge_checks=[]
    initial=known_response(INPUTS/"live","sge_daily_preclose","market_fx_early_manifest.json")
    sge_checks.append(sge_probe_row("initial_preclose",initial,sge_quotes(initial)))
    for batch in LIVE_BATCHES:
        folder=INPUTS/batch
        if (folder/"manifest.json").is_file():
            attempt_clocks.update(datetime.fromisoformat(item["received_at"])
                                  for item in read_manifest(folder))
            response=known_response(folder,"sge_au9999")
            if response:
                sge_checks.append(sge_probe_row(batch,response,sge_quotes(response)))
    write_csv(out/"sge_daily_publication_probes.csv",sge_checks)
    asofs=sorted(attempt_clocks)
    for when in asofs:
        for market in ("SSE","SGE"):
            record=review_session(calendar.session(market,DAY),scope,scope,when)
            snapshots.append(dict(market=market,trade_date=DAY,
                                  asof=when.astimezone(CHINA).isoformat(),**record))
    write_csv(out/"availability_decisions.csv",snapshots)
    summary={}
    for market in ("SSE","SGE"):
        summary[market]=next(r for r in reversed(snapshots) if r["market"]==market)
    return rows,snapshots,summary


def sge_probe_row(batch,response,found):
    return dict(batch=batch,requested_trade_date=DAY,
                actual_received_at=response.received_at.astimezone(CHINA).isoformat(),
                current_official_close_present=DAY in found,
                last_date_in_response=max(found,default=None),
                url=response.url,sha256=response.sha256)


def audit_global(out,archive):
    h10_rows=[]
    for name in ("h10_holiday_example","h10_summer_example","h10_20261130"):
        response=known_response(INPUTS/"targeted_checks",name)
        released,clock,observations=release_h10(response)
        for day, value in observations:
            h10_rows.append(dict(observation_date=day,cny_per_usd=value,release_date=released,
                                 published_schedule_ny=clock.isoformat(),
                                 published_schedule_utc=clock.astimezone(timezone.utc).isoformat(),
                                 published_schedule_china=clock.astimezone(CHINA).isoformat(),
                                 schedule_minus_naive_seven_days_hours=(clock.astimezone(timezone.utc)
                                     - datetime.combine(day+timedelta(days=7),datetime.min.time(),
                                                        timezone.utc)).total_seconds()/3600,
                                 actual_received_at=response.received_at.isoformat(),
                                 raw_sha256=response.sha256,source_url=response.url))
    write_csv(out/"h10_release_examples.csv",h10_rows)
    h10=known_response(INPUTS/"live","h10_current","market_fx_early_manifest.json")
    released,_,obs=release_h10(h10)
    local_fx=[date.fromisoformat(row["observation_date"]) for row in archive["fx"] if row["DEXCHUS"]]
    clock_labels=Counter(datetime.fromtimestamp(int(r["timestamp"])/1000,timezone.utc).
                         strftime("%H:%M:%S") for r in archive["xau"])
    wgc=known_response(INPUTS/"official","wgc_q326")
    public=BeautifulSoup(wgc.raw,"html.parser").get_text(" ",strip=True)
    if "3 November, 2026" not in public:
        raise ValueError("WGC reported publication date not found")
    warmup=audit_h10_warmup(out,archive)
    wgc_quarters=[]
    for quarter,end in (("2025_q4",date(2025,12,31)),("2026_q1",date(2026,3,31)),
                        ("2026_q2",date(2026,6,30)),("2026_q3",date(2026,9,30))):
        report=known_response(INPUTS/"wgc_quarter_releases","wgc_"+quarter)
        page=BeautifulSoup(report.raw,"html.parser")
        candidates=[]
        for t in page.stripped_strings:
            try:
                candidates.append(datetime.strptime(t,"%d %B, %Y").date())
            except ValueError:
                continue
        candidates=[d for d in candidates if end<d<=end+timedelta(days=90)]
        if not candidates:
            raise ValueError(f"WGC date not found for {quarter}")
        wgc_quarters.append(dict(quarter=quarter,period_end=end,reported_date=candidates[0],
                                 research_assumption=end+timedelta(days=60),
                                 actual_received_at=report.received_at.isoformat(),
                                 publication_clock_verified=False,sha256=report.sha256,
                                 source_url=report.url))
    write_csv(out/"wgc_report_publication_dates.csv",wgc_quarters)
    xau_probe=audit_dukascopy_probe(out,archive)
    return dict(status="HOLD_GLOBAL_SHADOW_ORDER_INPUT",h10_current_release_date=released,
                h10_last_level_date=max(d for d,v in obs if v is not None),
                local_fx_last=max(local_fx), h10_received_at=h10.received_at,
                h10_warmup=warmup,xau_probe=xau_probe,
                xau_export_clock_labels=clock_labels,xau_observed_release_vintages=False,
                synthesis_price_actual_tradeability_verified=False,
                wgc_q3_publication_date="2026-11-03",wgc_q3_observed_at=wgc.received_at,
                wgc_q3_exact_historical_publication_clock_verified=False,
                wgc_q3_frozen_history_60d_assumption="2026-11-29")


def audit_h10_warmup(out,archive):
    folder=INPUTS/"h10_warmup"
    available=[]
    evidence=[]
    issues=0
    for event in read_manifest(folder):
        receipt=load_response(folder,event)
        if receipt is None:
            raise ValueError("missing dated H.10 response")
        _,publication,values=release_h10(receipt)
        issues+=1
        for day,value in values:
            evidence.append(dict(observation_date=day,rate=value,
                                 official_issue_schedule=publication.isoformat(),
                                 locally_observed_at=receipt.received_at.isoformat(),
                                 sha256=receipt.sha256,url=receipt.url))
            if value is not None:
                available.append((day,value,publication,receipt.sha256))
    write_csv(out/"h10_archived_issue_observations.csv",evidence)
    gold_dates=sorted(datetime.fromtimestamp(int(r["timestamp"])/1000,timezone.utc)
                      for r in archive["xau"])
    proxy_bars=[d for d in gold_dates if d.weekday()<5 and d.date()<=END][-61:]
    local={date.fromisoformat(r["observation_date"]):Decimal(r["DEXCHUS"])
           for r in archive["fx"] if r["DEXCHUS"]}
    proof=[]
    for label in proxy_bars:
        # Preserve the G7.5 research boundary only for this time-sensitivity check.
        boundary=label+timedelta(days=1)
        eligible=[v for v in available if v[2]<=boundary]
        rebuilt=max(eligible,key=lambda v:(v[0],v[2])) if eligible else None
        legacy=[(day,value) for day,value in local.items()
                if day+timedelta(days=7)<=boundary.date()]
        old=max(legacy) if legacy else None
        proof.append(dict(bar_label=label.date(),research_bar_end_proxy=boundary.isoformat(),
                          original_archive_fx_date=old[0] if old else None,
                          original_archive_fx=old[1] if old else None,
                          h10_reconstructed_fx_date=rebuilt[0] if rebuilt else None,
                          h10_reconstructed_fx=rebuilt[1] if rebuilt else None,
                          official_issue_schedule=rebuilt[2].isoformat() if rebuilt else None,
                          issue_sha256=rebuilt[3] if rebuilt else None,
                          same_fx_date=bool(old and rebuilt and old[0]==rebuilt[0]),
                          same_fx_value=bool(old and rebuilt and old[1]==rebuilt[1])))
    write_csv(out/"h10_61_session_timing_research.csv",proof)
    return dict(issues=issues,archives_rates=sum(v["rate"] is not None for v in evidence),
                proxy_sessions=len(proof),missing_reconstructed=sum(r["h10_reconstructed_fx"] is None for r in proof),
                dates_differ=sum(not r["same_fx_date"] for r in proof),
                rates_differ=sum(not r["same_fx_value"] for r in proof),
                label="HISTORICAL_PUBLIC_RELEASE_SCHEDULE_RECONSTRUCTION")


def audit_dukascopy_probe(out,archive):
    folder=INPUTS/"dukascopy_probe"
    manifest=json.loads((folder/"manifest.json").read_text(encoding="utf-8-sig"))
    expected={r["timestamp"]:Decimal(r["close"]) for r in archive["xau"]}
    rows=[]
    for entry in manifest["files"]:
        raw=(folder/entry["name"]).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=entry["sha256"].lower():
            raise ValueError("Dukascopy probe digest mismatch")
        for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
            stamp=datetime.fromtimestamp(int(row["timestamp"])/1000,timezone.utc)
            stored=expected.get(row["timestamp"])
            close=Decimal(row["close"])
            rows.append(dict(utc_bar_label=stamp.isoformat(),archived_bid_close=stored,
                             observed_bid_close=close,match=stored==close,
                             received_at=manifest["received_at"],sha256=entry["sha256"]))
    write_csv(out/"dukascopy_d1_probe.csv",rows,
              ["utc_bar_label","archived_bid_close","observed_bid_close","match","received_at","sha256"])
    return dict(exit_code=manifest["exit_code"],samples=len(rows),matches=sum(r["match"] for r in rows),
                receipt_time=manifest["received_at"],label="HISTORICAL_REFERENCE_ONLY")


def write_database(out, quote_rows, decisions):
    path=out/"g77_availability_audit.db"
    if path.exists():
        raise FileExistsError(path)
    with sqlite3.connect(path) as db:
        db.executescript("""
          CREATE TABLE observations(asset TEXT,trade_date TEXT,source TEXT,price TEXT,
            close_at TEXT,received_at TEXT,evidence_class TEXT,sha256 TEXT,url TEXT,
            PRIMARY KEY(asset,trade_date,source,received_at));
          CREATE TABLE decisions(market TEXT,trade_date TEXT,asof TEXT,status TEXT,
            available_at TEXT,evidence_sha256 TEXT, verified_for_orders INTEGER
            NOT NULL CHECK(verified_for_orders=0),PRIMARY KEY(market,trade_date,asof));
        """)
        db.executemany("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?)",
                       [(r["asset"],str(r["trade_date"]),r["source"],str(r["close"]),
                         r["scheduled_close_at"],r["received_at"],r["evidence_class"],
                         r["sha256"],r["url"]) for r in quote_rows])
        db.executemany("INSERT INTO decisions VALUES(?,?,?,?,?,?,?)",
                       [(r["market"],str(r["trade_date"]),r["asof"],r["status"],r["available_at"],
                         json.dumps(r["evidence_sha256"]),r["verified_for_orders"]) for r in decisions])
        invalid=db.execute("""SELECT count(*) FROM decisions
                   WHERE verified_for_orders<>0 OR (available_at IS NOT NULL AND
                     julianday(available_at)>julianday(asof))""").fetchone()[0]
        integrity=db.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity=="ok" and invalid==0
    return dict(integrity=integrity,invalid=invalid,trade_tables_created=0)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--run-name",required=True)
    parser.add_argument("--archive",type=Path,default=ARCHIVE)
    args=parser.parse_args()
    if Path(args.run_name).name!=args.run_name or args.run_name in {".",".."}:
        raise ValueError("single output directory name required")
    out=INPUTS/args.run_name
    out.mkdir(exist_ok=False)
    protected_before=protected_hash()
    archive=from_zip(out,args.archive)
    calendar,projected=audit_calendar(out,archive)
    counts,legacy=audit_historical_prices(out,archive,calendar,projected)
    rows,decisions,live=audit_live(out,calendar,legacy)
    global_report=audit_global(out,archive)
    db=write_database(out,rows,decisions)
    final=dict(calendar=projected,official_prices=counts,live=live,global_inputs=global_report,
               production_orders="HOLD",sqlite=db,protection=dict(before=protected_before,
                 after=protected_hash(),verified=protected_before is not None))
    final["protection"]["unchanged"]=final["protection"]["before"]==final["protection"]["after"]
    if not final["protection"]["unchanged"]:
        raise AssertionError("protected database changed during this verification")
    (out/"summary.json").write_text(json.dumps(final,default=str,indent=2,ensure_ascii=False),
                                  encoding="utf-8")
    print(json.dumps(final,default=str,indent=2,ensure_ascii=False))


if __name__=="__main__":
    main()
