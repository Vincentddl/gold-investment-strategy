"""Fixtures only. No live endpoint and no production or pilot database writes."""
from contextlib import closing
from datetime import date,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,main
from unittest.mock import patch
import sqlite3

import cny_paper_cycle as c
from rehearse_g78 import fixture,localized,quote


class Comparison(TestCase):
    def test_four_books_same_timeline_cost_and_duplicate_protection(self):
        start=date(2026,12,7)
        with TemporaryDirectory() as tmp:
            base=Path(tmp)
            p,clock=fixture(base/'synthetic.db',c.calendar_for_pilot(),start)
            with closing(p), patch.object(c,'SHADOW',base/'compare_synthetic.db'), patch.object(c,'utc_now',clock):
                self.assertEqual(c.compare_phase(p,clock(),base/'phase1')['status'],'COMPARE_INITIALIZED')
                for i in range(5):
                    d=start+timedelta(days=i)
                    clock.advance(localized(d))
                    q=quote('SGE','Au99.99',d,'780',localized(d,15,40))
                    p.observe('Au99.99',d,[q],[],fixture=True)
                sat=start+timedelta(days=5)
                clock.advance(localized(sat,21))
                plan=c.compare_phase(p,clock(),base/'phase2')
                self.assertEqual(plan['status'],'COMPARE_PLAN_READY')
                self.assertEqual([plan['plan']['models'][n]['target'] for n in c.NAMES],[.3,.3,.7,.8])
                d=plan['plan']['due']
                clock.advance(localized(d,21))
                q=quote('SGE','Au99.99',d,'782',localized(d,15,40))
                p.observe('Au99.99',d,[q],[],fixture=True)
                a=quote('SSE','518880',d,'7.400',localized(d,15,8))
                b=quote('Tencent','518880',d,'7.400',localized(d,15,9))
                p.observe('518880',d,[a],[b],fixture=True)
                original_mark=c.AlignedLedger.mark
                def reject_one(self, account, *args):
                    if account=='FIXED80':
                        raise ValueError('injected mark failure')
                    return original_mark(self,account,*args)
                with patch.object(c.AlignedLedger,'mark',reject_one):
                    bad=c.compare_phase(p,clock(),base/'failed')
                self.assertEqual(bad['status'],'HOLD_COMPARE_ACCOUNTING')
                with closing(sqlite3.connect(c.SHADOW)) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM fills').fetchone()[0],0)
                    self.assertEqual(db.execute('SELECT count(*) FROM nav').fetchone()[0],0)
                first=c.compare_phase(p,clock(),base/'phase3')
                repeat=c.compare_phase(p,clock(),base/'phase4')
                self.assertEqual(first['status'],'COMPARE_PAPER_MARKED')
                self.assertEqual(first['report']['accounts'],repeat['report']['accounts'])
                self.assertEqual({x['fill_count'] for x in first['report']['accounts'].values()},{1})
                self.assertEqual(first['report']['accounts']['B_WEEKLY']['last_nav']['value'],
                                 first['report']['accounts']['B_MONTHLY']['last_nav']['value'])
                for i in range(1,5):
                    d=start+timedelta(days=7+i)
                    clock.advance(localized(d))
                    q=quote('SGE','Au99.99',d,'782',localized(d,15,40))
                    p.observe('Au99.99',d,[q],[],fixture=True)
                clock.advance(localized(sat+timedelta(days=7),21))
                later=c.compare_phase(p,clock(),base/'phase5')
                self.assertEqual(later['status'],'COMPARE_PLAN_READY')
                self.assertIsNone(later['plan']['models']['B_MONTHLY']['order'])
                self.assertIsNotNone(later['plan']['models']['B_WEEKLY']['order'])
                with closing(sqlite3.connect(c.SHADOW)) as db:
                    db.row_factory=sqlite3.Row
                    report=c.month_report(db,'2026-12',clock())
                    self.assertEqual(report['aligned'],1)
                    self.assertGreater(len(report['missing']),0)
                    self.assertFalse(report['closed'])
                    self.assertEqual({v['fill_count'] for v in report['books'].values()},{1})
                    self.assertEqual(report['books']['B_WEEKLY'],report['books']['B_MONTHLY'])
                    with self.assertRaises(ValueError):
                        c.month_report(db,'2026-13',clock())


    def test_missing_official_etf_never_marks(self):
        start=date(2026,12,7)
        with TemporaryDirectory() as tmp:
            base=Path(tmp)
            p,clock=fixture(base/'synthetic.db',c.calendar_for_pilot(),start)
            with closing(p), patch.object(c,'SHADOW',base/'synthetic_comparison.db'), patch.object(c,'utc_now',clock):
                c.compare_phase(p,clock(),base/'init')
                clock.advance(localized(start+timedelta(days=1),21))
                with patch.object(c,'take',return_value={'status':'HOLD_NO_OFFICIAL'}):
                    result=c.compare_phase(p,clock(),base/'hold')
                self.assertEqual(result['status'],'HOLD_OFFICIAL_ETF_QUOTE')
                with closing(sqlite3.connect(c.SHADOW)) as db:
                    for table in ('fills','nav'):
                        self.assertEqual(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0],0)


if __name__=='__main__':
    main()
