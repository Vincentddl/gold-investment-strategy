"""Focused checks for the original F calendar-day accounting adapter."""
from pathlib import Path
import tempfile
import unittest

from stage8f_accounting import OriginalFReplay


class OriginalFTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name)/"historical.db"
        self.engine = OriginalFReplay(self.path)
        self.created = "2020-01-02T00:00:00Z"
        self.friday = "2020-01-03T07:00:00Z"
        self.monday = "2020-01-06T07:00:00Z"
        self.engine.calendar("518880", [self.created, self.friday, self.monday])
        self.evidence = self.engine.snapshot("518880", self.created, self.created,
                                             "2.724", "fixture", self.created)
        self.quotes = {
            date:self.engine.snapshot("518880", date, date, "2.724", "fixture", date)
            for date in (self.friday, self.monday)
        }
        self.engine.setup_original_f("F2_TEST", self.created, .02)
        self.order = self.engine.signal("F2_TEST", self.created, .3,
                                        [self.evidence], self.created)

    def tearDown(self):
        self.engine.close()
        self.directory.cleanup()

    def settle(self, day):
        self.engine.accept_f_session("F2_TEST",self.quotes[day],day)

    def test_archive_first_order_preserves_fractional_cent(self):
        self.settle(self.friday)
        fill = self.engine.one("SELECT * FROM fills WHERE order_id=?", (self.order,))
        self.assertEqual(float(fill["qty"]),11000)
        self.assertAlmostEqual(float(fill["fee"]),7.4947455,places=10)
        self.assertAlmostEqual(float(fill["cash_after"]),70013.5232545,places=8)
        self.assertEqual(float(self.engine.one("SELECT interest FROM cash_events")[0]),0)

    def test_interest_counts_weekend_and_is_restart_idempotent(self):
        self.settle(self.friday)
        self.settle(self.monday)
        self.engine.close()
        self.engine = OriginalFReplay(self.path)
        self.settle(self.monday)
        rows = self.engine.db.execute("SELECT interest FROM cash_events ORDER BY close_at").fetchall()
        self.assertEqual(len(rows),2)
        expect = 70013.5232545*(1.02**(3/365.25)-1)
        self.assertAlmostEqual(float(rows[1][0]), expect, places=10)

    def test_wrong_session_leaves_cash_and_order_unchanged(self):
        with self.assertRaises(ValueError):
            self.engine.accept_f_session("F2_TEST",self.quotes[self.monday],self.friday)
        self.assertEqual(self.engine.state(self.order),"PENDING")
        self.assertEqual(self.engine.one("SELECT count(*) FROM cash_events")[0],0)
        self.assertEqual(float(self.engine.one("SELECT cash FROM positions")[0]),100000)

    def test_later_session_cannot_skip_pending_order(self):
        with self.assertRaises(ValueError):
            self.settle(self.monday)
        self.assertEqual(self.engine.state(self.order),"PENDING")
        self.assertEqual(self.engine.one("SELECT count(*) FROM nav")[0],0)


if __name__ == "__main__":
    unittest.main()
