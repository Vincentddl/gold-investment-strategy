from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import unittest

from availability import (Quote, Response, known_response, release_h10, review_session,
                          sge_legacy_quote, sge_quotes, sse_quotes)
from calendar_audit import CHINA, MarketCalendar, h10_release_time

ROOT=Path(__file__).resolve().parent/"outputs"
DAY=date(2026,12,7)


def time(hour,minute=0,day=DAY):
    return datetime(day.year,day.month,day.day,hour,minute,tzinfo=CHINA)


def make_quote(source,asset="518880",seen=None,value="7.663",day=DAY):
    response=Response(f"https://fixture/{source}",seen or time(15,8),source,b"",Path("fixture"))
    return Quote(source,asset,day,Decimal(value),response)


class AuditEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.calendar=MarketCalendar(ROOT/"official",sge_annual_overrides=ROOT/"sge_notice_lookup")

    def test_2024_february_9_has_different_exchange_status(self):
        d=date(2024,2,9)
        self.assertEqual(self.calendar.session("SSE",d).status,"holiday")
        self.assertEqual(self.calendar.session("SGE",d).close,time(15,30,d))
        self.assertTrue(d in self.calendar.canceled_nights)

    def test_2020_extended_closure(self):
        for market in ("SSE","SGE"):
            self.assertEqual(self.calendar.session(market,date(2020,1,31)).status,"holiday")
            self.assertEqual(self.calendar.next_session(market,date(2020,1,23)).day,date(2020,2,3))

    def test_2019_labor_day_override(self):
        for market in ("SSE","SGE"):
            self.assertEqual(self.calendar.session(market,date(2019,5,3)).status,"holiday")
            self.assertEqual(self.calendar.next_session(market,date(2019,4,30)).day,date(2019,5,6))

    def test_makeup_weekend_and_next_year_fail_closed(self):
        self.assertEqual(self.calendar.session("SSE",date(2026,10,10)).status,"weekend")
        self.assertEqual(self.calendar.session("SSE",date(2027,1,4)).status,"unconfirmed")
        self.assertIsNone(self.calendar.next_session("SSE",date(2026,12,31)))

    def test_national_holiday_and_night_cancellation(self):
        for market in ("SSE","SGE"):
            self.assertEqual(self.calendar.next_session(market,date(2026,9,30)).day,date(2026,10,8))
        self.assertIn(date(2026,9,30),self.calendar.canceled_nights)

    def test_actual_official_preclose_sge_response_has_no_today_row(self):
        r=known_response(ROOT/"live","sge_daily_preclose","market_fx_early_manifest.json")
        q=sge_quotes(r)
        self.assertNotIn(DAY,q)
        self.assertEqual(q[date(2026,12,4)].value,Decimal("782.49"))

    def test_official_legacy_au99_99_rows(self):
        for day,expected in (("2018-03-29","269.90"),("2020-10-28","404.60"),("2021-03-17","364.70")):
            proof=known_response(ROOT/"sge_legacy_dates",f"sge_legacy_{day}")
            self.assertEqual(sge_legacy_quote(proof,date.fromisoformat(day)).value,Decimal(expected))

    def test_official_sse_endpoint_is_ticker_bound(self):
        r=known_response(ROOT/"live","sse_dayk_2020","market_fx_early_manifest.json")
        self.assertEqual(sse_quotes(r)[date(2020,8,21)].value,Decimal("4.091"))
        x=json.loads(r.raw)
        x["code"]="518860"
        with self.assertRaises(ValueError):
            sse_quotes(replace(r,raw=json.dumps(x).encode()))

    def test_h10_uses_correct_dst_and_holiday_release_date(self):
        utc=timezone.utc
        self.assertEqual(h10_release_time(date(2026,7,6)).astimezone(utc).hour,20)
        self.assertEqual(h10_release_time(date(2026,11,30)).astimezone(utc).hour,21)
        proof=known_response(ROOT/"targeted_checks","h10_holiday_example")
        release,stamp,obs=release_h10(proof)
        self.assertEqual(release,date(2026,5,26))
        self.assertEqual(obs[0][0],date(2026,5,18))
        self.assertEqual(stamp.astimezone(CHINA),time(4,15,date(2026,5,27)))

    def test_no_daily_rate_on_h10_holiday_row(self):
        proof=known_response(ROOT/"targeted_checks","h10_20261130")
        _,_,observations=release_h10(proof)
        self.assertEqual(dict(observations)[date(2026,11,26)],None)

    def test_h10_received_before_notional_release_is_rejected(self):
        proof=known_response(ROOT/"targeted_checks","h10_20261130")
        with self.assertRaises(ValueError):
            release_h10(replace(proof,received_at=time(0,0,date(2026,11,30))))

    def test_clock_rejects_intraday_close_looking_bar(self):
        session=self.calendar.session("SSE",DAY)
        official=[make_quote("SSE",seen=time(14,59))]
        backup=[make_quote("Tencent",seen=time(14,59))]
        self.assertEqual(review_session(session,official,backup,time(14,59))["status"],
                         "HOLD_BEFORE_CLOSE")
        self.assertEqual(review_session(session,official,backup,time(15,10))["status"],
                         "HOLD_NO_OFFICIAL_POSTCLOSE_OBSERVATION")

    def test_earliest_shadows_use_later_actual_receipt_of_matching_pair(self):
        s=self.calendar.session("SSE",DAY)
        o=[make_quote("SSE",seen=time(15,7))]
        b=[make_quote("Tencent",seen=time(15,5))]
        self.assertEqual(review_session(s,o,b,time(15,6))["status"],
                         "HOLD_NO_OFFICIAL_POSTCLOSE_OBSERVATION")
        got=review_session(s,o,b,time(15,7))
        self.assertEqual(got["available_at"],time(15,7).isoformat())
        self.assertFalse(got["verified_for_orders"])

    def test_conflicting_post_close_holds(self):
        s=self.calendar.session("SSE",DAY)
        self.assertEqual(review_session(s,[make_quote("SSE")],
                            [make_quote("Sina",value="7.665")],time(15,20))["status"],
                         "HOLD_PRICE_CONFLICT")

    def test_previous_date_feed_cannot_corroborate_today(self):
        s=self.calendar.session("SSE",DAY)
        stale=make_quote("Sina",day=date(2026,12,4))
        self.assertEqual(review_session(s,[make_quote("SSE")],[stale],time(15,20))["status"],
                         "HOLD_NO_POSTCLOSE_CORROBORATION")

    def test_later_history_lookup_cannot_be_fabricated_as_same_day(self):
        s=self.calendar.session("SGE",date(2026,12,4))
        earlier=make_quote("SGE","Au99.99",day=date(2026,12,4),seen=time(15,7))
        self.assertEqual(review_session(s,[earlier],[],time(15,20))["status"],
                         "HOLD_NO_OFFICIAL_POSTCLOSE_OBSERVATION")

    def test_sge_authoritative_daily_alone_is_sufficient_after_1530(self):
        s=self.calendar.session("SGE",DAY)
        official=make_quote("SGE","Au99.99",seen=time(15,33),value="800")
        self.assertEqual(review_session(s,[official],[],time(15,31))["status"],
                         "HOLD_NO_OFFICIAL_POSTCLOSE_OBSERVATION")
        self.assertEqual(review_session(s,[official],[],time(15,34))["status"],
                         "ADMIT_SHADOW_EVIDENCE")


if __name__=="__main__":
    unittest.main()
