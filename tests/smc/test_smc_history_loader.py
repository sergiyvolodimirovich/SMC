import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from research.smc.smc_history_loader import (
    load_history,
    split_contiguous_segments,
)


class HistoryLoaderTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "history.db"

        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.execute("""
                CREATE TABLE market_history (
                    pair TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    candle_timestamp TEXT NOT NULL,
                    open REAL,
                    high REAL,
                    low REAL,
                    close REAL,
                    volume REAL
                )
            """)

            connection.executemany(
                """
                INSERT INTO market_history
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    ("EURUSD", "M1", "2026-12-16 10:00:00", 1.10, 1.12, 1.09, 1.11, 100),
                    ("EURUSD", "M1", "2026-12-16 10:01:00", 1.11, 1.13, 1.10, 1.12, 110),
                    ("EURUSD", "M1", "2026-12-16 10:03:00", 1.12, 1.14, 1.11, 1.13, 120),
                    ("GBPUSD", "M1", "2026-12-16 10:00:00", 1.20, 1.22, 1.19, 1.21, 90),
                ],
            )
            connection.commit()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_load_history_returns_sorted_ohlcv(self):
        frame = load_history(self.db_path, "EURUSD", "M1")

        self.assertEqual(len(frame), 3)
        self.assertEqual(
            list(frame.columns),
            ["open", "high", "low", "close", "volume"],
        )
        self.assertTrue(frame.index.is_monotonic_increasing)
        self.assertEqual(
            frame.index[0],
            pd.Timestamp("2026-12-16 10:00:00"),
        )

    def test_load_history_is_read_only(self):
        load_history(self.db_path, "EURUSD", "M1")

        with closing(sqlite3.connect(self.db_path)) as connection:
            with connection:
                count = connection.execute(
                    "SELECT COUNT(*) FROM market_history"
            ).fetchone()[0]

        self.assertEqual(count, 4)

    def test_empty_result(self):
        frame = load_history(self.db_path, "AUDUSD", "M1")

        self.assertTrue(frame.empty)
        self.assertEqual(
            list(frame.columns),
            ["open", "high", "low", "close", "volume"],
        )
        self.assertIsInstance(frame.index, pd.DatetimeIndex)

    def test_invalid_pair(self):
        with self.assertRaisesRegex(ValueError, "INVALID_PAIR"):
            load_history(self.db_path, "", "M1")

    def test_unsupported_timeframe(self):
        with self.assertRaisesRegex(ValueError, "UNSUPPORTED_TIMEFRAME"):
            load_history(self.db_path, "EURUSD", "M15")

    def test_missing_database(self):
        missing = Path(self.temp_dir.name) / "missing.db"

        with self.assertRaises(FileNotFoundError):
            load_history(missing, "EURUSD", "M1")

    def test_duplicate_timestamps_are_rejected(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO market_history
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("EURUSD", "M1", "2026-12-16 10:00:00", 1.10, 1.12, 1.09, 1.11, 100),
            )

        with self.assertRaisesRegex(ValueError, "DUPLICATE_CANDLE_TIMESTAMP"):
            load_history(self.db_path, "EURUSD", "M1")

    def test_invalid_timestamp_is_rejected(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO market_history
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("EURUSD", "M1", "invalid-date", 1.10, 1.12, 1.09, 1.11, 100),
            )

        with self.assertRaisesRegex(ValueError, "INVALID_CANDLE_TIMESTAMP"):
            load_history(self.db_path, "EURUSD", "M1")

    def test_invalid_ohlcv_is_rejected(self):
        with closing(sqlite3.connect(self.db_path)) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO market_history
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("EURUSD", "M1", "2026-12-16 10:04:00", 1.10, 1.09, 1.08, 1.11, 100),
            )

        with self.assertRaisesRegex(ValueError, "INVALID_OHLCV_RELATIONSHIPS"):
            load_history(self.db_path, "EURUSD", "M1")

    def test_m1_segments_split_at_missing_candle(self):
        frame = load_history(self.db_path, "EURUSD", "M1")
        segments = split_contiguous_segments(frame, "M1")

        self.assertEqual([len(segment) for segment in segments], [2, 1])

    def test_m5_segments_split_at_missing_candle(self):
        index = pd.to_datetime([
            "2026-12-16 10:00:00",
            "2026-12-16 10:05:00",
            "2026-12-16 10:15:00",
        ])
        frame = pd.DataFrame(
            {
                "open": [1.0, 1.1, 1.2],
                "high": [1.1, 1.2, 1.3],
                "low": [0.9, 1.0, 1.1],
                "close": [1.05, 1.15, 1.25],
                "volume": [10, 20, 30],
            },
            index=pd.DatetimeIndex(index, name="candle_timestamp"),
        )

        segments = split_contiguous_segments(frame, "M5")

        self.assertEqual([len(segment) for segment in segments], [2, 1])

    def test_empty_segments(self):
        frame = pd.DataFrame(
            columns=["open", "high", "low", "close", "volume"],
            index=pd.DatetimeIndex([], name="candle_timestamp"),
        )

        self.assertEqual(split_contiguous_segments(frame, "M1"), [])

    def test_duplicate_segment_timestamps_are_rejected(self):
        timestamp = pd.Timestamp("2026-12-16 10:00:00")
        frame = pd.DataFrame(
            {"open": [1.0, 1.0]},
            index=pd.DatetimeIndex([timestamp, timestamp]),
        )

        with self.assertRaisesRegex(ValueError, "DUPLICATE_CANDLE_TIMESTAMP"):
            split_contiguous_segments(frame, "M1")

    def test_unsorted_segment_timestamps_are_rejected(self):
        index = pd.to_datetime([
            "2026-12-16 10:01:00",
            "2026-12-16 10:00:00",
        ])
        frame = pd.DataFrame(
            {"open": [1.0, 1.0]},
            index=pd.DatetimeIndex(index),
        )

        with self.assertRaisesRegex(ValueError, "TIMESTAMPS_NOT_SORTED"):
            split_contiguous_segments(frame, "M1")


if __name__ == "__main__":
    unittest.main()
