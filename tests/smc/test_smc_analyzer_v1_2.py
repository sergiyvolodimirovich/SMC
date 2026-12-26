import unittest
from unittest.mock import patch

import pandas as pd

from research.smc.smc_analyzer_v1_2 import (
    analyze_smc,
    analyze_smc_batch,
    SMCConfig,
    _update_pending_sweep,
    _expire_pending_sweeps,
    _update_sweep_confirmation,
    _is_displacement,
    _detect_sweep,
    _detect_fvg,
    _detect_order_block,
)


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
        invalid_configs = [
            SMCConfig(atr_period=1),
            SMCConfig(pivot_left=0),
            SMCConfig(pivot_right=0),
            SMCConfig(sweep_confirmation_bars=0),
            SMCConfig(liquidity_lookback=0),
            SMCConfig(equal_level_atr=-0.1),
            SMCConfig(displacement_atr=0),
            SMCConfig(displacement_atr=-1),
            SMCConfig(pivot_left=1.5),
            SMCConfig(liquidity_lookback=True),
            SMCConfig(equal_level_atr=float("nan")),
            SMCConfig(displacement_atr=float("inf")),
        ]

        for config in invalid_configs:
            with self.subTest(config=config):
                self.assertEqual(
                    analyze_smc(self.frame(), config=config)["reason"],
                    "INVALID_CONFIG",
                )


class SweepStateTests(unittest.TestCase):

    def test_repeated_sweep_preserves_displacement_but_resets_structure(self):
        pending = {"CALL": None, "PUT": None}

        event = _update_pending_sweep(
            pending, "CALL", 10, 1.1000, 5, 0.001
        )

        _update_sweep_confirmation(
            event,
            11,
            displacement_direction="BULLISH",
        )

        _update_sweep_confirmation(
            event,
            11,
            structure_break_direction="BULLISH",
            structure_event="BOS",
        )

        repeated = _update_pending_sweep(
            pending, "CALL", 12, 1.1005, 5, 0.001
        )

        self.assertEqual(repeated["repeats"], 2)
        self.assertEqual(repeated["index"], 12)

        self.assertTrue(repeated["displacement"])
        self.assertEqual(repeated["displacement_index"], 11)

        self.assertFalse(repeated["structure_break"])
        self.assertIsNone(repeated["break_index"])
        self.assertIsNone(repeated["structure_event"])

    def test_sweep_expires_after_confirmation_window(self):
        pending = {"CALL": None, "PUT": None}

        _update_pending_sweep(pending, "CALL", 10, 1.1000)

        self.assertEqual(_expire_pending_sweeps(pending, 15), [])
        self.assertIsNotNone(pending["CALL"])

        expired = _expire_pending_sweeps(pending, 16)

        self.assertEqual(expired, ["CALL"])
        self.assertIsNone(pending["CALL"])

    def test_wrong_direction_does_not_confirm(self):
        pending = {"CALL": None, "PUT": None}
        event = _update_pending_sweep(pending, "CALL", 10, 1.1000)

        confirmed = _update_sweep_confirmation(
            event,
            11,
            displacement_direction="BEARISH",
            structure_break_direction="BEARISH",
        )

        self.assertFalse(confirmed)
        self.assertFalse(event["displacement"])
        self.assertFalse(event["structure_break"])

    def test_same_candle_can_confirm_both_conditions(self):
        pending = {"CALL": None, "PUT": None}
        event = _update_pending_sweep(pending, "CALL", 10, 1.1000)

        confirmed = _update_sweep_confirmation(
            event,
            10,
            displacement_direction="BULLISH",
            structure_break_direction="BULLISH",
            structure_event="CHoCH",
        )

        self.assertTrue(confirmed)
        self.assertTrue(event["displacement"])
        self.assertTrue(event["structure_break"])
        self.assertEqual(event["structure_event"], "CHoCH")


