"""Historical SMC backtesting engine.

Pure calculation module:
- no database access;
- no network access;
- no trade execution;
- no modification of source candles.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pandas as pd

from research.smc.smc_analyzer_v1_2 import (
    SMCConfig,
    analyze_smc_batch,
)
from research.smc.smc_history_loader import split_contiguous_segments


TIMEFRAME_MINUTES = {
    "M1": 1,
    "M5": 5,
}


def _validate_request(
    df: pd.DataFrame,
    timeframe: str,
) -> str | None:
    if timeframe not in TIMEFRAME_MINUTES:
        return "UNSUPPORTED_TIMEFRAME"

    if not isinstance(df, pd.DataFrame):
        return "INPUT_NOT_DATAFRAME"

    if df.empty:
        return "NO_CANDLES"

    if not isinstance(df.index, pd.DatetimeIndex):
        return "INDEX_NOT_DATETIME"

    if df.index.hasnans or df.index.has_duplicates:
        return "INVALID_CANDLE_TIMESTAMPS"

    if not df.index.is_monotonic_increasing:
        return "CANDLES_NOT_CHRONOLOGICAL"

    return None


def _calculate_result(
    direction: str,
    entry_price: float,
    expiry_price: float,
) -> str:
    if expiry_price == entry_price:
        return "DRAW"

    if direction == "CALL":
        return "WIN" if expiry_price > entry_price else "LOSS"

    if direction == "PUT":
        return "WIN" if expiry_price < entry_price else "LOSS"

    raise ValueError("Direction must be CALL or PUT")


def backtest_segment(
    df: pd.DataFrame,
    timeframe: str = "M1",
    config: SMCConfig | None = None,
) -> List[Dict[str, Any]]:
    """Backtest signals inside one continuous candle segment."""

    error = _validate_request(df, timeframe)
    if error:
        return []

    interval = pd.Timedelta(
        minutes=TIMEFRAME_MINUTES[timeframe]
    )

    signals = analyze_smc_batch(
        df,
        timeframe=timeframe,
        config=config,
    )

    results = []

    for candle_index, signal in signals:
        direction = signal.get("direction")
        features = signal.get("features", {})

        # V6 дозволяє тільки CALL або PUT.
        # Некоректний напрямок не записуємо як сигнал.
        if direction not in ("CALL", "PUT"):
            continue

        candle_timestamp = df.index[candle_index]
        entry_index = candle_index + 1
        signal_timestamp = candle_timestamp + interval

        analysis_data = dict(features)

        record = {
            "timeframe": timeframe,
            "analysis_timestamp": signal_timestamp,
            "candle_timestamp": candle_timestamp,
            "signal_timestamp": signal_timestamp,
            "direction": direction,
            "analysis_price": float(
                df.iloc[candle_index]["close"]
            ),
            "entry_timestamp": None,
            "entry_price": None,
            "expiry_timestamp": None,
            "expiry_price": None,
            "result": None,
            "status": None,
            "analysis_data": analysis_data,
        }

        if entry_index >= len(df):
            record["status"] = "SKIPPED"
            record["skip_reason"] = "MISSING_ENTRY_CANDLE"
            record["analysis_data"]["skip_reason"] = (
                "MISSING_ENTRY_CANDLE"
            )
            results.append(record)
            continue

        entry_timestamp = df.index[entry_index]

        if entry_timestamp - candle_timestamp != interval:
            record["status"] = "SKIPPED"
            record["skip_reason"] = "MISSING_ENTRY_CANDLE"
            record["analysis_data"]["skip_reason"] = (
                "MISSING_ENTRY_CANDLE"
            )
            results.append(record)
            continue

        entry_candle = df.iloc[entry_index]

        entry_price = float(entry_candle["open"])
        expiry_price = float(entry_candle["close"])

        record.update({
            "entry_timestamp": entry_timestamp,
            "entry_price": entry_price,
            "expiry_timestamp": entry_timestamp + interval,
            "expiry_price": expiry_price,
            "result": _calculate_result(
                direction,
                entry_price,
                expiry_price,
            ),
            "status": "COMPLETED",
        })

        results.append(record)

    return results


def backtest_history(
    df: pd.DataFrame,
    timeframe: str = "M1",
    config: SMCConfig | None = None,
) -> List[Dict[str, Any]]:
    """Backtest history without carrying state across data gaps."""

    error = _validate_request(df, timeframe)
    if error:
        return []

    segments = split_contiguous_segments(df, timeframe)

    results = []

    for segment in segments:
        if segment.empty:
            continue

        results.extend(
            backtest_segment(
                segment,
                timeframe=timeframe,
                config=config,
            )
        )

    return results