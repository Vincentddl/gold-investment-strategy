"""Unit tests for G8 V2 execution & shadow enhancements."""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = ROOT / "tools"
for p in (Path(__file__).resolve().parent, TOOLS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from enhanced_engine import EnhancedIntegrated  # noqa: E402
from weekly_assistant import build_action_card, run_demo  # noqa: E402


def utc_iso(day: date, hour: int, minute: int = 0) -> str:
    return datetime.combine(day, time(hour, minute), timezone.utc).isoformat()


class TestG8Enhanced(unittest.TestCase):
    def _seed_uptrend_db(
        self,
        db_path: Path,
        start_sat: date,
        *,
        capital: str = "100000",
        holiday_range: tuple[date, date] | None = None,
        max_premium_retries: int = 2,
        lot_rounding: str = "nearest",
        max_effective_fee_rate: str = "0.0015",
        max_adverse_buy_gap: str = "0.030",
    ):
        eng = EnhancedIntegrated(db_path)
        eng.setup_enhanced(
            "CNY",
            capital,
            utc_iso(start_sat - timedelta(days=1), 0),
            cash_annual_rate="0.020",
            max_buy_premium="0.010",
            max_premium_retries=max_premium_retries,
            lot_rounding=lot_rounding,
            max_effective_fee_rate=max_effective_fee_rate,
            max_adverse_buy_gap=max_adverse_buy_gap,
        )
        weekdays = []
        cur = start_sat - timedelta(days=360)
        end = start_sat + timedelta(days=45)
        while cur <= end:
            in_holiday = holiday_range and (holiday_range[0] <= cur <= holiday_range[1])
            if cur.weekday() < 5 and not in_holiday:
                weekdays.append(cur)
            cur += timedelta(days=1)
        eng.calendar("Au99.99", [utc_iso(d, 7, 30) for d in weekdays])
        eng.calendar("518880", [utc_iso(d, 7, 0) for d in weekdays])
        return eng, weekdays

    def test_holiday_week_preserves_two_week_confirmation(self):
        start_sat = date(2025, 1, 25)
        with TemporaryDirectory() as tmp:
            eng, weekdays = self._seed_uptrend_db(
                Path(tmp) / "holiday.db",
                start_sat,
                holiday_range=(date(2025, 1, 27), date(2025, 1, 31)),
            )
            with closing(eng):
                idx = 0
                sat1 = utc_iso(start_sat, 12, 0)
                while idx < len(weekdays) and weekdays[idx] <= start_sat:
                    d = weekdays[idx]
                    eng.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), f"{600 + idx * 0.5:.2f}", "SGE", sat1)
                    idx += 1
                w1 = eng.weekly_enhanced("CNY", sat1, sat1)
                self.assertEqual(w1["status"], "OK")
                self.assertEqual(w1["models"]["B"]["u"], 0)

                sat2 = utc_iso(start_sat + timedelta(days=7), 12, 0)
                self.assertEqual(eng.weekly_enhanced("CNY", sat2, sat2)["status"], "HOLD_CALENDAR_UNVERIFIED")
                eng.add_holiday_week("Au99.99", sat2, sat2, "official-calendar-fixture", sat2)
                w2 = eng.weekly_enhanced("CNY", sat2, sat2)
                self.assertEqual(w2["status"], "HOLIDAY_NO_SESSION")

                sat3_day = start_sat + timedelta(days=14)
                sat3 = utc_iso(sat3_day, 12, 0)
                while idx < len(weekdays) and weekdays[idx] <= sat3_day:
                    d = weekdays[idx]
                    eng.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), f"{600 + idx * 0.5:.2f}", "SGE", sat3)
                    idx += 1
                w3 = eng.weekly_enhanced("CNY", sat3, sat3)
                self.assertTrue(w3["consecutive"])
                self.assertEqual(w3["models"]["B"]["u"], 0.25)

    def test_skipped_active_week_resets_consecutive_confirmation(self):
        start_sat = date(2025, 1, 18)
        with TemporaryDirectory() as tmp:
            eng, weekdays = self._seed_uptrend_db(Path(tmp) / "missed.db", start_sat)
            with closing(eng):
                idx = 0
                sat1 = utc_iso(start_sat, 12, 0)
                while idx < len(weekdays) and weekdays[idx] <= start_sat:
                    d = weekdays[idx]
                    eng.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), f"{600 + idx * 0.5:.2f}", "SGE", sat1)
                    idx += 1
                eng.weekly_enhanced("CNY", sat1, sat1)

                sat3_day = start_sat + timedelta(days=14)
                sat3 = utc_iso(sat3_day, 12, 0)
                while idx < len(weekdays) and weekdays[idx] <= sat3_day:
                    d = weekdays[idx]
                    eng.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), f"{600 + idx * 0.5:.2f}", "SGE", sat3)
                    idx += 1
                w3 = eng.weekly_enhanced("CNY", sat3, sat3)
                self.assertFalse(w3["consecutive"])
                self.assertEqual(w3["models"]["B"]["u"], 0)

    def test_monthly_shadow_and_cash_interest_and_immutability(self):
        start_sat = date(2025, 1, 11)
        with TemporaryDirectory() as tmp:
            eng, weekdays = self._seed_uptrend_db(Path(tmp) / "monthly.db", start_sat)
            with closing(eng):
                idx = 0
                orders_bm = []
                for i in range(4):
                    sat_day = start_sat + timedelta(days=7 * i)
                    sat_ts = utc_iso(sat_day, 12, 0)
                    while idx < len(weekdays) and weekdays[idx] <= sat_day:
                        d = weekdays[idx]
                        eng.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), f"{600 + idx * 0.5:.2f}", "SGE", sat_ts)
                        idx += 1
                    res = eng.weekly_enhanced("CNY", sat_ts, sat_ts)
                    orders_bm.append(res["models"]["B_MONTHLY"]["order"])
                    due_iso = res["due_close"]
                    due_day = datetime.fromisoformat(due_iso).date()
                    settle_ts = utc_iso(due_day, 8, 30)
                    snap = eng.snapshot("518880", due_iso, utc_iso(due_day, 7, 15), "7.000", "SSE", settle_ts)
                    eng.settle_session_enhanced("518880", due_iso, snap, settle_ts)

                self.assertIsNotNone(orders_bm[0])
                self.assertIsNone(orders_bm[1])
                self.assertIsNone(orders_bm[2])
                self.assertIsNotNone(orders_bm[3])

                total_int = eng.db.execute(
                    "SELECT SUM(CAST(interest AS REAL)) FROM cash_interest WHERE account='CNY_B'"
                ).fetchone()[0]
                self.assertGreater(total_int, 20.0)
                with self.assertRaises(sqlite3.IntegrityError):
                    eng.db.execute("DELETE FROM cash_interest")

    def test_premium_defer_t1_settlement_and_b_monthly_week_retry(self):
        """Monday +2.1% premium defers to Tuesday; Tuesday +0.1% fills! Also B_MONTHLY retries next week if blocked."""
        start_sat = date(2025, 2, 1)
        with TemporaryDirectory() as tmp:
            # Part A: T+1 intra-week defer -> settle on Tuesday
            eng, weekdays = self._seed_uptrend_db(Path(tmp) / "defer.db", start_sat, max_premium_retries=1)
            with closing(eng):
                idx = 0
                sat1 = utc_iso(start_sat, 12, 0)
                while idx < len(weekdays) and weekdays[idx] <= start_sat:
                    d = weekdays[idx]
                    eng.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), "700.00", "SGE", sat1)
                    idx += 1
                res = eng.weekly_enhanced("CNY", sat1, sat1)
                mon_iso = res["due_close"]
                mon_day = datetime.fromisoformat(mon_iso).date()
                mon_settle = utc_iso(mon_day, 9, 0)
                prev_day = weekdays[idx - 1]
                eng.add_nav_reference("518880", utc_iso(prev_day, 7, 0), utc_iso(prev_day, 13, 0), "7.0000", "700.00", "NAV", mon_settle)
                eng.snapshot("Au99.99", utc_iso(mon_day, 7, 30), utc_iso(mon_day, 8, 0), "700.00", "SGE", mon_settle)
                idx += 1

                # Monday ETF at 7.150 (+2.14% > 1.0%) -> DEFERRED_HIGH_PREMIUM (not permanently dead!)
                mon_snap = eng.snapshot("518880", mon_iso, utc_iso(mon_day, 7, 15), "7.150", "SSE", mon_settle)
                eng.settle_session_enhanced("518880", mon_iso, mon_snap, mon_settle)
                oid_b = res["models"]["B"]["order"]
                self.assertEqual(eng.state(oid_b), "DEFERRED_HIGH_PREMIUM")

                # Tuesday ETF cools to 7.007 (+0.10% <= 1.0%) -> automatically SETTLED on Tuesday!
                eng.add_nav_reference("518880", mon_iso, utc_iso(mon_day, 13, 0), "7.0000", "700.00", "NAV", utc_iso(mon_day, 14, 0))
                tue_day = weekdays[idx]
                tue_iso = utc_iso(tue_day, 7, 0)
                tue_settle = utc_iso(tue_day, 9, 0)
                eng.snapshot("Au99.99", utc_iso(tue_day, 7, 30), utc_iso(tue_day, 8, 0), "700.00", "SGE", tue_settle)
                tue_snap = eng.snapshot("518880", tue_iso, utc_iso(tue_day, 7, 15), "7.007", "SSE", tue_settle)
                eng.settle_session_enhanced("518880", tue_iso, tue_snap, tue_settle)
                self.assertEqual(eng.state(oid_b), "SETTLED")

            # Part B: If max_premium_retries=0 so Week 1 of Feb is BLOCKED_HIGH_PREMIUM, B_MONTHLY MUST retry in Week 2 of Feb!
            eng2, weekdays2 = self._seed_uptrend_db(Path(tmp) / "bm_retry.db", date(2025, 1, 25), max_premium_retries=0)
            with closing(eng2):
                idx = 0
                # Jan 25 -> due Jan 27 (Jan init settled)
                s_jan = utc_iso(date(2025, 1, 25), 12, 0)
                while idx < len(weekdays2) and weekdays2[idx] <= date(2025, 1, 25):
                    d = weekdays2[idx]
                    eng2.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), f"{600 + idx * 0.5:.2f}", "SGE", s_jan)
                    idx += 1
                r_jan = eng2.weekly_enhanced("CNY", s_jan, s_jan)
                d_jan = datetime.fromisoformat(r_jan["due_close"]).date()
                sn_jan = eng2.snapshot("518880", r_jan["due_close"], utc_iso(d_jan, 7, 15), "7.000", "SSE", utc_iso(d_jan, 9, 0))
                eng2.settle_session_enhanced("518880", r_jan["due_close"], sn_jan, utc_iso(d_jan, 9, 0))

                # Feb 1 -> due Feb 3: B_MONTHLY schedules Feb order, gets BLOCKED_HIGH_PREMIUM
                s_feb1 = utc_iso(date(2025, 2, 1), 12, 0)
                while idx < len(weekdays2) and weekdays2[idx] <= date(2025, 2, 1):
                    d = weekdays2[idx]
                    eng2.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), "700.00", "SGE", s_feb1)
                    idx += 1
                r_feb1 = eng2.weekly_enhanced("CNY", s_feb1, s_feb1)
                self.assertIsNotNone(r_feb1["models"]["B_MONTHLY"]["order"])
                d_feb3 = datetime.fromisoformat(r_feb1["due_close"]).date()
                prev_d = weekdays2[idx - 1]
                eng2.add_nav_reference("518880", utc_iso(prev_d, 7, 0), utc_iso(prev_d, 13, 0), "7.0000", "700.00", "NAV", utc_iso(d_feb3, 9, 0))
                eng2.snapshot("Au99.99", utc_iso(d_feb3, 7, 30), utc_iso(d_feb3, 8, 0), "700.00", "SGE", utc_iso(d_feb3, 9, 0))
                sn_feb3 = eng2.snapshot("518880", r_feb1["due_close"], utc_iso(d_feb3, 7, 15), "7.200", "SSE", utc_iso(d_feb3, 9, 0))
                eng2.settle_session_enhanced("518880", r_feb1["due_close"], sn_feb3, utc_iso(d_feb3, 9, 0))
                self.assertEqual(eng2.state(r_feb1["models"]["B_MONTHLY"]["order"]), "BLOCKED_HIGH_PREMIUM")

                # Feb 8 -> due Feb 10: B_MONTHLY MUST schedule a retry order (not locked out of February!)
                s_feb8 = utc_iso(date(2025, 2, 8), 12, 0)
                while idx < len(weekdays2) and weekdays2[idx] <= date(2025, 2, 8):
                    d = weekdays2[idx]
                    eng2.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), "700.00", "SGE", s_feb8)
                    idx += 1
                r_feb8 = eng2.weekly_enhanced("CNY", s_feb8, s_feb8)
                self.assertIsNotNone(r_feb8["models"]["B_MONTHLY"]["order"])

    def test_nearest_lot_fee_rate_guard_and_gap_guard(self):
        """Verify nearest-lot rounding, small-account 5-yuan fee erosion skip, and >3% surge 50% gap slice."""
        prices = [(f"2024-{(i//28)+1:02d}-{(i%28)+1:02d}", 600.0 + i * 0.5) for i in range(225)]

        # 1. Small 20,000 account with minor 4.0% drift (target 30%, currently 26% -> ~800 yuan trade, 5 yuan fee = 0.62% > 0.15%)
        card_micro = build_action_card(
            prices,
            Decimal("7.430"),
            Decimal("14800"),
            700,  # 700 * 7.43 = 5201 / 20001 = 26.0% vs target 30.0% (diff 4.0% < 10% major threshold)
            0.0,
            None,
        )
        self.assertIn("小资金低消保护", card_micro)
        self.assertIn("本周无需交易", card_micro)

        # 2. Nearest-lot rounding on 30,000 account initial 30% core (9,000 / 7.60 = 11.84 lots -> nearest = 1,200 shares vs floor 1,100)
        card_nearest = build_action_card(
            prices,
            Decimal("7.600"),
            Decimal("30000"),
            0,
            0.0,
            None,
        )
        self.assertIn("买入 518880 共 1,200 份（12 手）", card_nearest)
        self.assertIn("三舱费率分离架构", card_nearest)

        # 3. Gap Guard: Monday surges +4.0% over Friday close -> 30% core on 100k (4,000 shares @ 7.50) sliced 50% to 2,000 shares!
        card_gap = build_action_card(
            prices,
            Decimal("7.500"),
            Decimal("100000"),
            0,
            0.0,
            None,
            prev_etf_price=Decimal("7.210"),  # +4.02% > +3.0% gap cap
        )
        self.assertIn("买入 518880 共 2,000 份（20 手）", card_gap)
        self.assertIn("50% 半量纸面买入", card_gap)

    def test_monthly_temporary_skip_and_cross_month_fill(self):
        sat = date(2025, 2, 22)
        with TemporaryDirectory() as tmp:
            eng, _ = self._seed_uptrend_db(Path(tmp) / "months.db", sat)
            with closing(eng):
                observed = utc_iso(sat, 12)
                fri = sat - timedelta(days=1)
                sid = eng.snapshot("Au99.99", utc_iso(fri, 7, 30), utc_iso(fri, 8), "700", "SGE", observed)
                account = "CNY_B_MONTHLY"
                oid = eng.signal(account, observed, .3, [sid], observed)
                due, _ = eng._active_due_for_order(oid)
                eng.event(oid, "SKIPPED", due, "adverse buy gap: sliced buy to zero")
                self.assertFalse(eng._month_already_completed(account, "2025-02"))
                march = "2025-03-03T07:00:00.000000+00:00"
                eng.db.execute(
                    "INSERT INTO order_deferrals(order_id,from_due,active_due,retry_num,reason,at) VALUES(?,?,?,?,?,?)",
                    (oid, due, march, 1, "fixture", due),
                )
                eng.event(oid, "SETTLED", march, "fixture")
                self.assertFalse(eng._month_already_completed(account, "2025-02"))
                self.assertTrue(eng._month_already_completed(account, "2025-03"))

    def test_mismatched_session_has_no_cash_side_effect(self):
        day = date(2025, 2, 5)
        with TemporaryDirectory() as tmp:
            eng, _ = self._seed_uptrend_db(Path(tmp) / "mismatch.db", date(2025, 2, 1))
            with closing(eng):
                snap = eng.snapshot("518880", utc_iso(day, 7), utc_iso(day, 7, 5), "7.001", "SSE", utc_iso(day, 9))
                with self.assertRaisesRegex(ValueError, "session/snapshot mismatch"):
                    eng.settle_session_enhanced("518880", utc_iso(day + timedelta(days=1), 7), snap, utc_iso(day + timedelta(days=1), 9))
                self.assertEqual(eng.db.execute("SELECT COUNT(*) FROM cash_interest").fetchone()[0], 0)
                self.assertEqual(eng.db.execute("SELECT COUNT(*) FROM nav").fetchone()[0], 0)

    def test_failed_mark_rolls_back_interest_and_position(self):
        day = date(2025, 2, 5)
        with TemporaryDirectory() as tmp:
            eng, _ = self._seed_uptrend_db(Path(tmp) / "atomic.db", date(2025, 2, 1))
            with closing(eng):
                snap = eng.snapshot("518880", utc_iso(day, 7), utc_iso(day, 7, 5), "7.001", "SSE", utc_iso(day, 9))
                eng.db.execute("CREATE TRIGGER fail_nav BEFORE INSERT ON nav BEGIN SELECT RAISE(ABORT,'test failure'); END")
                result = eng.settle_session_enhanced("518880", utc_iso(day, 7), snap, utc_iso(day, 9))
                self.assertIn("error", result["CNY_B"])
                self.assertEqual(eng.db.execute("SELECT COUNT(*) FROM cash_interest").fetchone()[0], 0)
                self.assertEqual(Decimal(eng.db.execute("SELECT cash FROM positions WHERE account='CNY_B'").fetchone()[0]), Decimal("100000"))
                eng.db.execute("DROP TRIGGER fail_nav")
                expected = eng.settle_session_enhanced("518880", utc_iso(day, 7), snap, utc_iso(day, 9))
                self.assertEqual(expected, eng.settle_session_enhanced("518880", utc_iso(day, 7), snap, utc_iso(day, 9)))
                self.assertEqual(eng.db.execute("SELECT COUNT(*) FROM cash_interest").fetchone()[0], 6)

    def test_prior_nav_from_older_session_is_not_reused(self):
        day = date(2025, 2, 5)
        with TemporaryDirectory() as tmp:
            eng, _ = self._seed_uptrend_db(Path(tmp) / "stale.db", date(2025, 2, 1))
            with closing(eng):
                old = day - timedelta(days=2)
                eng.add_nav_reference("518880", utc_iso(old, 7), utc_iso(old, 13), "7", "700", "NAV", utc_iso(day, 9))
                premium, detail = eng.estimate_etf_premium("518880", utc_iso(day, 7), Decimal("7.2"), utc_iso(day, 9))
                self.assertIsNone(premium)
                self.assertEqual(detail["status"], "stale_prior_nav_reference")

    def test_weekly_assistant_demo_runs_cleanly(self):
        text = run_demo()
        self.assertIn("CNY_B_MONTHLY", text)
        self.assertIn("周一+1.80%顺延 -> 周二+0.10%成交", text)


if __name__ == "__main__":
    unittest.main()
