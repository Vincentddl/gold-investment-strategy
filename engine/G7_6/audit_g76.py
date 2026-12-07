"""Reproduce G7.6 against preserved responses or capture one new audit batch."""
import argparse
from datetime import date, datetime, timedelta
import csv
import importlib.metadata
import json
from pathlib import Path
import os
import zipfile

from quote_shadow import (Receipt, ShadowStore, capture, dump, fingerprint,
                          from_archive, from_sina, from_tencent, iso_day, SHANGHAI)

ROOT = Path(__file__).resolve().parent
DEFAULT_ARCHIVE = ROOT.parent/"G7_validation/inputs/archives/downloads_round8.zip"
PROTECTED = Path(os.environ.get("GOLD_PROTECTED_DB", str(ROOT / ".local/protected-db-unconfigured")))
ARCHIVE_THROUGH = date(2026,12,4)
REPLAY_THROUGH = date(2026,11,23)


def write_json(path, value):
    path.write_text(dump(value),encoding="utf-8")


def write_csv(path, rows, fields):
    with path.open("w",encoding="utf-8-sig",newline="") as stream:
        writer = csv.DictWriter(stream,fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def take_capture(directory):
    directory.mkdir()
    start = date(2026,10,1)
    current_day = datetime.now(SHANGHAI).date()
    short = [capture(source,directory,source,start,current_day)
             for source in ("eastmoney","tencent","sina")]
    write_json(directory/"manifest.json",short)
    windows = [capture("tencent",directory,f"tencent_{year}",date(year,1,1),
                       min(ARCHIVE_THROUGH,date(year+1,12,31)),limit=640)
               for year in range(2013,2027,2)]
    write_json(directory/"tencent_history_manifest.json",windows)


def read_reference(archive, raw_csv):
    if raw_csv:
        return raw_csv.read_bytes(), None
    with zipfile.ZipFile(archive) as src:
        if src.testzip() is not None:
            raise ValueError("invalid Round 8 ZIP")
        members = [n for n in src.namelist() if n.replace("\\","/").split("/")[-1]=="518880_raw.csv"]
        if len(members)!=1:
            raise ValueError("Round 8 ZIP must contain exactly one unadjusted ETF CSV")
        return src.read(members[0]), fingerprint(archive.read_bytes())


def summarize(reference, candidate):
    common = reference.keys() & candidate.keys()
    bad = [d for d in common if reference[d]!=candidate[d]]
    return dict(reference_rows=len(reference),candidate_rows=len(candidate),
                common=len(common),first=str(min(common)) if common else None,
                last=str(max(common)) if common else None,
                exact=len(common)-len(bad),conflicts=len(bad),
                match_ratio=(len(common)-len(bad))/len(common) if common else None,
                missing_dates=sorted(reference.keys()-candidate.keys()),
                extra_dates=sorted(candidate.keys()-reference.keys()),
                max_abs_diff=str(max((abs(reference[d]-candidate[d]) for d in bad),default=0)))


def verify_db(store, expected):
    rows = store.db.execute("PRAGMA integrity_check").fetchall()
    foreign = store.db.execute("PRAGMA foreign_key_check").fetchall()
    candidate_count = store.db.execute("SELECT count(*) FROM candidates").fetchone()[0]
    unsafe = store.db.execute("SELECT count(*) FROM candidates WHERE verified_for_orders<>0").fetchone()[0]
    tables = {r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    checks = dict(sqlite_integrity=rows==[("ok",)],foreign_keys_ok=not foreign,
                  primary_archive_unchanged=store.baseline()==expected,
                  order_rows_created=0,trade_tables_absent=not tables & {"orders","fills","snapshots"},
                  quarantined_candidates=candidate_count,accepted_for_orders=unsafe)
    if not all(checks[k] for k in ("sqlite_integrity","foreign_keys_ok","primary_archive_unchanged",
                                   "trade_tables_absent")) or unsafe:
        raise AssertionError(checks)
    return checks


def request_clock(receipts):
    return max(datetime.fromisoformat(x.received_at) for x in receipts)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive",type=Path,default=DEFAULT_ARCHIVE)
    parser.add_argument("--raw-csv",type=Path)
    parser.add_argument("--capture-dir",type=Path,default=ROOT/"outputs/probe")
    parser.add_argument("--run-name",required=True)
    parser.add_argument("--capture",action="store_true")
    args = parser.parse_args()
    if Path(args.run_name).name!=args.run_name or args.run_name in {".",".."}:
        raise ValueError("run name must be a single directory name")
    out = ROOT/"outputs"/args.run_name
    out.mkdir(parents=True,exist_ok=False)
    if args.capture:
        capture_dir = out/"capture"
        take_capture(capture_dir)
    else:
        capture_dir = args.capture_dir
    captured = json.loads((capture_dir/"manifest.json").read_text(encoding="utf-8"))
    windows = json.loads((capture_dir/"tencent_history_manifest.json").read_text(encoding="utf-8"))
    primary, recent, sina = [Receipt.read(capture_dir,next(e for e in captured if e["source"]==s))
                             for s in ("eastmoney","tencent","sina")]
    for receipt in (primary,recent,sina):
        receipt.verify_request()
    raw, archive_hash = read_reference(args.archive,args.raw_csv)
    (out/"518880_raw_reference.csv").write_bytes(raw)
    baseline = from_archive(raw)
    if max(baseline)!=ARCHIVE_THROUGH:
        raise ValueError("unexpected Round 8 archive cutoff")
    long = {}
    hist = None
    window_checks = []
    for event in windows:
        receipt = Receipt.read(capture_dir,event)
        receipt.verify_request()
        if receipt.payload is None:
            raise RuntimeError(f"Tencent history request failed: {event.get('error')}")
        start,end = iso_day(event["start"]),iso_day(event["end"])
        dataset = from_tencent(receipt.payload)
        window = {d:p for d,p in dataset.items() if start<=d<=end}
        if not window or long.keys() & window.keys():
            raise ValueError("empty window or overlapping assigned slices")
        long.update(window)
        window_checks.append(dict(start=start,end=end,returned=len(dataset),
                                  retained=len(window),clipped=len(dataset)-len(window),
                                  first=min(window),last=max(window),sha256=receipt.sha256))
        if start<=date(2020,8,21)<=end:
            hist = receipt
    sinadata = {d:p for d,p in from_sina(sina.payload).items() if d<=ARCHIVE_THROUGH}
    short = from_tencent(recent.payload)
    short_closed = {d:p for d,p in short.items() if d<=ARCHIVE_THROUGH}
    recent_primary = {d:p for d,p in baseline.items() if d>=min(short_closed)}
    reports = {
        "eastmoney_archive_vs_tencent_full":summarize(baseline,long),
        "eastmoney_archive_vs_sina_full":summarize(baseline,sinadata),
        "tencent_vs_sina_full":summarize(long,sinadata),
        "eastmoney_archive_vs_tencent_recent":summarize(recent_primary,short_closed),
    }
    cmp = []
    for day in sorted(baseline.keys()|long.keys()|sinadata.keys()):
        em, tx, si = baseline.get(day),long.get(day),sinadata.get(day)
        cmp.append(dict(date=day,eastmoney_archive=em,tencent=tx,sina=si,
                        tencent_minus_eastmoney=tx-em if tx is not None and em is not None else None,
                        sina_minus_eastmoney=si-em if si is not None and em is not None else None,
                        all_match=em is not None and em==tx==si))
    fields = list(cmp[0])
    write_csv(out/"overlap_all.csv",cmp,fields)
    write_csv(out/"historical_conflicts.csv",[r for r in cmp if not r["all_match"]],fields)
    write_csv(out/"tencent_window_coverage.csv",window_checks,list(window_checks[0]))

    before = fingerprint(PROTECTED.read_bytes()) if PROTECTED.is_file() else None
    use_asof = request_clock((primary,recent))
    current = ShadowStore(out/"actual_shadow.db")
    current.seed(raw,ARCHIVE_THROUGH)
    actual_report = current.review("captured_live_requests",use_asof,ARCHIVE_THROUGH,
                                   [ARCHIVE_THROUGH],primary,recent)
    force_unavailable = Receipt("eastmoney",None,"INJECTED transport failure for test")
    history = ShadowStore(out/"historical_gap_shadow.db")
    history.seed(raw,REPLAY_THROUGH)
    expected = sorted(d for d in baseline if REPLAY_THROUGH<d<=ARCHIVE_THROUGH)
    backfill = history.review("historical_backfill_simulated_primary_down",use_asof,ARCHIVE_THROUGH,
                              expected,force_unavailable,recent)
    # Use the observed 2020 conflict as a validation scenario with historical
    # responses retrieved during this audit. It is not a 2020 forward run.
    last_2020 = date(2020,8,28)
    conflict = current.review("observed_2020_conflict",request_clock((hist,recent)),last_2020,
                              [last_2020],force_unavailable,hist)
    stores = {"actual":verify_db(current,baseline),
              "historical_test":verify_db(history,{d:p for d,p in baseline.items() if d<=REPLAY_THROUGH})}
    candidates = [dict(zip(("date","close","provider","raw_sha256"),r))
                  for r in history.db.execute("SELECT day,close,source,sha256 FROM candidates ORDER BY day")]
    write_csv(out/"quarantined_historical_backfill.csv",candidates,
              ["date","close","provider","raw_sha256"])
    actual_report["test_kind"] = "ACTUAL HTTP RESPONSES"
    backfill["test_kind"] = "ARCHIVED PRICES AND INJECTED PRIMARY TRANSPORT FAILURE"
    conflict["test_kind"] = "OBSERVED HISTORICAL PRICE CONFLICT, FAILURE INJECTED"
    transport = {"primary":captured[[x["source"] for x in captured].index("eastmoney")],
                 "backup":captured[[x["source"] for x in captured].index("tencent")]}
    after = fingerprint(PROTECTED.read_bytes()) if PROTECTED.is_file() else None
    recent_comparison = reports["eastmoney_archive_vs_tencent_recent"]
    backfill_matches_archive = all(baseline[iso_day(r["date"])]==short_closed[iso_day(r["date"])]
                                   for r in candidates)
    passed = (
        not recent_comparison["conflicts"] and not recent_comparison["missing_dates"]
        and not recent_comparison["extra_dates"] and recent_comparison["common"]>=10
        and not reports["eastmoney_archive_vs_tencent_full"]["missing_dates"]
        and not reports["eastmoney_archive_vs_tencent_full"]["extra_dates"]
        and actual_report["status"] in {"BACKUP_QUARANTINE","PRIMARY_QUARANTINE"}
        and backfill["status"]=="BACKUP_QUARANTINE" and len(candidates)==len(expected)
        and backfill_matches_archive
        and conflict["status"]=="HOLD_PRICE_CONFLICT" and conflict["new_candidates"]==0
        and before==after
    )
    result = dict(shadow_acceptance_passed=passed,production_order_gate="HOLD",
                  archive_zip_sha256=archive_hash,archive_raw_sha256=fingerprint(raw),
                  capture_clock=use_asof.astimezone(SHANGHAI).isoformat(),
                  cutoff=ARCHIVE_THROUGH,comparisons=reports,transport=transport,
                  actual=actual_report,simulated_backfill=backfill,
                  backfill_matches_archive=backfill_matches_archive,observed_conflict=conflict,
                  sqlite=stores,protected_db=dict(checked=before is not None,before=before,after=after,
                                                   unchanged=before==after),
                  akshare_version=importlib.metadata.version("akshare"))
    write_json(out/"acceptance.json",result)
    current.db.close()
    history.db.close()
    print(dump({k:result[k] for k in ("shadow_acceptance_passed","capture_clock","cutoff","comparisons",
                                     "actual","simulated_backfill","observed_conflict","sqlite")}))
    if not passed:
        raise SystemExit(1)


if __name__=="__main__":
    main()