class HelperFunctionTests(unittest.TestCase):

    def test_bullish_displacement(self):
        row = pd.Series({
            "open": 1.1000,
            "close": 1.1012,
        })

        result = _is_displacement(row, 0.001)

        self.assertEqual(result, "BULLISH")

    def test_bearish_displacement(self):
        row = pd.Series({
            "open": 1.1012,
            "close": 1.1000,
        })

        result = _is_displacement(row, 0.001)

        self.assertEqual(result, "BEARISH")

    def test_small_body_is_not_displacement(self):
        row = pd.Series({
            "open": 1.1000,
            "close": 1.1005,
        })

        result = _is_displacement(row, 0.001)

        self.assertIsNone(result)

    def test_bullish_sweep(self):
        row = pd.Series({
            "high": 1.1010,
            "low": 1.0990,
            "close": 1.1005,
        })

        self.assertTrue(_detect_sweep(row, 1.1000, "CALL"))

    def test_bearish_sweep(self):
        row = pd.Series({
            "high": 1.1010,
            "low": 1.0990,
            "close": 1.0995,
        })

        self.assertTrue(_detect_sweep(row, 1.1000, "PUT"))

    def test_sweep_without_reclaim_is_rejected(self):
        row = pd.Series({
            "high": 1.1005,
            "low": 1.0990,
            "close": 1.0995,
        })

        self.assertFalse(_detect_sweep(row, 1.1000, "CALL"))

    def test_bullish_fvg(self):
        data = pd.DataFrame([
            {"open": 1.1000, "high": 1.1010, "low": 1.0995, "close": 1.1005},
            {"open": 1.1010, "high": 1.1030, "low": 1.1005, "close": 1.1025},
            {"open": 1.1020, "high": 1.1035, "low": 1.1015, "close": 1.1030},
        ])

        atr = pd.Series([0.001, 0.001, 0.001])

        result = _detect_fvg(data, atr, 2, "BULLISH")

        self.assertIsNotNone(result)
        self.assertEqual(result["type"], "BULLISH")
        self.assertAlmostEqual(result["low"], 1.1010)
        self.assertAlmostEqual(result["high"], 1.1015)
        self.assertEqual(result["displacement_index"], 1)

    def test_fvg_without_gap_is_rejected(self):
        data = pd.DataFrame([
            {"open": 1.1000, "high": 1.1010, "low": 1.0995, "close": 1.1005},
            {"open": 1.1005, "high": 1.1020, "low": 1.1000, "close": 1.1015},
            {"open": 1.1010, "high": 1.1025, "low": 1.1005, "close": 1.1020},
        ])

        atr = pd.Series([0.001, 0.001, 0.001])

        result = _detect_fvg(data, atr, 2, "BULLISH")

        self.assertIsNone(result)

    def test_bullish_order_block_uses_full_candle_range(self):
        data = pd.DataFrame([
            {"open": 1.1005, "high": 1.1020, "low": 1.0990, "close": 1.0995},
            {"open": 1.0995, "high": 1.1010, "low": 1.0990, "close": 1.1005},
            {"open": 1.1005, "high": 1.1030, "low": 1.1000, "close": 1.1025},
        ])

        result = _detect_order_block(data, 2, "BULLISH")

        self.assertEqual(result["type"], "BULLISH")
        self.assertAlmostEqual(result["low"], 1.0990)
        self.assertAlmostEqual(result["high"], 1.1020)
        self.assertEqual(result["index"], 0)
        self.assertFalse(result["confirmed"])

    def test_order_block_missing_opposite_candle(self):
        data = pd.DataFrame([
            {"open": 1.1000, "high": 1.1010, "low": 1.0990, "close": 1.1005},
            {"open": 1.1005, "high": 1.1020, "low": 1.1000, "close": 1.1015},
        ])

        result = _detect_order_block(data, 1, "BULLISH")

        self.assertIsNone(result)


