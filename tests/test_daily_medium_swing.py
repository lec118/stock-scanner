import unittest
from datetime import datetime, timedelta, timezone

from stock_scanner.models import Bar, Symbol
from stock_scanner.scanner import _select_daily_signal
from stock_scanner.signals import render_telegram
from stock_scanner.strategies import daily_medium_swing

KST = timezone(timedelta(hours=9))


def dried_turnup_fixture_bars() -> list[Bar]:
    """Synthetic bars forming a rising trend, ignition spike, dried pullback, and turn-up."""
    start = datetime(2026, 3, 1, tzinfo=KST)
    bars: list[Bar] = []

    # 85 base bars trending smoothly upward (establishes 175m & daily MA stack)
    for i in range(85):
        c = 10_000.0 + i * 50.0
        bars.append(Bar(
            "457190", "1d", start + timedelta(days=i),
            c - 20, c + 60, c - 60, c, 100_000,
            estimated_traded_value=c * 100_000, is_complete=True,
        ))

    # Prior local peak so nearest_resistance exists above signal close
    bars[75] = Bar(
        "457190", "1d", start + timedelta(days=75),
        14_900.0, 15_600.0, 14_800.0, 15_100.0, 150_000,
        estimated_traded_value=15_100.0 * 150_000, is_complete=True,
    )

    # Bar 85: Institutional Ignition Spike (+5.6%, 2.8x volume)
    ign_open = 14_200.0
    ign_close = 15_000.0
    bars.append(Bar(
        "457190", "1d", start + timedelta(days=85),
        ign_open, 15_100.0, 14_150.0, ign_close, 280_000,
        estimated_traded_value=ign_close * 280_000, is_complete=True,
    ))

    # Bars 86-88: 3-day Dried-Volume Pullback (volume drops to ~30% of ignition)
    pullback_specs = [
        (14_950.0, 15_000.0, 14_650.0, 14_700.0, 110_000),
        (14_700.0, 14_750.0, 14_450.0, 14_500.0, 85_000),
        (14_500.0, 14_550.0, 14_380.0, 14_420.0, 75_000),
    ]
    for offset, (o, h, l, c, vol) in enumerate(pullback_specs, start=1):
        bars.append(Bar(
            "457190", "1d", start + timedelta(days=85 + offset),
            o, h, l, c, vol,
            estimated_traded_value=c * vol, is_complete=True,
        ))

    # Bar 89: Signal Bar — First Clean Bullish Turn-Up (+2.6%, minimal upper wick)
    sig_open = 14_450.0
    sig_close = 14_800.0
    bars.append(Bar(
        "457190", "1d", start + timedelta(days=89),
        sig_open, 14_840.0, 14_420.0, sig_close, 140_000,
        estimated_traded_value=sig_close * 140_000, is_complete=True,
    ))
    return bars


def higher_low_w_fixture_bars() -> list[Bar]:
    """Synthetic bars forming a rising trend and a Higher-Low W double bottom on SMA20."""
    start = datetime(2026, 3, 1, tzinfo=KST)
    bars: list[Bar] = []

    for i in range(80):
        c = 20_000.0 + i * 80.0
        bars.append(Bar(
            "011200", "1d", start + timedelta(days=i),
            c - 30, c + 90, c - 90, c, 100_000,
            estimated_traded_value=c * 100_000, is_complete=True,
        ))

    # Left trough around day 82 (low = 25,600, high volume 160k)
    w_sequence = [
        (26_300.0, 26_400.0, 25_900.0, 26_000.0, 120_000),  # 80
        (26_000.0, 26_100.0, 25_750.0, 25_800.0, 130_000),  # 81
        (25_800.0, 25_900.0, 25_600.0, 25_750.0, 160_000),  # 82: Left trough (low 25,600)
        (25_780.0, 26_500.0, 25_750.0, 26_400.0, 140_000),  # 83
        (26_400.0, 27_400.0, 26_350.0, 27_200.0, 150_000),  # 84: Middle crest (high 27,400)
        (27_200.0, 27_600.0, 26_900.0, 27_000.0, 130_000),  # 85: Resistance peak (27,600)
        (27_000.0, 27_050.0, 26_400.0, 26_500.0, 100_000),  # 86
        (26_500.0, 26_550.0, 26_100.0, 26_200.0, 90_000),   # 87
        (26_200.0, 26_250.0, 25_950.0, 26_050.0, 80_000),   # 88: Right trough (low 25,950 > 25,600, vol 80k <= 160k*0.85)
        (26_080.0, 26_650.0, 26_050.0, 26_600.0, 135_000),  # 89: Signal turn-up (close 26,600 > prev.high 26,250)
    ]
    for idx, (o, h, l, c, vol) in enumerate(w_sequence, start=80):
        bars.append(Bar(
            "011200", "1d", start + timedelta(days=idx),
            o, h, l, c, vol,
            estimated_traded_value=c * vol, is_complete=True,
        ))
    return bars


