import csv
from datetime import date, datetime, timedelta
from decimal import Decimal
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from quote_shadow import (Receipt, SHANGHAI, ShadowStore, TENCENT, from_tencent, normalize)


def dayseq():
    day = date(2026,11,9)
    while True:
        if day.weekday()<5:
            yield day
        day += timedelta(days=1)


def baseline_payload(days):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["日期","开盘","收盘","最高","最低"])
    for day in days:
        writer.writerow([day,"7.001","7.001","7.100","7.000"])
    return buf.getvalue().encode("utf-8")


def data_rows(days, prices=None):
    prices = prices or {}
    return [[str(day),"7.001",prices.get(day,"7.001"),"7.100","7.000","100"]
            for day in days]


def tencent(days, prices=None, symbol="sh518880", field="day", url="", received_at=""):
    payload = dict(code=0,data={symbol:{field:data_rows(days,prices)}})
    return Receipt("tencent",json.dumps(payload).encode(),url=url,received_at=received_at)


def eastmoney(days, prices=None):
    payload = dict(rc=0,data={"code":"518880","market":1,
                              "klines":[",".join(x) for x in data_rows(days,prices)]})
    return Receipt("eastmoney",json.dumps(payload).encode())


DOWN_PRIMARY = Receipt("eastmoney",None,"transport failed")
DOWN_BACKUP = Receipt("tencent",None,"transport failed")


class ShadowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db_path=Path(self.tmp.name)/"shadow.db"
        self.store=ShadowStore(self.db_path)
        days=dayseq()
        self.days=[next(days) for _ in range(18)]
        self.old,self.new=self.days[:15],self.days[15:]
        self.cutoff=self.new[-1]
        self.asof=datetime.combine(self.cutoff+timedelta(days=3),datetime.min.time(),SHANGHAI)
        self.store.seed(baseline_payload(self.old), self.old[-1])

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def review(self,primary=DOWN_PRIMARY,backup=None):
        if backup is None:
            backup=tencent(self.days)
        return self.store.review("first",self.asof,self.cutoff,self.new,primary,backup)

    def test_primary_failure_records_backup_only_as_candidates(self):
        report=self.review()
        self.assertEqual(report["status"],"BACKUP_QUARANTINE")
        self.assertEqual(report["order_gate"],"HOLD")
        self.assertEqual(report["new_candidates"],3)
        rows=self.store.db.execute("SELECT provider.source, c.sha256, c.verified_for_orders "
                                   "FROM candidates c JOIN receipts provider "
                                   "ON provider.run_id=c.run_id AND provider.source=c.source").fetchall()
        self.assertEqual(rows,[("tencent",tencent(self.days).sha256,0)]*3)
        self.assertEqual(self.store.baseline(),{d:Decimal("7.001") for d in self.old})

    def test_primary_healthy_or_recovered_is_preferred(self):
        self.assertEqual(self.review(primary=eastmoney(self.days))["selected_source"],"eastmoney")

    def test_valid_primary_with_missing_session_switches_whole_batch(self):
        report=self.review(primary=eastmoney([d for d in self.days if d!=self.new[1]]))
        self.assertEqual(report["missing"]["eastmoney"],[self.new[1]])
        self.assertEqual(self.store.db.execute("SELECT DISTINCT source FROM candidates").fetchall(),
                         [("tencent",)])

    def test_one_tick_archive_conflict_holds_even_with_transport_failure(self):
        result=self.review(backup=tencent(self.days,{self.old[-1]:"7.002"}))
        self.assertEqual(result["status"],"HOLD_PRICE_CONFLICT")
        self.assertEqual(result["new_candidates"],0)

    def test_conflict_on_new_date_between_live_sources_holds(self):
        result=self.review(primary=eastmoney(self.days),
                           backup=tencent(self.days,{self.new[-1]:"7.002"}))
        self.assertEqual(result["status"],"HOLD_PRICE_CONFLICT")

    def test_missing_middle_session_is_not_filled_by_carry_forward(self):
        result=self.review(backup=tencent([d for d in self.days if d!=self.new[1]]))
        self.assertEqual(result["status"],"HOLD_MISSING_SESSION")
        self.assertEqual(result["missing"]["tencent"],[self.new[1]])
        self.assertEqual(result["new_candidates"],0)

    def test_both_sources_down_hold(self):
        self.assertEqual(self.review(backup=DOWN_BACKUP)["status"],"HOLD_MISSING_SESSION")

    def test_date_coverage_without_recent_overlap_holds(self):
        self.assertEqual(self.review(backup=tencent(self.old[-2:]+self.new))["status"],
                         "HOLD_INSUFFICIENT_OVERLAP")

    def test_stale_backup_holds(self):
        self.assertEqual(self.review(backup=tencent(self.old))["status"],"HOLD_MISSING_SESSION")

    def test_wrong_symbol_and_adjusted_series_are_invalid(self):
        for response in (tencent(self.days,symbol="sh518800"),tencent(self.days,field="qfqday")):
            with self.subTest(response=response):
                with self.assertRaises(ValueError):
                    from_tencent(response.payload)

    def test_adjusted_request_rejected_even_if_payload_looks_raw(self):
        receipt=tencent(self.days,url=TENCENT+"?param=sh518880,day,2026-11-01,2026-12-04,110,qfq")
        self.assertEqual(self.review(backup=receipt)["status"],"HOLD_INVALID_BACKUP")

    def test_empty_bars_hold(self):
        self.assertEqual(self.review(backup=tencent([]))["status"],"HOLD_INVALID_BACKUP")

    def test_corrupted_primary_payload_does_not_silently_fall_back(self):
        self.assertEqual(self.review(primary=Receipt("eastmoney",b"<html>"))["status"],
                         "HOLD_INVALID_PRIMARY")

    def test_intraday_bar_later_than_cutoff_never_stored(self):
        future=self.cutoff+timedelta(days=1)
        while future.weekday()>=5:
            future+=timedelta(days=1)
        result=self.review(backup=tencent(self.days+[future]))
        self.assertEqual(result["discarded_future"]["tencent"],[future])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM candidates WHERE day=?",
                                              (str(future),)).fetchone()[0],0)

    def test_same_day_cutoff_and_future_receipt_are_rejected(self):
        with self.assertRaises(ValueError):
            self.store.review("same_day",datetime.combine(self.cutoff,datetime.min.time(),SHANGHAI),
                              self.cutoff,self.new,DOWN_PRIMARY,tencent(self.days))
        with self.assertRaises(ValueError):
            self.review(backup=tencent(self.days,received_at=(self.asof+timedelta(hours=1)).isoformat()))

    def test_unexpected_date_not_in_supplied_session_list_holds(self):
        result=self.store.review("unexpected",self.asof,self.cutoff,self.new[1:],
                                 DOWN_PRIMARY,tencent(self.days))
        self.assertEqual(result["status"],"HOLD_UNEXPECTED_SESSION")

    def test_duplicate_batch_cannot_duplicate_or_promote_candidates(self):
        self.review()
        with self.assertRaises(sqlite3.IntegrityError):
            self.review()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute("UPDATE candidates SET verified_for_orders=1")
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM candidates").fetchone()[0],3)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute("DELETE FROM baseline")

    def test_duplicate_session_invalid_price_and_bad_ohlc_are_rejected(self):
        day=str(self.old[0])
        for invalid in ([(day,7,7,8,6)]*2,[(day,7,"NaN",8,6)],[(day,7,8,7,6)]):
            with self.assertRaises(ValueError):
                normalize(invalid)

    def test_existing_database_path_is_rejected(self):
        with self.assertRaises(FileExistsError):
            ShadowStore(self.db_path)


if __name__ == "__main__":
    unittest.main()
