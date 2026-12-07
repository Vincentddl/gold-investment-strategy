"""Exercise the date-bounded runner logic with the isolated paper fixture."""
import json
from pathlib import Path
import tempfile
import unittest

from cny_pilot import calendar_for_pilot, observe_batch
from first_week import PLAN_DAY, TRADE_DAY, WARM_DAYS, action_at, get_gates, reconcile_first_settlement
from rehearse_g78 import fixture, localized, quote


class FirstWeekTests(unittest.TestCase):
    def test_bounded_market_windows(self):
        self.assertEqual(action_at(localized(WARM_DAYS[0],15,29)),"await_sge_close")
        self.assertEqual(action_at(localized(WARM_DAYS[0],15,30)),"collect")
        self.assertEqual(action_at(localized(PLAN_DAY,19,59)),"await_weekly_window")
        self.assertEqual(action_at(localized(PLAN_DAY,20,0)),"plan")
        self.assertEqual(action_at(localized(TRADE_DAY,14,59)),"await_etf_close")
        self.assertEqual(action_at(localized(TRADE_DAY,15,0)),"settle")
        self.assertEqual(action_at(localized(TRADE_DAY.replace(day=15),15,0)),"past_window")

    def test_sge_only_batch_does_not_change_etf_gate(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            d=WARM_DAYS[0]
            pilot,clock=fixture(root/"fixture.db",calendar_for_pilot(),d)
            try:
                clock.advance(localized(d))
                a=quote("SSE","518880",d,"7.55",localized(d,15,34))
                b=quote("Tencent","518880",d,"7.55",localized(d,15,35))
                pilot.observe("518880",d,[a],[b],fixture=True)
                batch=root/"single_source"
                batch.mkdir()
                (batch/"manifest.json").write_text(json.dumps([{"name":"sge_au9999",
                                                               "error":"fixture unavailable"}]))
                # The data adapter can run in rehearsal mode solely for this test.
                pilot.observe=lambda asset,day,official,backup,_fixture=pilot.observe:(
                    _fixture(asset,day,official,backup,fixture=True))
                self.assertEqual(set(observe_batch(pilot,batch,d)),{"Au99.99"})
                self.assertEqual(pilot.db.execute("SELECT status FROM pilot_gate WHERE asset='518880'").fetchone()[0],
                                 "READY")
            finally:
                pilot.close()

    def test_first_week_receipts_and_accounting_pass_without_duplicate_fills(self):
        with tempfile.TemporaryDirectory() as td:
            pilot,clock=fixture(Path(td)/"fixture.db",calendar_for_pilot(),WARM_DAYS[0])
            try:
                self.assertFalse(reconcile_first_settlement(pilot)["passed"])
                for d in WARM_DAYS:
                    clock.advance(localized(d))
                    sge=quote("SGE","Au99.99",d,"782",localized(d,15,55))
                    pilot.observe("Au99.99",d,[sge],[],fixture=True)
                self.assertTrue(all(g["status"]=="READY" for g in get_gates(pilot)))
                clock.advance(localized(PLAN_DAY,20,10))
                self.assertEqual(pilot.decide()["status"],"PAPER_PLAN_READY")
                self.assertFalse(reconcile_first_settlement(pilot)["passed"])
                clock.advance(localized(TRADE_DAY,20,10))
                sse=quote("SSE","518880",TRADE_DAY,"7.6",localized(TRADE_DAY,15,7))
                tx=quote("Tencent","518880",TRADE_DAY,"7.6",localized(TRADE_DAY,15,6))
                pilot.observe("518880",TRADE_DAY,[sse],[tx],fixture=True)
                self.assertEqual(pilot.settle(TRADE_DAY)["status"],"PAPER_MARKED")
                self.assertTrue(reconcile_first_settlement(pilot)["passed"])
                counts=pilot.report()["counts"]
                pilot.settle(TRADE_DAY)
                self.assertEqual(pilot.report()["counts"],counts)
            finally:
                pilot.close()


if __name__=="__main__":
    unittest.main()