class DailyMediumSwingTests(unittest.TestCase):
    def test_dried_turnup_detected_with_2step_ratchet(self):
        bars = dried_turnup_fixture_bars()
        cfg = {"enabled": True, "require_175m_ma_alignment": True}
        res = daily_medium_swing.evaluate(
            Symbol("457190", "이수스페셜티케미컬", "KOSPI"),
            bars,
            cfg,
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNotNone(res)
        self.assertEqual("DAILY_MEDIUM_SWING", res.stage)
        self.assertEqual("DRIED_TURNUP", res.evidence["pattern_type"])
        self.assertAlmostEqual(round(bars[-1].close * 1.02, 2), res.evidence["tp1_price"])
        self.assertAlmostEqual(round(bars[-1].close * 1.003, 2), res.evidence["bep_price"])
        self.assertIn("runner_sma20", res.evidence)
        self.assertLessEqual(res.evidence["vol_dry_ratio"], 0.50)

    def test_higher_low_w_detected(self):
        bars = higher_low_w_fixture_bars()
        cfg = {
            "enabled": True,
            "enable_dried_turnup": False,
            "enable_higher_low_w": True,
            "require_175m_ma_alignment": True,
        }
        res = daily_medium_swing.evaluate(
            Symbol("011200", "HMM", "KOSPI"),
            bars,
            cfg,
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNotNone(res)
        self.assertEqual("DAILY_MEDIUM_SWING", res.stage)
        self.assertEqual("HIGHER_LOW_W", res.evidence["pattern_type"])
        self.assertGreater(res.evidence["higher_low_pct"], 0.0)
        self.assertLessEqual(res.evidence["right_left_vol_ratio"], 0.85)

    def test_rejects_when_pullback_volume_does_not_dry_up(self):
        bars = dried_turnup_fixture_bars()
        # Inflate volume on all pullback bars so volume never dries up
        for i in (-4, -3, -2):
            b = bars[i]
            bars[i] = Bar(
                b.symbol, b.timeframe, b.timestamp, b.open, b.high, b.low, b.close,
                260_000, estimated_traded_value=b.close * 260_000, is_complete=True,
            )
        cfg = {
            "enabled": True,
            "enable_dried_turnup": True,
            "enable_higher_low_w": False,
        }
        res = daily_medium_swing.evaluate(
            Symbol("457190", "이수스페셜티케미컬", "KOSPI"),
            bars,
            cfg,
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNone(res)

    def test_rejects_overextended_vertical_spike_signal(self):
        bars = dried_turnup_fixture_bars()
        last = bars[-1]
        # +9.5% vertical spike on signal bar -> must be rejected to prevent chasing
        spiked_close = bars[-2].close * 1.095
        bars[-1] = Bar(
            last.symbol, last.timeframe, last.timestamp,
            last.open, spiked_close + 50, last.low, spiked_close,
            last.volume, estimated_traded_value=spiked_close * last.volume, is_complete=True,
        )
        cfg = {"enabled": True}
        res = daily_medium_swing.evaluate(
            Symbol("457190", "이수스페셜티케미컬", "KOSPI"),
            bars,
            cfg,
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNone(res)

    def test_telegram_rendering_includes_2step_ratchet_guide(self):
        bars = dried_turnup_fixture_bars()
        res = daily_medium_swing.evaluate(
            Symbol("457190", "이수스페셜티케미컬", "KOSPI"),
            bars,
            {"enabled": True},
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNotNone(res)
        msg = render_telegram(res)
        self.assertIn("중기 스윙 트랙", msg)
        self.assertIn("라이언 검증", msg)
        self.assertIn("눌림 세력분배봉 0건", msg)
        self.assertIn("1차 반익절(50%)", msg)
        self.assertIn("본절래칫(BEP)", msg)
        self.assertIn("2차 추세러너(50%)", msg)

    def test_rejects_pullback_with_heavy_distribution_candle(self):
        bars = dried_turnup_fixture_bars()
        # Inject a high-volume bearish distribution candle (-3.5% drop on 1.6x volume) on first pullback bar
        b_dist = bars[-4]
        prev_c = bars[-5].close
        dist_open = prev_c * 1.002
        dist_close = prev_c * 0.964
        bars[-4] = Bar(
            b_dist.symbol, b_dist.timeframe, b_dist.timestamp,
            dist_open, dist_open + 30, dist_close - 20, dist_close,
            170_000, estimated_traded_value=dist_close * 170_000, is_complete=True,
        )
        res = daily_medium_swing.evaluate(
            Symbol("457190", "이수스페셜티케미컬", "KOSPI"),
            bars,
            {"enabled": True, "enable_higher_low_w": False},
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNone(res)

    def test_rejects_turnup_without_volume_expansion(self):
        bars = dried_turnup_fixture_bars()
        last = bars[-1]
        # Shrink signal bar volume below 1.15x of prior dried bar (75,000)
        bars[-1] = Bar(
            last.symbol, last.timeframe, last.timestamp,
            last.open, last.high, last.low, last.close,
            78_000, estimated_traded_value=last.close * 78_000, is_complete=True,
        )
        res = daily_medium_swing.evaluate(
            Symbol("457190", "이수스페셜티케미컬", "KOSPI"),
            bars,
            {"enabled": True},
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNone(res)

    def test_select_daily_signal_prioritizes_medium_swing(self):
        bars = dried_turnup_fixture_bars()
        med_res = daily_medium_swing.evaluate(
            Symbol("457190", "이수스페셜티케미컬", "KOSPI"),
            bars,
            {"enabled": True},
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNotNone(med_res)
        selected = _select_daily_signal(None, None, None, med_res)
        self.assertEqual(1, len(selected))
        self.assertEqual("DAILY_MEDIUM_SWING", selected[0].stage)

    def test_post_close_1540_scan_evaluates_same_day_completed_bar(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from stock_scanner.cli import make_scan_once

        bars = dried_turnup_fixture_bars()
        last_bar_date = bars[-1].timestamp.date()
        # Simulate running at 15:40 KST on the exact day of the signal bar
        simulated_now = datetime(
            last_bar_date.year, last_bar_date.month, last_bar_date.day,
            15, 40, tzinfo=KST,
        )
        symbol = Symbol("457190", "이수스페셜티케미컬", "KOSPI")

        class MockProvider:
            def daily_bars(self, sym, count=220):
                return bars

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = {
                "scanner": {
                    "database": "state/scanner.sqlite",
                    "symbols_file": "data/reference/symbols.csv",
                    "daily_only": True,
                    "daily_scan_hour": 15,
                    "daily_scan_minute": 40,
                    "daily_history_bars": 220,
                    "minimum_daily_value_krw": 0,
                },
                "daily_medium_swing": {"enabled": True},
                "telegram": {"enabled": False, "candidate_alerts": True},
            }
            import io
            from contextlib import redirect_stdout
            with (
                patch("stock_scanner.cli.provider_from", return_value=MockProvider()),
                patch("stock_scanner.cli.load_symbols", return_value=[symbol]),
                patch("stock_scanner.cli.datetime") as mock_dt,
                redirect_stdout(io.StringIO()),
            ):
                mock_dt.now.return_value = simulated_now
                symbols_path = root / "data/reference/symbols.csv"
                symbols_path.parent.mkdir(parents=True, exist_ok=True)
                symbols_path.write_text("code,name,market,security_type,enabled\n", encoding="utf-8")

                scan_once, store, tracker = make_scan_once(root, settings, market="krx", timeframe="daily")
                try:
                    ok = scan_once()
                    self.assertTrue(ok)
                    eval_count = store.connection.execute(
                        "SELECT COUNT(*) FROM evaluations WHERE stage='DAILY_MEDIUM_SWING'"
                    ).fetchone()[0]
                    self.assertEqual(1, eval_count)
                finally:
                    tracker.close()
                    store.close()

    def test_invalid_config_fails_closed(self):
        bars = dried_turnup_fixture_bars()
        sym = Symbol("457190", "이수스페셜티케미컬", "KOSPI")
        session_dt = bars[-1].timestamp.date() + timedelta(days=1)
        # Boolean or inverted min/max range must fail closed (return None)
        self.assertIsNone(daily_medium_swing.evaluate(
            sym, bars, {"enabled": True, "max_vol_dry_ratio": True}, session_dt,
        ))
        self.assertIsNone(daily_medium_swing.evaluate(
            sym, bars, {"enabled": True, "min_signal_change_pct": 0.08, "max_signal_change_pct": 0.02}, session_dt,
        ))

    def test_vcp_breakout_detected_and_rendered(self):
        start = datetime(2026, 3, 1, tzinfo=KST)
        bars: list[Bar] = []
        # 80 bars trending upward smoothly
        for i in range(80):
            c = 20_000.0 + i * 60.0
            bars.append(Bar(
                "012450", "1d", start + timedelta(days=i),
                c - 20, c + 50, c - 50, c, 100_000,
                estimated_traded_value=c * 100_000, is_complete=True,
            ))
        # 8-bar VCP tight base (left 4 bars ~4.5% range, right 4 bars ~2.2% range with dried volume)
        vcp_specs = [
            (24_800.0, 25_000.0, 24_000.0, 24_600.0, 110_000),
            (24_600.0, 24_950.0, 24_100.0, 24_700.0, 105_000),
            (24_700.0, 25_000.0, 24_200.0, 24_650.0, 100_000),
            (24_650.0, 24_900.0, 24_300.0, 24_750.0, 95_000),
            # Right half: tighter range + volume dry-up
            (24_750.0, 24_950.0, 24_500.0, 24_800.0, 75_000),
            (24_800.0, 24_980.0, 24_600.0, 24_850.0, 68_000),
            (24_850.0, 24_980.0, 24_680.0, 24_900.0, 62_000),
            (24_900.0, 25_000.0, 24_750.0, 24_920.0, 60_000),
        ]
        for offset, (o, h, l, c, vol) in enumerate(vcp_specs):
            bars.append(Bar(
                "012450", "1d", start + timedelta(days=80 + offset),
                o, h, l, c, vol,
                estimated_traded_value=c * vol, is_complete=True,
            ))
        # Breakout bar clearing 25,000 pivot to 25,550 (+2.53%) on 165,000 volume
        bars.append(Bar(
            "012450", "1d", start + timedelta(days=88),
            24_980.0, 25_650.0, 24_950.0, 25_550.0, 165_000,
            estimated_traded_value=25_550.0 * 165_000, is_complete=True,
        ))
        res = daily_medium_swing.evaluate(
            Symbol("012450", "한화에어로스페이스", "KOSPI"),
            bars,
            {
                "enabled": True,
                "enable_vcp_breakout": True,
                "enable_dried_turnup": False,
                "enable_higher_low_w": False,
            },
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNotNone(res)
        self.assertEqual("VCP_BREAKOUT", res.evidence["pattern_type"])
        self.assertEqual(25_000.0, res.evidence["pivot_price"])
        msg = render_telegram(res)
        self.assertIn("VCP 박스돌파", msg)
        self.assertIn("25,000", msg)


if __name__ == "__main__":
    unittest.main()

