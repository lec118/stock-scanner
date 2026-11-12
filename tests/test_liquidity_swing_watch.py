"""Synthetic, scale-invariant contracts; no network, orders, or symbol/date exceptions."""
from dataclasses import replace
from types import SimpleNamespace as B
import unittest

from stock_scanner.strategies import liquidity_swing_watch as core

H=core.HOUR_MS


def bars(age=7):
    data=[B(time=i*H,open=110.,high=111.,low=109.,close=110.,volume=100.) for i in range(230)]
    data[-1-age]=B(time=(229-age)*H,open=108.,high=110.,low=100.,close=108.,volume=100.)
    data[-1]=B(time=229*H,open=108.,high=111.,low=99.,close=110.,volume=100.)
    return data


def mirror(data):
    return [B(time=b.time,open=240-b.open,high=240-b.low,low=240-b.high,close=240-b.close,volume=b.volume) for b in data]


class SwingTests(unittest.TestCase):
    def test_long_short_symmetric_and_not_absolute_extreme(self):
        data=bars();data[-20].low=90  # no follow-through: not a valid level
        for short,rows in ((False,data),(True,mirror(data))):
            level,reason=core.swept_level(rows,short=short)
            self.assertEqual(reason,'QUALIFIED')
            self.assertEqual(level['price'],140 if short else 100)
            self.assertEqual(level['confirmed_ms'],(229-7+3)*H)

    def test_anchor_age_boundaries_and_no_unconfirmed_pivots(self):
        for age in (2,3,4,24,25):
            self.assertEqual(core.swept_level(bars(age))[0] is not None,age in (4,24))

    def test_anchor_shape_not_judged_but_actual_reaction_required(self):
        # A full-body anchor with no lower wick is still a level once price reacts.
        no_wick=bars();no_wick[-8].open=100;no_wick[-8].close=101
        level,reason=core.swept_level(no_wick)
        self.assertEqual((reason,level['price']),('QUALIFIED',100))
        self.assertNotIn('wick_fraction',level)
        self.assertFalse(hasattr(core.Parameters(),'min_wick_fraction'))
        no_reaction=bars();no_reaction[-7].close=no_reaction[-6].close=108.1
        self.assertEqual(core.swept_level(no_reaction)[1],'NO_INTACT_SWING')
        flat=bars();flat[-8].open=flat[-8].high=flat[-8].close=100  # zero-range bar is invalid data
        self.assertEqual(core.swept_level(flat)[1],'NO_INTACT_SWING')

    def test_prior_breach_consumed_and_restart_cannot_rearm(self):
        for close in (110.,99.):
            data=bars();data[-2].low=98;data[-2].close=close
            self.assertEqual(core.swept_level(data)[1],'NO_INTACT_SWING')
        data=bars()
        self.assertEqual(core.swept_level(data),core.swept_level(data))
        data.append(B(time=230*H,open=108.,high=111.,low=98.,close=110.,volume=100.))
        self.assertIsNone(core.swept_level(data)[0])

    def test_signal_body_cross_and_touch_not_sweep(self):
        for opening,low,close in ((100,99,110),(108,100,110),(108,99,100)):
            data=bars();data[-1].open=opening;data[-1].low=low;data[-1].close=close
            self.assertEqual(core.swept_level(data)[1],'NO_SELECTED_LEVEL_WICK_SWEEP')

    def test_selection_ignores_signal_and_has_no_fallback(self):
        data=bars(age=18)
        data[-8]=B(time=222*H,open=108.,high=109.,low=105.,close=108.,volume=100.)
        self.assertEqual(core.select_level(data)[0]['price'],105)
        data[-1].open=104;data[-1].close=104.5;data[-1].low=99
        self.assertEqual(core.select_level(data)[0]['price'],105)
        self.assertIsNone(core.swept_level(data)[0])  # no switch to 100 after inspecting the signal

    def test_equal_near_levels_grouped_at_outer_extreme(self):
        data=bars(age=18)
        data[-8]=B(time=222*H,open=108.,high=110.,low=100.1,close=108.,volume=100.)
        level,_=core.swept_level(data)
        self.assertEqual(level['price'],100)
        self.assertEqual(level['candidate_count'],2)
        self.assertEqual(level['distinct_levels'],1)

    def test_scale_invariance_and_no_volume_overfitting(self):
        for factor in (.00001,1,10000):
            data=[B(time=b.time,open=b.open*factor,high=b.high*factor,low=b.low*factor,
                    close=b.close*factor,volume=1) for b in bars()]
            level,reason=core.swept_level(data)
            self.assertEqual(reason,'QUALIFIED')
            self.assertAlmostEqual(level['price']/factor,100)

    def test_invalid_parameters_fail_closed(self):
        for p in (None,replace(core.Parameters(),radius=0),replace(core.Parameters(),min_age=2),
                  replace(core.Parameters(),cluster_atr=float('nan')),replace(core.Parameters(),max_age=True)):
            self.assertEqual(core.swept_level(bars(),p=p)[1],'INVALID_LEVEL_PARAMETERS')

    def test_evidence_rejects_missing_bad_time_and_numbers(self):
        for short,data in ((False,bars()),(True,mirror(bars()))):
            level,_=core.swept_level(data,short=short)
            record=dict(liquidity_level=level,evaluated_bar_ms=229*H,
                        **{'resistance' if short else 'support':level['price']})
            self.assertTrue(core.evidence_valid(record,short=short))
            for key,value in (('anchor_ms',229*H),('confirmed_ms',230*H),('price',0),
                              ('atr',float('nan')),('anchor_open',True),('side','wrong')):
                self.assertFalse(core.evidence_valid(dict(record,liquidity_level=dict(level,**{key:value})),short=short))
            self.assertFalse(core.evidence_valid({},short=short))


if __name__=='__main__':unittest.main()