class AnalyzerIntegrationTests(unittest.TestCase):

    def test_sweep_displacement_bos_and_order_block_integration(self):
        index = pd.date_range(
            "2026-01-01",
            periods=7,
            freq="min",
        )

        df = pd.DataFrame(
            {
                "open": [
                    1.1000,
                    1.1005,
                    1.1000,
                    1.1000,
                    1.1010,
                    1.1000,
                    1.0990,
                ],
                "high": [
                    1.1010,
                    1.1020,
                    1.1050,
                    1.1030,
                    1.1030,
                    1.1020,
                    1.1080,
                ],
                "low": [
                    1.0990,
                    1.0995,
                    1.0950,
                    1.0970,
                    1.0940,
                    1.0980,
                    1.0980,
                ],
                "close": [
                    1.1005,
                    1.1010,
                    1.1000,
                    1.1010,
                    1.1000,
                    1.0990,
                    1.1060,
                ],
                "volume": [1, 1, 1, 1, 1, 1, 1],
            },
            index=index,
        )

        config = SMCConfig(
            atr_period=2,
            pivot_left=1,
            pivot_right=1,
            sweep_confirmation_bars=5,
        )

        def fake_pivot(data, pivot, now, left, right):
            if pivot == 2 and now == 3:
                return True, True
            return False, False

        def fake_displacement(row, atr_value, threshold=1.0):
            if row.name == df.index[6]:
                return "BULLISH"
            return None

        with patch(
            "research.smc.smc_analyzer_v1_2._pivot_confirmed",
            side_effect=fake_pivot,
        ), patch(
            "research.smc.smc_analyzer_v1_2._is_displacement",
            side_effect=fake_displacement,
        ):
            result = analyze_smc(df, config=config)
            batch_results = analyze_smc_batch(df, config=config)

            for batch_index, batch_result in batch_results:
                prefix_result = analyze_smc(
                    df.iloc[:batch_index + 1],
                    config=config,
                )
                self.assertEqual(batch_result, prefix_result)

        self.assertEqual(len(batch_results), 1)
        self.assertEqual(batch_results[0][0], 6)
        self.assertEqual(batch_results[0][1], result)

        self.assertEqual(result["direction"], "CALL")
        self.assertEqual(
            result["reason"],
            "SWEEP_DISPLACEMENT_STRUCTURE_BREAK_CONFIRMED",
        )

        event = result["features"]["confirmed_event"]

        self.assertEqual(event["structure_event"], "BOS")
        self.assertEqual(event["sweep_index"], 4)
        self.assertEqual(event["displacement_index"], 6)
        self.assertEqual(event["break_index"], 6)

        ob = result["features"]["order_block"]

        self.assertIsNotNone(ob)
        self.assertEqual(ob["type"], "BULLISH")
        self.assertEqual(ob["index"], 5)
        self.assertTrue(ob["confirmed"])
        self.assertAlmostEqual(ob["low"], 1.098)
        self.assertAlmostEqual(ob["high"], 1.102)


    def test_choch_signal_does_not_confirm_order_block(self):
        index = pd.date_range(
            "2026-01-01",
            periods=9,
            freq="min",
        )

        df = pd.DataFrame(
            {
                "open": [
                    1.1000, 1.1000, 1.1000,
                    1.1000, 1.1000, 1.1000,
                    1.0880, 1.0900, 1.0900,
                ],
                "high": [
                    1.1020, 1.1100, 1.1030,
                    1.1050, 1.1040, 1.1030,
                    1.0900, 1.0920, 1.1120,
                ],
                "low": [
                    1.0980, 1.0900, 1.0970,
                    1.0850, 1.0900, 1.0870,
                    1.0800, 1.0880, 1.0890,
                ],
                "close": [
                    1.1005, 1.1005, 1.1010,
                    1.1000, 1.1010, 1.1000,
                    1.0870, 1.0890, 1.1100,
                ],
                "volume": [1] * 9,
            },
            index=index,
        )

        config = SMCConfig(
            atr_period=2,
            pivot_left=1,
            pivot_right=1,
            sweep_confirmation_bars=5,
        )

        def fake_pivot(data, pivot, now, left, right):
            if (pivot, now) in ((1, 2), (3, 4)):
                return True, True
            return False, False

        def fake_displacement(row, atr_value, threshold=1.0):
            if row.name == df.index[8]:
                return "BULLISH"
            return None

        with patch(
            "research.smc.smc_analyzer_v1_2._pivot_confirmed",
            side_effect=fake_pivot,
        ), patch(
            "research.smc.smc_analyzer_v1_2._is_displacement",
            side_effect=fake_displacement,
        ):
            result = analyze_smc(df, config=config)
            batch_results = analyze_smc_batch(df, config=config)

            for batch_index, batch_result in batch_results:
                prefix_result = analyze_smc(
                    df.iloc[:batch_index + 1],
                    config=config,
                )
                self.assertEqual(batch_result, prefix_result)

        self.assertEqual(len(batch_results), 1)
        self.assertEqual(batch_results[0][0], 8)
        self.assertEqual(batch_results[0][1], result)

        self.assertEqual(result["direction"], "CALL")

        event = result["features"]["confirmed_event"]
        self.assertEqual(event["structure_event"], "CHoCH")

        ob = result["features"]["order_block"]

        self.assertIsNotNone(ob)
        self.assertEqual(ob["type"], "BULLISH")
        self.assertEqual(ob["index"], 7)
        self.assertFalse(ob["confirmed"])


    def test_stale_bos_before_sweep_does_not_confirm_signal(self):
        index = pd.date_range(
            "2026-01-01",
            periods=7,
            freq="min",
        )

        df = pd.DataFrame(
            {
                "open": [
                    1.1000,
                    1.1005,
                    1.1000,
                    1.1000,
                    1.1010,
                    1.1060,
                    1.0990,
                ],
                "high": [
                    1.1010,
                    1.1020,
                    1.1050,
                    1.1070,
                    1.1070,
                    1.1070,
                    1.1080,
                ],
                "low": [
                    1.0990,
                    1.0995,
                    1.0950,
                    1.0970,
                    1.0940,
                    1.0980,
                    1.0980,
                ],
                "close": [
                    1.1005,
                    1.1010,
                    1.1000,
                    1.1060,
                    1.1060,
                    1.1060,
                    1.1060,
                ],
                "volume": [1, 1, 1, 1, 1, 1, 1],
            },
            index=index,
        )

        config = SMCConfig(
            atr_period=2,
            pivot_left=1,
            pivot_right=1,
            sweep_confirmation_bars=5,
        )

        def fake_pivot(data, pivot, now, left, right):
            if pivot == 2 and now == 3:
                return True, True
            return False, False

        def fake_displacement(row, atr_value, threshold=1.0):
            if row.name == df.index[6]:
                return "BULLISH"
            return None

        with patch(
            "research.smc.smc_analyzer_v1_2._pivot_confirmed",
            side_effect=fake_pivot,
        ), patch(
            "research.smc.smc_analyzer_v1_2._is_displacement",
            side_effect=fake_displacement,
        ):
            result = analyze_smc(df, config=config)
            batch_results = analyze_smc_batch(df, config=config)

        self.assertEqual(result["direction"], "SKIP")
        self.assertEqual(batch_results, [])

    def test_repeated_sweep_requires_new_structure_break(self):
        index = pd.date_range(
            "2026-01-01",
            periods=7,
            freq="min",
        )

        df = pd.DataFrame(
            {
                "open": [
                    1.1000, 1.1020, 1.1010,
                    1.1000, 1.1000, 1.1040, 1.1060,
                ],
                "high": [
                    1.1010, 1.1050, 1.1020,
                    1.1030, 1.1020, 1.1070, 1.1080,
                ],
                "low": [
                    1.0990, 1.0995, 1.0950,
                    1.0970, 1.0940, 1.1030, 1.1040,
                ],
                "close": [
                    1.1005, 1.1020, 1.1000,
                    1.1010, 1.1000, 1.1060, 1.1070,
                ],
                "volume": [1] * 7,
            },
            index=index,
        )

        config = SMCConfig(
            atr_period=2,
            pivot_left=1,
            pivot_right=1,
            sweep_confirmation_bars=5,
        )

        def fake_pivot(data, pivot, now, left, right):
            if (pivot, now) == (1, 2):
                return True, False
            if (pivot, now) == (2, 3):
                return False, True
            return False, False

        def fake_sweep(row, level, direction):
            return (
                direction == "CALL"
                and row.name in (df.index[4], df.index[6])
            )

        def fake_displacement(row, atr_value, threshold=1.0):
            if row.name == df.index[6]:
                return "BULLISH"
            return None

        with patch(
            "research.smc.smc_analyzer_v1_2._pivot_confirmed",
            side_effect=fake_pivot,
        ), patch(
            "research.smc.smc_analyzer_v1_2._detect_sweep",
            side_effect=fake_sweep,
        ), patch(
            "research.smc.smc_analyzer_v1_2._is_displacement",
            side_effect=fake_displacement,
        ):
            result = analyze_smc(df, config=config)
            batch_results = analyze_smc_batch(df, config=config)

        self.assertEqual(result["direction"], "SKIP")
        self.assertEqual(batch_results, [])

        pending = result["features"]["pending_call_sweep"]

        self.assertIsNotNone(pending)
        self.assertEqual(pending["repeats"], 2)
        self.assertEqual(pending["index"], 6)
        self.assertTrue(pending["displacement"])
        self.assertFalse(pending["structure_break"])
        self.assertIsNone(pending["break_index"])
        self.assertIsNone(pending["structure_event"])

if __name__ == "__main__":
    unittest.main()
