from __future__ import annotations

import unittest

from stock_scanner.universe_us import is_us_common_tradable, us_financial_health_ok


class UniverseUSTests(unittest.TestCase):
    def test_is_us_common_tradable(self):
        # Valid common stock
        valid_item = {
            "symbolCode": "AAPL",
            "stockNameEng": "Apple Inc.",
            "isEtf": False,
            "stockEndType": "stock",
            "tradeStopType": {"code": "1", "name": "TRADING"},
        }
        self.assertTrue(is_us_common_tradable(valid_item))

        # ETF should be excluded
        etf_item = dict(valid_item, isEtf=True)
        self.assertFalse(is_us_common_tradable(etf_item))

        # SPAC should be excluded
        spac_item = dict(valid_item, stockNameEng="Churchill Capital SPAC IV")
        self.assertFalse(is_us_common_tradable(spac_item))

        # Trade suspended stock
        suspended_item = dict(valid_item, tradeStopType={"code": "2", "name": "STOP"})
        self.assertFalse(is_us_common_tradable(suspended_item))

        # Warrants or preferred shares with symbols containing space or +
        warrant_item = dict(valid_item, symbolCode="BRK B")
        self.assertFalse(is_us_common_tradable(warrant_item))

    def test_us_financial_health_ok(self):
        # Healthy company with positive net income
        healthy_payload = {
            "trTitleList": [
                {"key": "2023", "isConsensus": "N"},
                {"key": "2024", "isConsensus": "N"},
            ],
            "rowList": [
                {"title": "당기순이익", "columns": {"2023": {"value": "100.0"}, "2024": {"value": "150.0"}}},
                {"title": "PBR", "columns": {"2024": {"value": "2.5"}}},
            ],
        }
        self.assertTrue(us_financial_health_ok(healthy_payload))

        # Unhealthy company with consecutive multi-year losses
        unhealthy_payload = {
            "trTitleList": [
                {"key": "2023", "isConsensus": "N"},
                {"key": "2024", "isConsensus": "N"},
            ],
            "rowList": [
                {"title": "당기순이익", "columns": {"2023": {"value": "-500.0"}, "2024": {"value": "-600.0"}}},
                {"title": "PBR", "columns": {"2024": {"value": "1.2"}}},
            ],
        }
        self.assertFalse(us_financial_health_ok(unhealthy_payload))

        # Negative PBR (Capital impairment)
        impaired_payload = {
            "trTitleList": [{"key": "2024", "isConsensus": "N"}],
            "rowList": [
                {"title": "당기순이익", "columns": {"2024": {"value": "50.0"}}},
                {"title": "PBR", "columns": {"2024": {"value": "-0.5"}}},
            ],
        }
        self.assertFalse(us_financial_health_ok(impaired_payload))


if __name__ == "__main__":
    unittest.main()
