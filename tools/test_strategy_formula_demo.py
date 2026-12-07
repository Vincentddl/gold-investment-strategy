from decimal import Decimal
import unittest

from strategy_formula_demo import run_demo
from integration import confirm


class StrategyFormulaTest(unittest.TestCase):
    def test_documented_two_week_ledger_matches_core(self):
        run = run_demo()
        self.assertEqual(run["data"], "synthetic")
        self.assertEqual(run["mode"], "paper_only")
        first, second = run["weeks"]
        self.assertEqual((first["raw"], second["raw"]), (1, 1))
        self.assertEqual((first["u"], second["u"]), (0, 0.25))
        self.assertAlmostEqual(first["w"], 0.30)
        self.assertAlmostEqual(second["w"], 0.475)
        fields = ("quantity", "fee", "cash", "units", "nav")
        for row, expected in (
            (first, ("3000", "7.50", "69977.50", "3000", "99977.50")),
            (second, ("1700", "5.00", "52964.00", "4700", "99964.00")),
        ):
            self.assertEqual(tuple(Decimal(row[key]) for key in fields), tuple(map(Decimal, expected)))
            self.assertTrue(row["repeat_kept_fill"])

    def test_confirmation_needs_consecutive_strict_same_side(self):
        self.assertEqual(confirm(0.9, 0.25, None), 0.25)
        self.assertEqual(confirm(0.9, 0.25, 0.25), 0.25)
        self.assertEqual(confirm(0.9, 0.25, 0.1), 0.25)
        self.assertEqual(confirm(0.9, 0.25, 0.7), 0.50)
        self.assertAlmostEqual(confirm(0.1, 0.50, 0.2), 0.25)


if __name__ == "__main__":
    unittest.main()
