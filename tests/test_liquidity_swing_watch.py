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
    def test_long_short_symmetric_three_bar_swing(self):
        data=bars();data[-20].low=90  # deeper intact swing the signal does not reach
        for short,rows in ((False,data),(True,mirror(data))):
            level,reason=core.swept_level(rows,short=short)
            self.assertEqual(reason,'QUALIFIED')
            self.assertEqual(level['price'],140 if short else 100)
            self.assertEqual(level['confirmed_ms'],(229-7+2)*H)  # close of the bar after the swing
            self.assertEqual((level['candidate_count'],level['swept_count']),(2,1))

    def test_anchor_age_boundaries_and_no_unconfirmed_pivots(self):
        for age in (2,3,4,24,25):
            self.assertEqual(core.swept_level(bars(age))[0] is not None,age in (4,24))
        self.assertEqual(core.swept_level(bars()[-20:])[1],'SHORT_LEVEL_HISTORY')

    def test_swing_is_strict_and_shape_or_follow_through_not_judged(self):
        no_wick=bars();no_wick[-8].open=100;no_wick[-8].close=101
        no_reaction=bars();no_reaction[-7].close=no_reaction[-6].close=108.1
        for data in (no_wick,no_reaction):
            level,reason=core.swept_level(data)
            self.assertEqual((reason,level['price']),('QUALIFIED',100))
        self.assertEqual(set(core.Parameters().__dict__),{'min_age','max_age','radius'})
        for side in (-9,-7):  # an equal neighbour low is not a swing
            equal=bars();equal[side].low=100
            self.assertEqual(core.swept_level(equal)[1],'NO_INTACT_SWING')
        flat=bars();flat[-8].open=flat[-8].high=flat[-8].close=100  # zero-range bar is invalid data
        self.assertEqual(core.swept_level(flat)[1],'NO_INTACT_SWING')

    def test_window_extreme_resweep_is_opt_in_and_symmetric(self):
        data=bars();data[-2].low=98  # pierced one bar ago: spent as a swing
        for short,rows in ((False,data),(True,mirror(data))):
            self.assertEqual(core.swept_level(rows,short=short)[1],'NO_INTACT_SWING')
            level,reason=core.window_extreme_sweep(rows,short=short)
            self.assertEqual((reason,level['price'],level['kind']),('QUALIFIED',140 if short else 100,'WINDOW_EXTREME'))
            record=dict(liquidity_level=level,evaluated_bar_ms=229*H,
                        **{'resistance' if short else 'support':level['price']})
            self.assertTrue(core.evidence_valid(record,short=short))
        deeper=bars();deeper[-20].low=90  # the window low is 90; the wick only reaches 99
        self.assertEqual(core.window_extreme_sweep(deeper)[1],'NO_WINDOW_EXTREME_SWEEP')
        for age in (3,25):  # outside the 4..24 window
            self.assertIsNone(core.window_extreme_sweep(bars(age))[0])
        self.assertEqual(core.window_extreme_sweep(bars()[-20:])[1],'SHORT_LEVEL_HISTORY')
        self.assertEqual(core.window_extreme_sweep(bars(),p=replace(core.Parameters(),radius=0))[1],'INVALID_LEVEL_PARAMETERS')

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
            self.assertEqual(core.swept_level(data)[1],'NO_SWING_WICK_SWEEP')

    def test_any_intact_swing_counts_and_outermost_is_reported(self):
        def two_levels():
            data=bars(age=18)
            data[-8]=B(time=222*H,open=108.,high=109.,low=105.,close=108.,volume=100.)
            return data
        level,_=core.swept_level(two_levels())  # wick takes both swings
        self.assertEqual((level['price'],level['candidate_count'],level['swept_count']),(100,2,2))
        data=two_levels();data[-1].open=104;data[-1].close=104.5  # closes back above the deeper one only
        level,reason=core.swept_level(data)
        self.assertEqual((reason,level['price'],level['swept_count']),('QUALIFIED',100,1))
        data=two_levels();data[-1].low=102  # reaches the nearer swing only
        self.assertEqual(core.swept_level(data)[0]['price'],105)
        data=two_levels();data[-1].low=106
        self.assertEqual(core.swept_level(data)[1],'NO_SWING_WICK_SWEEP')

    def test_scale_invariance_and_no_volume_overfitting(self):
        for factor in (.00001,1,10000):
            data=[B(time=b.time,open=b.open*factor,high=b.high*factor,low=b.low*factor,
                    close=b.close*factor,volume=1) for b in bars()]
            level,reason=core.swept_level(data)
            self.assertEqual(reason,'QUALIFIED')
            self.assertAlmostEqual(level['price']/factor,100)

    def test_invalid_parameters_fail_closed(self):
        for p in (None,replace(core.Parameters(),radius=0),replace(core.Parameters(),min_age=1),
                  replace(core.Parameters(),max_age=200),replace(core.Parameters(),max_age=True)):
            self.assertEqual(core.swept_level(bars(),p=p)[1],'INVALID_LEVEL_PARAMETERS')

    def test_evidence_rejects_missing_bad_time_and_numbers(self):
        for short,data in ((False,bars()),(True,mirror(bars()))):
            level,_=core.swept_level(data,short=short)
            record=dict(liquidity_level=level,evaluated_bar_ms=229*H,
                        **{'resistance' if short else 'support':level['price']})
            self.assertTrue(core.evidence_valid(record,short=short))
            for key,value in (('anchor_ms',229*H),('confirmed_ms',230*H),('price',0),
                              ('anchor_close',float('nan')),('anchor_high',float('inf')),('anchor_open',True),
                              ('side','wrong'),('level_policy','SWING_REACTION_LEVEL_V2')):
                self.assertFalse(core.evidence_valid(dict(record,liquidity_level=dict(level,**{key:value})),short=short))
            self.assertFalse(core.evidence_valid(dict(record,evaluated_bar_ms=260*H),short=short))  # too old
            self.assertFalse(core.evidence_valid({},short=short))


if __name__=='__main__':unittest.main()
