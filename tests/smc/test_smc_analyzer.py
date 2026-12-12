import unittest
import pandas as pd

from research.smc.smc_analyzer import analyze_smc, SMCConfig


class AnalyzerInputTests(unittest.TestCase):
    def frame(self, n=40):
        idx = pd.date_range("2026-01-01", periods=n, freq="min")
        return pd.DataFrame({
            "open": [1.0] * n, "high": [1.1] * n,
            "low": [0.9] * n, "close": [1.0] * n,
            "volume": [1.0] * n,
        }, index=idx)

    def test_empty_input_returns_skip(self):
        df = pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        result = analyze_smc(df)
        self.assertEqual(result["direction"], "SKIP")
        self.assertEqual(result["reason"], "NO_CANDLES")

    def test_unsupported_timeframe_returns_skip(self):
        self.assertEqual(analyze_smc(self.frame(), "M15")["reason"], "UNSUPPORTED_TIMEFRAME")

    def test_bad_ohlc_is_rejected(self):
        df = self.frame()
        df.iloc[0, df.columns.get_loc("high")] = 0.8
        self.assertEqual(analyze_smc(df)["reason"], "INVALID_OHLC_RELATION")

    def test_insufficient_history_returns_skip(self):
        self.assertEqual(analyze_smc(self.frame(8))["reason"], "INSUFFICIENT_HISTORY")

    def test_duplicate_timestamp_is_rejected(self):
        df = self.frame()
        df.index = list(df.index[:-1]) + [df.index[-2]]
        self.assertEqual(analyze_smc(df)["reason"], "INVALID_CANDLE_TIMESTAMPS")

    def test_non_finite_value_is_rejected(self):
        df = self.frame()
        df.iloc[-1, df.columns.get_loc("close")] = float("nan")
        self.assertEqual(analyze_smc(df)["reason"], "NON_FINITE_OHLCV")

    def test_preliminary_never_marks_final(self):
        df = self.frame()
        result = analyze_smc(df, candle_state="PRELIMINARY")
        self.assertFalse(result["features"]["is_final"])

    def test_invalid_candle_state(self):
        self.assertEqual(analyze_smc(self.frame(), candle_state="LIVE")["reason"], "UNSUPPORTED_CANDLE_STATE")

    def test_invalid_config(self):
        self.assertEqual(analyze_smc(self.frame(), config=SMCConfig(pivot_left=0))["reason"], "INVALID_CONFIG")


if __name__ == "__main__":
    unittest.main()
