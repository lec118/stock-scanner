import tempfile
import unittest
from pathlib import Path

from stock_scanner.universe import (
    financial_health_ok, is_common_tradable, refresh_symbols_file, select_market_symbols,
)


def item(code, name, cap, value, end_type="stock"):
    return {
        "itemCode": code, "stockName": name, "stockEndType": end_type,
        "tradableStatusCode": "ok", "marketValueRaw": str(cap),
        "accumulatedTradingValueRaw": str(value),
    }


class FakeUniverse:
    def market_records(self, market):
        prefix = "1" if market == "KOSPI" else "2"
        return [item(prefix + "00001", market + "중소형", 50_000_000_000, 8_000_000_000)]

    def risk_codes(self):
        return set()

    def financially_healthy(self, code):
        return True


class UniverseTests(unittest.TestCase):
    def test_excludes_spac_preferred_and_etf(self):
        self.assertFalse(is_common_tradable(item("123456", "테스트스팩", 1, 1)))
        self.assertFalse(is_common_tradable(item("123457", "테스트우", 1, 1)))
        self.assertFalse(is_common_tradable(item("123458", "테스트ETF", 1, 1, "etf")))
        self.assertTrue(is_common_tradable(item("123459", "테스트", 1, 1)))

    def test_selects_by_liquidity_not_market_cap(self):
        records = [
            item("100001", "대형", 5_000_000_000_000, 6_000_000_000),
            item("100002", "중소형", 60_000_000_000, 20_000_000_000),
        ]
        selected = select_market_symbols(
            records, "KOSPI", minimum_market_cap_krw=30_000_000_000,
            minimum_trading_value_krw=5_000_000_000, limit=1,
        )
        self.assertEqual("100002", selected[0].code)

    def test_refresh_is_atomic_and_includes_both_markets(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "symbols.csv"
            counts = refresh_symbols_file(target, FakeUniverse(), limit_per_market=10)
            text = target.read_text(encoding="utf-8-sig")
            self.assertEqual(2, counts["total"])
            self.assertIn("KOSPI중소형", text)
            self.assertIn("KOSDAQ중소형", text)

    def test_financial_filter_rejects_high_debt_and_persistent_losses(self):
        def payload(debt, operating, net):
            keys = ["2023", "2024", "2025"]
            def row(title, values):
                return {"title": title, "columns": {key: {"value": str(value)} for key, value in zip(keys, values)}}
            return {"financeInfo": {
                "trTitleList": [{"key": key, "isConsensus": "N"} for key in keys],
                "rowList": [row("부채비율", [100, 120, debt]), row("BPS", [10, 11, 12]),
                            row("영업이익", operating), row("당기순이익", net)],
            }}
        self.assertFalse(financial_health_ok(payload(350, [1, 2, 3], [1, 2, 3])))
        self.assertFalse(financial_health_ok(payload(100, [-1, -2, -3], [-1, -2, -3])))
        self.assertTrue(financial_health_ok(payload(100, [-1, 2, 3], [-1, 1, 2])))

    def test_risk_pagination_duplicate_fails_closed(self):
        from stock_scanner.universe import NaverUniverseProvider

        provider = NaverUniverseProvider(min_interval=0)
        repeated = [{"itemcode": f"{index:06d}"} for index in range(100)]
        provider._get_json = lambda url: repeated
        with self.assertRaisesRegex(RuntimeError, "pagination repeated"):
            provider.risk_codes()


if __name__ == "__main__":
    unittest.main()
