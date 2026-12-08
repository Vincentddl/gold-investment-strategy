import unittest
from paper_quote_guard import evaluate


class TestGuard(unittest.TestCase):
    def setUp(self):
        self.row = dict(asset="518880", side="BUY", calendar_verified=True, venue_open=True,
                        session_open="2026-12-04T13:00:00+08:00",
                        session_close="2026-12-04T14:57:00+08:00",
                        decision_at="2026-12-04T14:45:00+08:00")
        for name, value in (("bid", "7.431"), ("ask", "7.432"), ("iopv", "7.430")):
            self.row[name] = dict(kind="published_iopv", value=value, source="fixture",
                                  observed_at="2026-12-04T14:44:50+08:00",
                                  available_at="2026-12-04T14:44:51+08:00")

    def check(self, status):
        result = evaluate(self.row)
        self.assertEqual(result["status"], status)
        self.assertIsNone(result["fill"])
        return result

    def test_valid_and_tick_rounded_down(self):
        self.assertEqual(self.check("BUY_PAPER_REVIEW")["paper_limit_cap"], "7.444")

    def test_before_available(self):
        self.row["iopv"]["available_at"] = "2026-12-04T15:30:00+08:00"
        self.check("MISSING_OR_INVALID_IOPV")

    def test_stale_and_proxy(self):
        self.row["iopv"]["kind"] = "prior_nav_projected"
        self.check("MISSING_OR_INVALID_IOPV")
        self.row["iopv"].update(kind="published_iopv", observed_at="2026-12-04T14:43:59+08:00")
        self.check("MISSING_OR_INVALID_IOPV")

    def test_buy_guard_does_not_prevent_sell_review(self):
        self.row["ask"]["value"] = "7.521"
        self.check("BUY_PREMIUM_BLOCK")
        self.row["side"] = "SELL"
        del self.row["iopv"]
        self.check("SELL_PAPER_REVIEW")

    def test_wait_when_ask_above_paper_cap(self):
        self.row["ask"]["value"] = "7.445"
        self.check("WAIT_PRICE_OUTSIDE_PAPER_CAP")

    def test_closed_and_crossed_and_wrong_asset(self):
        self.row["venue_open"] = False
        self.check("SESSION_NOT_VERIFIED_OR_NOT_OPEN")
        self.row["venue_open"] = True
        self.row["ask"]["value"] = "7.410"
        self.check("MISSING_OR_INVALID_BOOK")
        self.row["asset"] = "Au99.99"
        self.check("INVALID_ASSET_OR_SIDE")


if __name__ == "__main__":
    unittest.main()
