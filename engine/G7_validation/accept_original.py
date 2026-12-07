"""Recoverable G7 acceptance against the original E1, E5 and Stage 8F books."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from itertools import groupby
import json
from pathlib import Path
import os
import shutil
import sqlite3
import subprocess
import sys
import zipfile

import numpy as np
import pandas as pd

from replay_engine import ROOT
from run_validation import cde as toolkit, differences, ledger_from_db, stamp, write_json
from stage8f_accounting import OriginalFReplay


NAMES = ("Gold_Stage8G_Hotfix.zip", "downloads_round8.zip",
         "Gold_Stage8_CDE_Results.zip", "Gold_Stage8F_Results.zip")
MODELS = ("A", "B", "C", "fixed70", "hold")
CAPITAL = 100000
START, END = pd.Timestamp("2017-11-13"), pd.Timestamp("2026-11-23")
PROTECTED = Path(os.environ.get("GOLD_PROTECTED_DB", str(ROOT / ".local/protected-db-unconfigured")))


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dated(path, column="Date"):
    return pd.read_csv(path, parse_dates=[column]).set_index(column)


def unpack(path, dest):
    dest.mkdir()
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise ValueError(f"Bad ZIP CRC: {path.name}")
        for member in archive.infolist():
            target = (dest / member.filename).resolve()
            if not target.is_relative_to(dest.resolve()):
                raise ValueError(f"Unsafe archive member: {member.filename}")
        archive.extractall(dest)
        return [
            dict(name=m.filename, bytes=m.file_size,
                 sha256=hashlib.sha256(archive.read(m)).hexdigest())
            for m in archive.infolist() if not m.is_dir()
        ]


def archive_inputs(args, out):
    paths = [ROOT / "inputs/archives" / name for name in NAMES[:2]] + [args.cde, args.stage_f]
    folder = out / "original_archives"
    folder.mkdir()
    manifest = []
    for name, path in zip(NAMES, paths):
        with zipfile.ZipFile(path) as archive:
            if archive.testzip() is not None:
                raise ValueError(f"Bad ZIP CRC: {path}")
        target = folder / name
        shutil.copyfile(path, target)
        manifest.append(dict(name=name, original_path=str(path), bytes=target.stat().st_size,
                             sha256=sha256(target), crc="ok"))
    write_json(out / "input_manifest.json", manifest)
    return [folder / name for name in NAMES]


def run_logged(command, cwd, log):
    result = subprocess.run(command, cwd=cwd, capture_output=True, encoding="utf-8",
                            errors="replace")
    log.write_text(f"COMMAND {command!r}\nEXIT {result.returncode}\n"
                   f"{result.stdout}\n{result.stderr}", encoding="utf-8")
    result.check_returncode()


def stage_cde(cde, zip_path, out, old):
    work = out / "cde_rerun"
    work.mkdir()
    for filename in ("run_uploaded.py", "engine.py", "compare.py", "central_bank.csv",
                     "frozen_parameters.json"):
        shutil.copy2(cde / filename, work)
    if old is None:
        # The original early series feeds only the overlap diagnostic. Recover its
        # archived intersection, sufficient for the diagnostic's exact row coverage.
        old = work / "old_overlap_only.csv"
        dated(cde / "overlap.csv")["old"].rename("Close").to_csv(old)
    run_logged([sys.executable, "-X", "utf8", "run_uploaded.py", "--zip",
                str(zip_path), "--old", str(old)], work, out / "cde_source_run.log")
    return work


def stage_f(f_dir, out):
    work = out / "f_rerun"
    work.mkdir()
    shutil.copytree(f_dir / "inputs", work / "inputs")
    shutil.copy2(f_dir / "run.py", work)
    run_logged([sys.executable, "-X", "utf8", "run.py"], work, out / "f_source_run.log")
    return work


def compare_frame(reference, actual, name, atol=1e-10):
    """Full table comparison after parsing persisted CSV representation."""
    if list(reference.columns) != list(actual.columns) or reference.shape != actual.shape:
        return dict(book=name, rows=len(reference), passed=False, failure="columns or shape differ")
    worst = 0.0
    bad = 0
    for column in reference.columns:
        expected, found = reference[column], actual[column]
        if pd.api.types.is_numeric_dtype(expected) and pd.api.types.is_numeric_dtype(found):
            x, y = expected.to_numpy(float), found.to_numpy(float)
            match = np.isclose(x, y, rtol=0, atol=atol, equal_nan=True)
            finite = np.isfinite(x) & np.isfinite(y)
            if finite.any():
                worst = max(worst, float(np.abs(x[finite] - y[finite]).max()))
        else:
            match = expected.fillna("").to_numpy() == found.fillna("").to_numpy()
        bad += int((~match).sum())
    return dict(book=name, rows=len(reference), compared_cells=reference.size, failures=bad,
                max_numeric_error=worst, passed=bad == 0)


def verify_reruns(cde, cde_run, f, f_run, out):
    checks = []
    for prefix in ("E1_synthetic", "E5_etf_local"):
        for model in MODELS:
            names = [f"{prefix}_{model}_ledger.csv"]
            if model in ("A", "B", "C"):
                names.append(f"{prefix}_{model}_orders.csv")
            for name in names:
                checks.append(compare_frame(pd.read_csv(cde/name), pd.read_csv(cde_run/name), name))
    for name in ("metrics.csv", "matched.csv", "periods.csv", "overlap.csv", "etf_diagnostics.csv"):
        checks.append(compare_frame(pd.read_csv(cde/name), pd.read_csv(cde_run/name), f"CDE/{name}", 1e-8))
    for archived in sorted((cde/"normalized").glob("*.csv")):
        checks.append(compare_frame(pd.read_csv(archived),
                                    pd.read_csv(cde_run/"normalized"/archived.name),
                                    f"normalized/{archived.name}"))
    for name in ("metrics.csv", "base.csv", *(f"ledger_{m}.csv" for m in MODELS)):
        checks.append(compare_frame(pd.read_csv(f/name), pd.read_csv(f_run/name), f"F/{name}", 1e-6))
    for model in MODELS:
        f_target = pd.read_csv(f/"inputs"/f"{model}.csv")
        e5 = pd.read_csv(cde/f"E5_etf_local_{model}_ledger.csv")[["Date", "target"]]
        checks.append(compare_frame(e5, f_target, f"F targets inherited from E5/{model}"))
    checks.append(compare_frame(pd.read_csv(f/"inputs/price.csv"),
                                pd.read_csv(cde/"normalized/518880_raw.csv").query(
                                    "'2017-11-13' <= Date <= '2026-11-23'").reset_index(drop=True),
                                "F prices inherited from 518880 raw"))
    pd.DataFrame(checks).to_csv(out/"original_source_checks.csv", index=False)
    return checks


def load_market(cde_normalized):
    bars = {k: dated(cde_normalized/f"{n}.csv").Close for k,n in
            (("XAUUSD", "XAUUSD"), ("Au99.99", "Au9999"), ("518880", "518880_raw"),
             ("USDCNY", "USDCNY"))}
    mark_fx = bars["USDCNY"].reindex(bars["XAUUSD"].index, method="ffill",
                                    tolerance=pd.Timedelta(days=14))
    bars["SYN_CNY"] = (bars["XAUUSD"] * mark_fx / 31.1034768).dropna()
    return bars


def export_weekly_factors(bars, cde_run, out):
    """Expose original date-label inputs and weekly factor/order lineage."""
    fx = bars["USDCNY"].copy()
    fx.index += pd.Timedelta(days=7)
    gold = bars["XAUUSD"]
    cny_signal = (gold*fx.reindex(gold.index, method="ffill",
                                tolerance=pd.Timedelta(days=14))/31.1034768).dropna()
    sge = bars["Au99.99"]
    cb = pd.read_csv(cde_run/"central_bank.csv", parse_dates=["period"])
    weekly = []
    for branch, prices, trend, label in (
        ("GLOBAL", cny_signal, gold.reindex(cny_signal.index), "E1_synthetic"),
        ("CNY", sge, sge, "E5_etf_local"),
    ):
        factors = toolkit.raw_signals(prices, trend, cb)
        for model in ("A", "B", "C"):
            filename = f"{label}_{model}_orders.csv"
            orders = pd.read_csv(cde_run/filename, parse_dates=["signal_date","fill_date"])
            joined = orders.join(factors[["A","B","gate"]], on="signal_date")
            joined["branch"] = branch
            joined["model"] = model
            joined["T"] = joined.B/joined.A
            joined["V"] = joined.A
            joined["M"] = joined.gate.fillna(1.)
            joined["raw_tactical"] = factors[model].reindex(joined.signal_date).to_numpy()
            joined["confirmed_tactical"] = (joined.target-.3)/.7
            weekly.append(joined.drop(columns=["A","B","gate"]))
    pd.concat(weekly, ignore_index=True).to_csv(out/"recomputed_weekly_factors.csv", index=False)


def make_plan_targets(cde_run, model, branch):
    label = "E1_synthetic" if branch == "GLOBAL" else "E5_etf_local"
    targets = dated(cde_run / f"{label}_{model}_ledger.csv").target
    schedule = {}
    if model in ("A", "B", "C"):
        orders = pd.read_csv(cde_run/f"{label}_{model}_orders.csv",
                             parse_dates=["signal_date", "fill_date"])
        schedule = {o.fill_date: o.signal_date.to_period("W-FRI").end_time.normalize()
                    + pd.Timedelta(days=1)
                    for o in orders.itertuples()}
    return targets, schedule


def market_clock(asset, day):
    return stamp(day, {"XAUUSD":24, "SYN_CNY":24, "Au99.99":7.5, "518880":7}[asset])


def run_sqlite(bars, cde_run, out):
    path = out / "g7_original_compatibility.db"
    replay = OriginalFReplay(path)
    created = stamp(START - pd.Timedelta(days=1))
    events, accounts = [], {}
    with replay.tx("historical input calendar"):
        replay.db.execute("INSERT INTO replay_meta VALUES(?,?)",
                          ("mode", "HISTORICAL_ORIGINAL_E1_E5_F_RESEARCH_ASSUMPTIONS"))
        for asset in ("XAUUSD", "Au99.99", "SYN_CNY", "518880"):
            window = bars[asset].loc[START-pd.Timedelta(days=400):END]
            replay.calendar(asset, [market_clock(asset, day) for day in window.index])
            for day, price in window.items():
                clock = market_clock(asset, day)
                replay.snapshot(asset, clock, clock, float(price),
                                "ARCHIVED_HISTORICAL_CLOSE_ASSUMED_AVAILABILITY", clock)
    schedules = []
    for family, branch, asset, signal_asset in (
        ("E1", "GLOBAL", "SYN_CNY", "XAUUSD"), ("E5", "CNY", "518880", "Au99.99"),
        ("F2", "CNY", "518880", "Au99.99"), ("F0", "CNY", "518880", "Au99.99"),
    ):
        for model in MODELS:
            account = f"{family}_{model.upper()}"
            accounts[account] = (family, branch, model)
            targets, schedule = make_plan_targets(cde_run, model, branch)
            if family.startswith("F"):
                replay.setup_original_f(account, created, .02 if family == "F2" else 0.0)
            else:
                replay.setup_profile(account, asset, "CONTINUOUS_EXACT", created)
            for day, target in targets.dropna().items():
                observe_day = schedule.get(day, day.to_period("W-FRI").start_time)
                observed = created if day == START else stamp(observe_day, 12)
                due = market_clock(asset, day)
                schedules.append(dict(account=account, date=day, observed=observed,
                                      due=due, target=target))
                events.append((observed, 0, account, asset, signal_asset, due, float(target)))
            for day in targets.index:
                clock = market_clock(asset, day)
                events.append((clock, 1, account, asset, signal_asset, clock, None))
    pd.DataFrame(schedules).to_csv(out/"replayed_order_schedule.csv", index=False)
    events.sort()
    for clock, group in groupby(events, key=lambda event: event[0]):
        with replay.tx("historical replay clock"):
            for _, kind, account, asset, signal_asset, due, target in group:
                if kind == 0:
                    evidence = replay.one("""SELECT id FROM snapshots WHERE asset=? AND available_at<=?
                        ORDER BY close_at DESC LIMIT 1""", (signal_asset, clock))[0]
                    order = replay.signal(account, clock, target, [evidence], clock)
                    if replay.one("SELECT due FROM orders WHERE id=?", (order,))[0] != due:
                        raise AssertionError(f"calendar mismatch for {account} due {due}")
                    continue
                snapshot = replay.one("SELECT id FROM snapshots WHERE asset=? AND close_at=?",
                                      (asset, clock))[0]
                if account.startswith(("F0_", "F2_")):
                    replay.accept_f_session(account, snapshot, clock)
                    continue
                order = replay.db.execute("SELECT id FROM orders WHERE account=? AND due=?",
                                          (account, clock)).fetchone()
                if order:
                    replay.execute(order[0], snapshot, clock)
                replay.mark(account, snapshot, clock)
    for table in ("orders", "signals", "fills", "cash_events", "nav", "events"):
        pd.read_sql_query(f"SELECT * FROM {table}", replay.db).to_csv(out/f"replay_{table}.csv",
                                                                   index=False)
    counts = {t: replay.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ("accounts", "orders", "fills", "nav", "cash_events")}
    checks = run_db_checks(replay.db)
    replay.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    replay.close()
    write_json(out/"sqlite_checks.json", checks)
    return path, accounts, counts, checks


def run_db_checks(connection):
    queries = {
        "sqlite integrity": "PRAGMA integrity_check",
        "foreign keys": "PRAGMA foreign_key_check",
        "no future fill": """SELECT count(*) FROM fills f JOIN orders o ON f.order_id=o.id
           JOIN snapshots p ON p.id=f.snapshot JOIN signals s ON o.signal=s.id
           WHERE p.available_at>f.at OR o.due!=p.close_at OR f.at<o.due OR s.observed>=o.due""",
        "every planned order has a valuation at its due and terminal state":
            """SELECT count(*) FROM orders o LEFT JOIN nav n ON n.account=o.account AND n.close_at=o.due
               WHERE n.account IS NULL OR COALESCE((SELECT state FROM events WHERE order_id=o.id
                 ORDER BY seq DESC LIMIT 1), '') NOT IN ('SETTLED','SKIPPED')""",
        "fill matches terminal state": """SELECT count(*) FROM orders o WHERE
           ((SELECT state FROM events WHERE order_id=o.id ORDER BY seq DESC LIMIT 1)='SETTLED')
           <> EXISTS(SELECT 1 FROM fills f WHERE f.order_id=o.id)""",
        "positions funded": """SELECT count(*) FROM nav WHERE CAST(cash AS REAL)<-1e-7
           OR CAST(units AS REAL)<0""",
        "net asset identity": """SELECT count(*) FROM nav n JOIN snapshots p ON n.snapshot=p.id
           WHERE abs(n.value - n.cash - n.units*p.price)>1e-7""",
        "F100 lots": """SELECT count(*) FROM fills f JOIN orders o ON f.order_id=o.id
           WHERE (o.account LIKE 'F0_%' OR o.account LIKE 'F2_%') AND CAST(qty AS REAL)%100<>0""",
    }
    results = []
    for name, query in queries.items():
        items = [tuple(x) for x in connection.execute(query)]
        expected = [("ok",)] if name=="sqlite integrity" else [] if name=="foreign keys" else [(0,)]
        results.append(dict(check=name, passed=items==expected, observed=items))
    return results


def continuous_book(path, prices):
    ref = dated(path)
    ref[["nav", "cash", "units", "fee", "trade"]] *= CAPITAL
    ref["qty"] = ref.units.diff().fillna(ref.units.iloc[0])
    ref["state"] = np.where(ref.target.notna(), "SETTLED", "NO_ORDER")
    ref["fill_price"] = prices.reindex(ref.index).where(ref.target.notna(), 0)
    return ref


def f_book(frame, targets, price, rate):
    ref = frame.rename(columns={"trade_units": "qty"}).assign(target=targets)
    days = ref.index.to_series().diff().dt.days.fillna(0)
    previous = ref.cash.shift().fillna(CAPITAL)
    ref["interest"] = previous*((1+rate)**(days/365.25)-1)
    ref["state"] = np.where(ref.qty.ne(0), "SETTLED",
                            np.where(ref.target.notna(), "SKIPPED", "NO_ORDER"))
    ref["fill_price"] = ((previous+ref.interest-ref.cash-ref.fee) /
                         ref.qty.replace(0, np.nan)).fillna(0)
    ref["mark"] = price.reindex(ref.index)
    return ref


def load_f_sim(path):
    import runpy
    return runpy.run_path(str(path), run_name="g7_reference")["sim"]


def compare_ledgers(path, accounts, cde, f, bars, out):
    rows, summary = [], []
    sim = load_f_sim(f/"run.py")
    price = dated(f/"inputs/price.csv").Close
    days = price.index.to_series().diff().dt.days.fillna(0).to_numpy(float)
    with sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True) as con:
        for account,(family,branch,model) in accounts.items():
            compat = ledger_from_db(path, account, branch)
            market = bars["SYN_CNY" if branch=="GLOBAL" else "518880"]
            if family in ("E1", "E5"):
                prefix = "E1_synthetic" if family=="E1" else "E5_etf_local"
                reference = continuous_book(cde/f"{prefix}_{model}_ledger.csv", market)
                source = "ARCHIVED_ORIGINAL_CDE_LEDGER"
            else:
                targets = dated(f/"inputs"/f"{model}.csv").target
                if family=="F2":
                    frame = dated(f/f"ledger_{model}.csv")
                    source = "ARCHIVED_ORIGINAL_F_BASELINE_LEDGER"
                else:
                    _, values = sim(price.to_numpy(float), days, targets.to_numpy(float),
                                    CAPITAL, .00025, 5., .0005, .03, 0.)
                    frame = pd.DataFrame(values, index=price.index, columns=[
                        "nav", "cash", "units", "fee", "trade_units", "slippage_cost", "weight"])
                    source = "ORIGINAL_F_SOURCE_RERUN_ZERO_CASH"
                reference = f_book(frame, targets, price, .02 if family=="F2" else 0.)
                interest = pd.read_sql_query("SELECT close_at,interest FROM cash_events WHERE account=?",
                                             con, params=(account,))
                interest.index = pd.to_datetime(interest.close_at, utc=True).dt.tz_localize(None).dt.normalize()
                compat["interest"] = pd.to_numeric(interest.interest).reindex(compat.index)
            name = "compatible_vs_" + source
            diffs = differences(reference, compat, account, name)
            if family.startswith("F"):
                for day in reference.index.intersection(compat.index):
                    x, y = reference.at[day, "interest"], compat.at[day, "interest"]
                    if not np.isclose(x,y,rtol=0,atol=1e-7):
                        diffs.append(dict(comparison=name,account=account,date=day,field="interest",
                                          reference=x,actual=y,delta=y-x))
            summary.append(dict(account=account,source=source,days=len(reference),
                                orders=int(reference.target.notna().sum()),
                                fills=int(reference.qty.abs().gt(1e-10).sum()),
                                total_differences=len(diffs),
                                max_nav_error=float((reference.nav-compat.nav).abs().max())))
            rows.extend(diffs)
            reference.to_csv(out/f"comparison_reference_{account}.csv", index_label="date")
            if family in ("E1", "F0"):
                native = ledger_from_db(ROOT/"outputs/final_audit/g56_native.db",
                                        f"{branch}_{model.upper()}", branch)
                rows.extend(differences(reference, native, account,
                                        "native_G56_vs_" + source))
    columns = ["comparison","account","date","field","reference","actual","delta"]
    diffs = pd.DataFrame(rows, columns=columns)
    diffs.to_csv(out/"original_ledger_differences.csv", index=False)
    diffs.sort_values("date", kind="stable").groupby(["comparison","account"], sort=False).head(1).to_csv(
        out/"original_first_differences.csv", index=False)
    pd.DataFrame(summary).to_csv(out/"original_ledger_summary.csv", index=False)
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cde", type=Path, required=True)
    parser.add_argument("--stage-f", type=Path, required=True)
    parser.add_argument("--stage5-old", type=Path)
    parser.add_argument("--run-name", required=True)
    args = parser.parse_args()
    if Path(args.run_name).name != args.run_name:
        raise ValueError("run name must be a single directory name")
    out = ROOT/"outputs"/args.run_name
    out.mkdir(exist_ok=False)
    before = sha256(PROTECTED) if PROTECTED.is_file() else None
    _, raw, cde_zip, f_zip = archive_inputs(args, out)
    cde, f_root = out/"cde_original", out/"f_original"
    write_json(out/"original_members.json", {"CDE":unpack(cde_zip,cde), "F":unpack(f_zip,f_root)})
    f = f_root/"stage8F"
    frozen = json.loads((cde/"frozen_parameters.json").read_text(encoding="utf-8"))
    hotfix = json.loads((ROOT/"inputs/Gold_Stage8G_Hotfix/frozen_reference.json").read_text())
    if frozen != hotfix:
        raise AssertionError("Frozen parameters differ")
    print("Original archives passed CRC and frozen parameters agree.", flush=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        cde_task = pool.submit(stage_cde, cde, raw, out, args.stage5_old)
        f_task = pool.submit(stage_f, f, out)
        cde_run, f_run = cde_task.result(), f_task.result()
    checks = verify_reruns(cde,cde_run,f,f_run,out)
    print("Archive vs source comparison:",sum(c["passed"] for c in checks),"/",len(checks),flush=True)
    bars = load_market(cde_run/"normalized")
    export_weekly_factors(bars,cde_run,out)
    path, accounts, counts, db_checks = run_sqlite(bars,cde_run,out)
    print("Independent SQLite replay:",counts,flush=True)
    ledger = compare_ledgers(path,accounts,cde,f,bars,out)
    after = sha256(PROTECTED) if PROTECTED.is_file() else None
    summary = dict(original_ledger_acceptance_passed=all(c["passed"] for c in checks+db_checks)
                   and all(a["total_differences"]==0 for a in ledger) and before==after,
                   original_sources=checks, sqlite_counts=counts, sqlite_checks=db_checks,
                   ledgers=ledger, protection=dict(sha256_before=before, sha256_after=after,
                                                   checked=before is not None, unchanged=before==after),
                   cde_stage5_old_source="supplied original" if args.stage5_old else "archived overlap only",
                   historical_timing="assumptions; not point-in-time or actual transactions",
                   python=sys.version)
    write_json(out/"acceptance_summary.json", summary)
    print("Archived E1/E5/F ledger acceptance:",summary["original_ledger_acceptance_passed"])
    if not summary["original_ledger_acceptance_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
