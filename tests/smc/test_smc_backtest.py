import unittest
from unittest.mock import patch

import pandas as pd

from research.smc.smc_backtest import (
    _calculate_result,
    backtest_segment,
    backtest_history,
)


class BacktestResultTests(unittest.TestCase):

    def test_call_win(self):
        self.assertEqual(_calculate_result("CALL", 1.0, 1.1), "WIN")

    def test_call_loss(self):
        self.assertEqual(_calculate_result("CALL", 1.0, 0.9), "LOSS")

    def test_call_draw(self):
        self.assertEqual(_calculate_result("CALL", 1.0, 1.0), "DRAW")

    def test_put_win(self):
        self.assertEqual(_calculate_result("PUT", 1.0, 0.9), "WIN")

    def test_put_loss(self):
        self.assertEqual(_calculate_result("PUT", 1.0, 1.1), "LOSS")

    def test_put_draw(self):
        self.assertEqual(_calculate_result("PUT", 1.0, 1.0), "DRAW")

    def test_invalid_direction_raises(self):
        with self.assertRaises(ValueError):
            _calculate_result("SKIP", 1.0, 1.1)


class BacktestSegmentTests(unittest.TestCase):

    def frame(self, timestamps):
        return pd.DataFrame({
            "open": [1.0] * len(timestamps),
            "high": [1.1] * len(timestamps),
            "low": [0.9] * len(timestamps),
            "close": [1.0] * len(timestamps),
            "volume": [1.0] * len(timestamps),
        }, index=pd.DatetimeIndex(timestamps))

    def signal(self, direction="CALL"):
        return (
            0,
            {
                "direction": direction,
                "reason": "TEST_SIGNAL",
                "features": {"test": True},
            },
        )
    @patch("research.smc.smc_backtest.analyze_smc_batch")
    def test_signal_timestamp_is_next_candle_open(self, mocked):
        df = self.frame(pd.date_range(
            "2026-01-01 00:00",
            periods=2,
            freq="min",
        ))

        mocked.return_value = [self.signal("CALL")]

        result = backtest_segment(df)

        self.assertEqual(
            result[0]["candle_timestamp"],
            pd.Timestamp("2026-01-01 00:00"),
        )
        self.assertEqual(
            result[0]["signal_timestamp"],
            pd.Timestamp("2026-01-01 00:01"),
        )
        self.assertEqual(
            result[0]["entry_timestamp"],
            pd.Timestamp("2026-01-01 00:01"),
        )
        self.assertEqual(
            result[0]["analysis_timestamp"],
            pd.Timestamp("2026-01-01 00:01"),
        )

    @patch("research.smc.smc_backtest.analyze_smc_batch")
    def test_call_uses_next_candle_open_and_close(self, mocked):
        df = self.frame(pd.date_range(
            "2026-01-01", periods=2, freq="min"
        ))
        df.iloc[1, df.columns.get_loc("open")] = 1.0
        df.iloc[1, df.columns.get_loc("close")] = 1.1

        mocked.return_value = [self.signal("CALL")]

        result = backtest_segment(df)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["entry_price"], 1.0)
        self.assertEqual(result[0]["expiry_price"], 1.1)
        self.assertEqual(result[0]["result"], "WIN")
        self.assertEqual(result[0]["status"], "COMPLETED")

    
    @patch("research.smc.smc_backtest.analyze_smc_batch")
    def test_m5_entry_and_expiry_timestamps(self, mocked):
        df = self.frame(pd.date_range(
            "2026-01-01 00:00",
            periods=2,
            freq="5min",
        ))

        df.iloc[1, df.columns.get_loc("open")] = 1.0
        df.iloc[1, df.columns.get_loc("close")] = 1.1

        mocked.return_value = [self.signal("CALL")]

        result = backtest_segment(df, timeframe="M5")

        self.assertEqual(result[0]["status"], "COMPLETED")
        self.assertEqual(
            result[0]["entry_timestamp"],
            pd.Timestamp("2026-01-01 00:05"),
        )
        self.assertEqual(
            result[0]["expiry_timestamp"],
            pd.Timestamp("2026-01-01 00:10"),
        )
        self.assertEqual(result[0]["entry_price"], 1.0)
        self.assertEqual(result[0]["expiry_price"], 1.1)
        self.assertEqual(result[0]["result"], "WIN")

    @patch("research.smc.smc_backtest.analyze_smc_batch")
    def test_m5_gap_before_entry_is_skipped(self, mocked):
        df = self.frame([
            pd.Timestamp("2026-01-01 00:00"),
            pd.Timestamp("2026-01-01 00:10"),
        ])

        mocked.return_value = [self.signal("CALL")]

        result = backtest_segment(df, timeframe="M5")

        self.assertEqual(result[0]["status"], "SKIPPED")
        self.assertEqual(
            result[0]["skip_reason"],
            "MISSING_ENTRY_CANDLE",
        )
    @patch("research.smc.smc_backtest.analyze_smc_batch")
    def test_put_win(self, mocked):
        df = self.frame(pd.date_range(
            "2026-01-01", periods=2, freq="min"
        ))
        df.iloc[1, df.columns.get_loc("open")] = 1.0
        df.iloc[1, df.columns.get_loc("close")] = 0.9

        mocked.return_value = [self.signal("PUT")]

        result = backtest_segment(df)

        self.assertEqual(result[0]["result"], "WIN")

    @patch("research.smc.smc_backtest.analyze_smc_batch")
    def test_missing_entry_candle_is_skipped(self, mocked):
        df = self.frame([
            pd.Timestamp("2026-01-01 00:00"),
        ])

        mocked.return_value = [self.signal()]

        result = backtest_segment(df)

        self.assertEqual(result[0]["status"], "SKIPPED")
        self.assertEqual(
            result[0]["skip_reason"],
            "MISSING_ENTRY_CANDLE",
        )

    @patch("research.smc.smc_backtest.analyze_smc_batch")
    def test_gap_before_entry_is_skipped(self, mocked):
        df = self.frame([
            pd.Timestamp("2026-01-01 00:00"),
            pd.Timestamp("2026-01-01 00:02"),
        ])

        mocked.return_value = [self.signal()]

        result = backtest_segment(df)

        self.assertEqual(result[0]["status"], "SKIPPED")
        self.assertEqual(
            result[0]["skip_reason"],
            "MISSING_ENTRY_CANDLE",
        )

    @patch("research.smc.smc_backtest.analyze_smc_batch")
    def test_skip_signal_is_recorded_as_skipped(self, mocked):
        df = self.frame(pd.date_range(
            "2026-01-01", periods=2, freq="min"
        ))

        mocked.return_value = [
            (
                0,
                {
                    "direction": "SKIP",
                    "reason": "CONFLICTING_CALL_PUT",
                    "features": {},
                },
            )
        ]

        result = backtest_segment(df)

        self.assertEqual(result[0]["status"], "SKIPPED")
        self.assertEqual(
            result[0]["skip_reason"],
            "NO_VALID_DIRECTION",
        )

    def test_unsupported_timeframe_returns_empty(self):
        df = self.frame(pd.date_range(
            "2026-01-01", periods=2, freq="min"
        ))

        self.assertEqual(
            backtest_segment(df, timeframe="M15"),
            [],
        )

    def test_invalid_input_returns_empty(self):
        self.assertEqual(
            backtest_segment(None, timeframe="M1"),
            [],
        )


class BacktestHistoryTests(unittest.TestCase):

    @patch("research.smc.smc_backtest.backtest_segment")
    def test_history_is_split_into_contiguous_segments(self, mocked):
        timestamps = [
            pd.Timestamp("2026-01-01 00:00"),
            pd.Timestamp("2026-01-01 00:01"),
            pd.Timestamp("2026-01-01 00:05"),
            pd.Timestamp("2026-01-01 00:06"),
        ]

        df = pd.DataFrame({
            "open": [1.0] * 4,
            "high": [1.1] * 4,
            "low": [0.9] * 4,
            "close": [1.0] * 4,
            "volume": [1.0] * 4,
        }, index=pd.DatetimeIndex(timestamps))

        mocked.side_effect = lambda segment, **kwargs: [
            {"rows": len(segment)}
        ]

        result = backtest_history(df, "M1")

        self.assertEqual(
            [item["rows"] for item in result],
            [2, 2],
        )

    def test_empty_history_returns_empty(self):
        df = pd.DataFrame(
            columns=["open", "high", "low", "close", "volume"],
            index=pd.DatetimeIndex([]),
        )

        self.assertEqual(backtest_history(df), [])


if __name__ == "__main__":
    unittest.main()