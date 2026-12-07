"""Unit tests for G8 execution & shadow enhancements."""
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
    def _seed_uptrend_db(self, db_path: Path, start_sat: date, holiday_range: tuple[date, date] | None = None):
        eng = EnhancedIntegrated(db_path)
        eng.setup_enhanced(
            "CNY",
            "100000",
            utc_iso(start_sat - timedelta(days=1), 0),
            cash_annual_rate="0.020",
            max_buy_premium="0.010",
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
        # Week 2 (Jan 27 - Jan 31) is a full 5-day Spring Festival holiday!
        with TemporaryDirectory() as tmp:
            eng, weekdays = self._seed_uptrend_db(
                Path(tmp) / "holiday.db",
                start_sat,
                holiday_range=(date(2025, 1, 27), date(2025, 1, 31)),
            )
            with closing(eng):
                idx = 0
                # Week 1: Jan 25 (pre-holiday) -> u stays 0, raw=1
                sat1 = utc_iso(start_sat, 12, 0)
                while idx < len(weekdays) and weekdays[idx] <= start_sat:
                    d = weekdays[idx]
                    eng.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), f"{600 + idx * 0.5:.2f}", "SGE", sat1)
                    idx += 1
                w1 = eng.weekly_enhanced("CNY", sat1, sat1)
                self.assertEqual(w1["status"], "OK")
                self.assertEqual(w1["models"]["B"]["u"], 0)
                self.assertEqual(w1["models"]["B"]["raw"], 1)

                # Week 2: Feb 1 (full holiday week) -> returns HOLIDAY_NO_SESSION cleanly!
                sat2_day = start_sat + timedelta(days=7)
                sat2 = utc_iso(sat2_day, 12, 0)
                w2 = eng.weekly_enhanced("CNY", sat2, sat2)
                self.assertEqual(w2["status"], "HOLIDAY_NO_SESSION")

                # Week 3: Feb 8 (post-holiday) -> MUST recognize Jan 25 & Feb 8 as consecutive active weeks!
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

                # Deliberately skip active Week 2 (Jan 25) and run Week 3 (Feb 1)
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
                # Run 4 Saturdays: Jan 11 (due Jan 13), Jan 18 (due Jan 20), Jan 25 (due Jan 27), Feb 1 (due Feb 3)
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

                # B_MONTHLY schedules order on Week 1 (Jan init), skips Weeks 2 & 3 (still Jan), schedules Week 4 (Feb)!
                self.assertIsNotNone(orders_bm[0])
                self.assertIsNone(orders_bm[1])
                self.assertIsNone(orders_bm[2])
                self.assertIsNotNone(orders_bm[3])

                # Cash interest accrued > 0 and table is immutable
                total_int = eng.db.execute(
                    "SELECT SUM(CAST(interest AS REAL)) FROM cash_interest WHERE account='CNY_B'"
                ).fetchone()[0]
                self.assertGreater(total_int, 20.0)
                with self.assertRaises(sqlite3.IntegrityError):
                    eng.db.execute("DELETE FROM cash_interest")

    def test_premium_guard_blocks_buy_but_allows_sell(self):
        start_sat = date(2025, 1, 18)
        with TemporaryDirectory() as tmp:
            eng, weekdays = self._seed_uptrend_db(Path(tmp) / "prem.db", start_sat)
            with closing(eng):
                idx = 0
                sat1 = utc_iso(start_sat, 12, 0)
                while idx < len(weekdays) and weekdays[idx] <= start_sat:
                    d = weekdays[idx]
                    eng.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), "700.00", "SGE", sat1)
                    idx += 1
                res = eng.weekly_enhanced("CNY", sat1, sat1)
                due_iso = res["due_close"]
                due_day = datetime.fromisoformat(due_iso).date()
                settle_ts = utc_iso(due_day, 9, 0)
                prev_day = weekdays[idx - 1]
                # Prior NAV = 7.0000 @ Au99.99 = 700.00; today Au99.99 = 700.00 -> implied IOPV = 7.0000
                eng.add_nav_reference("518880", utc_iso(prev_day, 7, 0), utc_iso(prev_day, 13, 0), "7.0000", "700.00", "NAV", settle_ts)
                eng.snapshot("Au99.99", utc_iso(due_day, 7, 30), utc_iso(due_day, 8, 0), "700.00", "SGE", settle_ts)
                # ETF trades at 7.150 (+2.14% premium > 1.0% cap) -> BUY is blocked!
                snap_high = eng.snapshot("518880", due_iso, utc_iso(due_day, 7, 15), "7.150", "SSE", settle_ts)
                oid_b = res["models"]["B"]["order"]
                out = eng.execute_enhanced(oid_b, snap_high, settle_ts)
                self.assertEqual(out["state"], "BLOCKED_HIGH_PREMIUM")

                # Verify protective SELL is NOT blocked even when premium is +2.14%!
                prices = [(f"2024-{(i//28)+1:02d}-{(i%28)+1:02d}", 800.0 - i * 0.5) for i in range(225)]
                card_sell = build_action_card(
                    prices,
                    Decimal("7.150"),
                    Decimal("10000"),
                    12000,  # ~89.6% equity in ETF while target drops to 30% -> SELL order
                    0.0,
                    None,
                    prev_nav=Decimal("7.0000"),
                    prev_au=Decimal("688.0"),
                )
                self.assertIn("卖出 518880", card_sell)

    def test_weekly_assistant_demo_runs_cleanly(self):
        text = run_demo()
        self.assertIn("CNY_B_MONTHLY", text)
        self.assertIn("BLOCKED_HIGH_PREMIUM", text)


if __name__ == "__main__":
    unittest.main()
