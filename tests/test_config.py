import unittest

from stock_scanner.config import _load_simple_toml


class ConfigTests(unittest.TestCase):
    def test_python_310_fallback_subset(self):
        parsed = _load_simple_toml('[scanner]\npoll_seconds = 60\nallow = true\nname = "KST"\nratio = 1.5\n')
        self.assertEqual(60, parsed["scanner"]["poll_seconds"])
        self.assertTrue(parsed["scanner"]["allow"])
        self.assertEqual("KST", parsed["scanner"]["name"])
        self.assertEqual(1.5, parsed["scanner"]["ratio"])


    def test_cli_default_market_is_all(self):
        from stock_scanner.cli import parser
        p = parser()
        self.assertEqual("all", p.parse_args(["run"]).market)
        self.assertEqual("all", p.parse_args(["refresh-universe"]).market)


if __name__ == "__main__":
    unittest.main()
