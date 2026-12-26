"""Read-only loader for SMC historical OHLCV candles."""

from contextlib import closing
from pathlib import Path
from urllib.parse import quote
import sqlite3

import numpy as np
import pandas as pd


REQUIRED_COLUMNS = ["open", "high", "low", "close", "volume"]

TIMEFRAME_INTERVALS = {
    "M1": pd.Timedelta(minutes=1),
    "M5": pd.Timedelta(minutes=5),
}


def _validate_request(pair: str, timeframe: str) -> None:
    if not isinstance(pair, str) or not pair.strip():
        raise ValueError("INVALID_PAIR")

    if timeframe not in TIMEFRAME_INTERVALS:
        raise ValueError("UNSUPPORTED_TIMEFRAME")


def _empty_frame() -> pd.DataFrame:
    return pd.DataFrame(
        columns=REQUIRED_COLUMNS,
        index=pd.DatetimeIndex([], name="candle_timestamp"),
        dtype=float,
    )


def load_history(
    db_path: str | Path,
    pair: str,
    timeframe: str,
) -> pd.DataFrame:
    """Load validated OHLCV candles from SQLite in read-only mode.

    The returned index contains naive timestamps representing the original
    candle-open times. No timezone conversion is performed.
    """
    _validate_request(pair, timeframe)

    path = Path(db_path).expanduser().resolve()

    if not path.is_file():
        raise FileNotFoundError(f"MARKET_HISTORY_DB_NOT_FOUND: {path}")

    uri_path = quote(path.as_posix(), safe="/:")
    connection_uri = f"file:{uri_path}?mode=ro"

    with closing(sqlite3.connect(connection_uri, uri=True)) as connection:
        rows = connection.execute(
            """
            SELECT candle_timestamp, open, high, low, close, volume
            FROM market_history
            WHERE pair = ? AND timeframe = ?
            ORDER BY candle_timestamp
            """,
            (pair, timeframe),
        ).fetchall()

    if not rows:
        return _empty_frame()

    frame = pd.DataFrame(
        rows,
        columns=["candle_timestamp"] + REQUIRED_COLUMNS,
    )

    timestamps = pd.to_datetime(
        frame["candle_timestamp"],
        format="%Y-%m-%d %H:%M:%S",
        errors="coerce",
    )

    if timestamps.isna().any():
        raise ValueError("INVALID_CANDLE_TIMESTAMP")

    if timestamps.duplicated().any():
        raise ValueError("DUPLICATE_CANDLE_TIMESTAMP")

    frame = frame.drop(columns=["candle_timestamp"])
    frame.index = pd.DatetimeIndex(
        timestamps,
        name="candle_timestamp",
    )

    frame = frame.sort_index()

    for column in REQUIRED_COLUMNS:
        frame[column] = pd.to_numeric(
            frame[column],
            errors="coerce",
        )

    values = frame[REQUIRED_COLUMNS].to_numpy(dtype=float)

    if not np.isfinite(values).all():
        raise ValueError("INVALID_OHLCV_VALUES")

    invalid_ohlc = (
        (frame["low"] > frame["high"])
        | (frame["low"] > frame["open"])
        | (frame["low"] > frame["close"])
        | (frame["high"] < frame["open"])
        | (frame["high"] < frame["close"])
        | (frame["volume"] < 0)
    )

    if invalid_ohlc.any():
        raise ValueError("INVALID_OHLCV_RELATIONSHIPS")

    return frame


def split_contiguous_segments(
    frame: pd.DataFrame,
    timeframe: str,
) -> list[pd.DataFrame]:
    """Split candles wherever the expected interval is not respected."""
    if timeframe not in TIMEFRAME_INTERVALS:
        raise ValueError("UNSUPPORTED_TIMEFRAME")

    if not isinstance(frame, pd.DataFrame):
        raise TypeError("FRAME_MUST_BE_DATAFRAME")

    if frame.empty:
        return []

    if not isinstance(frame.index, pd.DatetimeIndex):
        raise ValueError("DATETIME_INDEX_REQUIRED")

    if frame.index.has_duplicates:
        raise ValueError("DUPLICATE_CANDLE_TIMESTAMP")

    if not frame.index.is_monotonic_increasing:
        raise ValueError("TIMESTAMPS_NOT_SORTED")

    interval = TIMEFRAME_INTERVALS[timeframe]
    differences = frame.index.to_series().diff()

    segment_ids = differences.ne(interval).cumsum()

    return [
        segment.copy()
        for _, segment in frame.groupby(segment_ids, sort=False)
    ]
