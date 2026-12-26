"""Causal, deterministic SMC v1.1 analyzer.

Input: chronological OHLCV DataFrame indexed by candle-open timestamps.
No network or database access. No future candles are used.

FINAL mode: every supplied candle is treated as closed.
PRELIMINARY mode: the last candle is treated as forming. It may contribute
provisional Sweep/Displacement/structure-break evidence, but cannot confirm
a swing pivot or create a final signal.
"""
from __future__ import annotations

from dataclasses import dataclass
from numbers import Integral, Real
from typing import Any, Dict, Optional, Tuple
import math

import numpy as np
import pandas as pd

REQUIRED_COLUMNS = ("open", "high", "low", "close", "volume")


@dataclass(frozen=True)
class SMCConfig:
    atr_period: int = 14
    pivot_left: int = 2
    pivot_right: int = 2
    equal_level_atr: float = 0.1
    sweep_confirmation_bars: int = 5
    displacement_atr: float = 1.0
    liquidity_lookback: int = 80


def _result(direction: str, reason: str, **features: Any) -> Dict[str, Any]:
    return {"direction": direction, "reason": reason, "features": features}


def _validate_frame(df: pd.DataFrame) -> Optional[str]:
    if not isinstance(df, pd.DataFrame):
        return "INPUT_NOT_DATAFRAME"
    if df.empty:
        return "NO_CANDLES"
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        return "MISSING_COLUMNS:" + ",".join(missing)
    if not isinstance(df.index, pd.DatetimeIndex):
        return "INDEX_NOT_DATETIME"
    if df.index.hasnans or df.index.has_duplicates:
        return "INVALID_CANDLE_TIMESTAMPS"
    if not df.index.is_monotonic_increasing:
        return "CANDLES_NOT_CHRONOLOGICAL"
    try:
        values = df.loc[:, REQUIRED_COLUMNS].apply(
            pd.to_numeric, errors="coerce"
        ).to_numpy(dtype=float)
    except (TypeError, ValueError):
        return "NON_NUMERIC_OHLCV"
    if not np.isfinite(values).all():
        return "NON_FINITE_OHLCV"
    o, h, l, c, v = (values[:, i] for i in range(5))
    if np.any(o <= 0) or np.any(h <= 0) or np.any(l <= 0) or np.any(c <= 0):
        return "NON_POSITIVE_PRICE"
    if np.any(v < 0):
        return "NEGATIVE_VOLUME"
    if np.any(h < l) or np.any(h < np.maximum(o, c)) or np.any(l > np.minimum(o, c)):
        return "INVALID_OHLC_RELATION"
    return None


def _atr(data: pd.DataFrame, period: int) -> pd.Series:
    prev = data["close"].shift(1)
    tr = pd.concat(
        [
            data["high"] - data["low"],
            (data["high"] - prev).abs(),
            (data["low"] - prev).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()



def _is_displacement(row, atr_value, threshold=1.0):
    """Detect bullish or bearish displacement on one candle."""
    if pd.isna(atr_value) or float(atr_value) <= 0:
        return None

    op = float(row.open)
    close = float(row.close)
    body = abs(close - op)

    if body < float(atr_value) * threshold:
        return None

    if close > op:
        return "BULLISH"
    if close < op:
        return "BEARISH"

    return None


def _detect_sweep(row, liquidity_level, direction):
    """
    Detect a closed-candle liquidity sweep.

    CALL: wick below SSL, close back above.
    PUT: wick above BSL, close back below.
    """
    if liquidity_level is None:
        return False

    level = float(liquidity_level)
    high = float(row.high)
    low = float(row.low)
    close = float(row.close)

    if direction == "CALL":
        return low < level and close > level

    if direction == "PUT":
        return high > level and close < level

    return False



def _detect_fvg(data, atr, index, displacement_direction, threshold=1.0):
    """
    Detect a three-candle FVG.
    The middle candle must be a displacement candle:
    body >= threshold * ATR of the middle candle.
    """
    if index < 2 or index - 1 >= len(atr):
        return None

    middle = data.iloc[index - 1]
    first = data.iloc[index - 2]
    last = data.iloc[index]

    middle_atr = atr.iloc[index - 1]

    if pd.isna(middle_atr) or float(middle_atr) <= 0:
        return None

    body = abs(float(middle.close) - float(middle.open))

    if body < threshold * float(middle_atr):
        return None

    if displacement_direction == "BULLISH":
        if float(middle.close) <= float(middle.open):
            return None

        if float(last.low) > float(first.high):
            return {
                "type": "BULLISH",
                "low": float(first.high),
                "high": float(last.low),
                "index": index,
                "displacement_index": index - 1,
            }

    elif displacement_direction == "BEARISH":
        if float(middle.close) >= float(middle.open):
            return None

        if float(last.high) < float(first.low):
            return {
                "type": "BEARISH",
                "low": float(last.high),
                "high": float(first.low),
                "index": index,
                "displacement_index": index - 1,
            }

    return None



def _detect_order_block(data, displacement_index, direction):
    """
    Find the last opposite-colour candle before displacement.

    The returned zone is provisional until BOS confirms it.
    Zone boundaries use the full candle High-Low range.
    """
    if displacement_index <= 0:
        return None

    for i in range(displacement_index - 1, -1, -1):
        row = data.iloc[i]
        op = float(row.open)
        close = float(row.close)

        if direction == "BULLISH" and close < op:
            return {
                "type": "BULLISH",
                "low": float(row.low),
                "high": float(row.high),
                "index": i,
                "confirmed": False,
            }

        if direction == "BEARISH" and close > op:
            return {
                "type": "BEARISH",
                "low": float(row.low),
                "high": float(row.high),
                "index": i,
                "confirmed": False,
            }

    return None



def _update_pending_sweep(
    pending,
    direction,
    index,
    level,
    confirmation_bars=5,
    tolerance=0.0,

):
    """
    Maintain one pending liquidity-sweep event per direction.

    Repeated sweeps of the same liquidity zone:
    - update the latest sweep index;
    - increment repeat count;
    - preserve already detected displacement and structure break.

    Expired events are discarded.
    """
    if direction not in ("CALL", "PUT"):
        raise ValueError("Unsupported sweep direction")

    if confirmation_bars < 1:
        raise ValueError("confirmation_bars must be >= 1")

    old = pending.get(direction)

    if old is not None:
        age = index - old["index"]

        if age > confirmation_bars:
            old = None
            pending[direction] = None

    if old is not None:
        same_zone = abs(float(old["level"]) - float(level)) <= tolerance

        if same_zone:
            old["index"] = int(index)
            old["level"] = float(level)
            old["repeats"] += 1
            old["structure_break"] = False
            old["break_index"] = None
            old["structure_event"] = None
            return old

    pending[direction] = {
        "index": int(index),
        "level": float(level),
        "repeats": 1,
        "displacement": False,
        "structure_break": False,
        "displacement_index": None,
        "break_index": None,
        "structure_event": None,
        "direction": direction,
    }

    return pending[direction]


def _expire_pending_sweeps(pending, index, confirmation_bars=5):
    """Remove sweep events that exceeded their confirmation window."""
    expired = []

    for direction in ("CALL", "PUT"):
        event = pending.get(direction)

        if event is not None and index - event["index"] > confirmation_bars:
            expired.append(direction)
            pending[direction] = None

    return expired



def _update_sweep_confirmation(
    event,
    index,
    displacement_direction=None,
    structure_break_direction=None,
    structure_event=None,
):
    """
    Accumulate directionally valid displacement and structure-break
    evidence after a liquidity sweep.
    """
    if event is None:
        return False

    if event.get("direction") == "CALL":
        expected = "BULLISH"
    elif event.get("direction") == "PUT":
        expected = "BEARISH"
    else:
        return False

    if displacement_direction == expected:
        if not event["displacement"]:
            event["displacement"] = True
            event["displacement_index"] = int(index)

    if structure_break_direction == expected:
        if not event["structure_break"]:
            event["structure_break"] = True
            event["break_index"] = int(index)
            event["structure_event"] = structure_event or "BOS"

    return bool(event["displacement"] and event["structure_break"])





def _pivot_confirmed(data: pd.DataFrame, pivot: int, now: int, left: int, right: int) -> Tuple[bool, bool]:
    if pivot < left or now - pivot != right:
        return False, False
    ph = float(data.high.iloc[pivot])
    pl = float(data.low.iloc[pivot])
    h_left = data.high.iloc[pivot-left:pivot]
    h_right = data.high.iloc[pivot+1:now+1]
    l_left = data.low.iloc[pivot-left:pivot]
    l_right = data.low.iloc[pivot+1:now+1]
    is_high = len(h_left) == left and len(h_right) == right and ph > float(max(h_left.max(), h_right.max()))
    is_low = len(l_left) == left and len(l_right) == right and pl < float(min(l_left.min(), l_right.min()))
    return is_high, is_low


def _equal_cluster(levels, price: float, tolerance: float):
    matches = [x for x in levels if abs(x[1] - price) <= tolerance]
    if len(matches) < 2:
        return None
    return {
        "level": float(sum(x[1] for x in matches) / len(matches)),
        "touches": len(matches),
        "pivot_indices": [int(x[0]) for x in matches],
    }


def _validate_config(cfg: SMCConfig) -> bool:
    """Validate SMC configuration without changing analyzer rules."""
    integer_params = (
        cfg.atr_period,
        cfg.pivot_left,
        cfg.pivot_right,
        cfg.sweep_confirmation_bars,
        cfg.liquidity_lookback,
    )

    numeric_params = (
        cfg.equal_level_atr,
        cfg.displacement_atr,
    )

    if (
        any(
            isinstance(value, bool) or not isinstance(value, Integral)
            for value in integer_params
        )
        or any(value < 1 for value in (
            cfg.pivot_left,
            cfg.pivot_right,
            cfg.sweep_confirmation_bars,
            cfg.liquidity_lookback,
        ))
        or cfg.atr_period < 2
        or any(
            isinstance(value, bool)
            or not isinstance(value, Real)
            or not math.isfinite(value)
            for value in numeric_params
        )
        or cfg.equal_level_atr < 0
        or cfg.displacement_atr <= 0
    ):
        return False

    return True


def _new_analysis_state():
    """Create an independent state for sequential candle processing."""
    return {
        "highs": [],
        "lows": [],
        "latest_high": None,
        "latest_low": None,
        "pending": {"CALL": None, "PUT": None},
        "confirmed_events": [],
        "structure_trend": None,
        "previous_swing_high": None,
        "previous_swing_low": None,
    }


def _process_closed_candles(data, atr, cfg, closed_end):
    """Process closed candles sequentially without changing SMC rules."""
    state = _new_analysis_state()
    state_snapshots = {}

    highs = state["highs"]
    lows = state["lows"]
    latest_high = state["latest_high"]
    latest_low = state["latest_low"]
    pending = state["pending"]
    confirmed_events = state["confirmed_events"]
    structure_trend = state["structure_trend"]
    previous_swing_high = state["previous_swing_high"]
    previous_swing_low = state["previous_swing_low"]
    bos_type = {"CALL": None, "PUT": None}

    # Process only candles that are closed in this mode.
    for i in range(closed_end):
        p = i - cfg.pivot_right
        if p >= cfg.pivot_left:
            is_high, is_low = _pivot_confirmed(data, p, i, cfg.pivot_left, cfg.pivot_right)
            if is_high:
                previous_swing_high = latest_high
                latest_high = (p, float(data.high.iloc[p]))
                highs.append(latest_high)
            if is_low:
                previous_swing_low = latest_low
                latest_low = (p, float(data.low.iloc[p]))
                lows.append(latest_low)


        # Expire pending sweeps on every closed candle.
        _expire_pending_sweeps(
            pending,
            i,
            cfg.sweep_confirmation_bars,
        )

        a = atr.iloc[i]
        if pd.isna(a) or float(a) <= 0 or latest_high is None or latest_low is None:
            continue

        row = data.iloc[i]

        # Detect directional displacement.
        displacement_direction = _is_displacement(
            row,
            a,
            cfg.displacement_atr,
        )

        # Detect structure breaks using candle close.
        close = float(row.close)
        previous_close = float(data.close.iloc[i - 1])

        bull_break = (
            previous_close <= latest_high[1]
            and close > latest_high[1]
        )

        bear_break = (
            previous_close >= latest_low[1]
            and close < latest_low[1]
        )

        structure_break_direction = (
            "BULLISH" if bull_break
            else "BEARISH" if bear_break
            else None
        )

        call_structure_event = (
            "CHoCH" if structure_trend == "BEARISH" else "BOS"
        ) if bull_break else None

        put_structure_event = (
            "CHoCH" if structure_trend == "BULLISH" else "BOS"
        ) if bear_break else None

        # Detect liquidity sweeps and update pending events.
        tolerance = cfg.equal_level_atr * float(a)

        if _detect_sweep(row, latest_low[1], "CALL"):
            _update_pending_sweep(
                pending,
                "CALL",
                i,
                latest_low[1],
                cfg.sweep_confirmation_bars,
                tolerance,
            )

        if _detect_sweep(row, latest_high[1], "PUT"):
            _update_pending_sweep(
                pending,
                "PUT",
                i,
                latest_high[1],
                cfg.sweep_confirmation_bars,
                tolerance,
            )

        # Accumulate confirmation evidence independently for each direction.
        for direction, structure_event in (
            ("CALL", call_structure_event),
            ("PUT", put_structure_event),
        ):
            event = pending[direction]

            if event is None:
                continue

            confirmed = _update_sweep_confirmation(
                event,
                i,
                displacement_direction=displacement_direction,
                structure_break_direction=structure_break_direction,
                structure_event=structure_event,
            )

            if confirmed:
                confirmed_events.append({
                    "direction": direction,
                    "index": i,
                    "sweep_index": event["index"],
                    "displacement_index": event["displacement_index"],
                    "break_index": event["break_index"],
                    "structure_event": event["structure_event"] or "BOS",
                    "liquidity_level": event["level"],
                    "sweep_repeats": event["repeats"],
                })

                pending[direction] = None


        # Establish a simple directional context from consecutive confirmed pivots.
        if previous_swing_high and latest_high and previous_swing_low and latest_low:
            hh = latest_high[1] > previous_swing_high[1]
            lh = latest_high[1] < previous_swing_high[1]
            hl = latest_low[1] > previous_swing_low[1]
            ll = latest_low[1] < previous_swing_low[1]
            if hh and hl:
                structure_trend = "BULLISH"
            elif lh and ll:
                structure_trend = "BEARISH"

        if confirmed_events and confirmed_events[-1]["index"] == i:
            state_snapshots[i] = {
                "highs": highs.copy(),
                "lows": lows.copy(),
                "latest_high": latest_high,
                "latest_low": latest_low,
                "pending": {
                    key: value.copy() if value is not None else None
                    for key, value in pending.items()
                },
                "confirmed_events": [
                    event.copy()
                    for event in confirmed_events
                    if event["index"] == i
                ],
                "structure_trend": structure_trend,
                "previous_swing_high": previous_swing_high,
                "previous_swing_low": previous_swing_low,
            }

    state["latest_high"] = latest_high
    state["latest_low"] = latest_low
    state["structure_trend"] = structure_trend
    state["previous_swing_high"] = previous_swing_high
    state["previous_swing_low"] = previous_swing_low
    state["snapshots"] = state_snapshots

    return state


def analyze_smc(
    df: pd.DataFrame,
    timeframe: str = "M1",
    config: Optional[SMCConfig] = None,
    candle_state: str = "FINAL",
) -> Dict[str, Any]:
    """Return CALL, PUT or SKIP.

    `candle_state` is FINAL or PRELIMINARY. PRELIMINARY prevents the last
    forming candle from confirming pivots or being returned as a final signal.
    """
    cfg = config or SMCConfig()
    state = str(candle_state).upper()
    if timeframe not in ("M1", "M5"):
        return _result("SKIP", "UNSUPPORTED_TIMEFRAME", timeframe=timeframe)
    if state not in ("FINAL", "PRELIMINARY"):
        return _result("SKIP", "UNSUPPORTED_CANDLE_STATE", candle_state=state)
    error = _validate_frame(df)
    if error:
        return _result("SKIP", error, timeframe=timeframe)

    if not _validate_config(cfg):
        return _result("SKIP", "INVALID_CONFIG")

    min_history = max(cfg.atr_period + 2, cfg.pivot_left + cfg.pivot_right + 5)
    if len(df) < min_history:
        return _result("SKIP", "INSUFFICIENT_HISTORY", candles=len(df))

    data = df.loc[:, REQUIRED_COLUMNS].astype(float).copy()
    atr = _atr(data, cfg.atr_period)
    n = len(data)
    last_i = n - 1
    closed_end = n if state == "FINAL" else n - 1

    analysis_state = _process_closed_candles(
        data, atr, cfg, closed_end
    )
    highs = analysis_state["highs"]
    lows = analysis_state["lows"]
    latest_high = analysis_state["latest_high"]
    latest_low = analysis_state["latest_low"]
    pending = analysis_state["pending"]
    confirmed_events = analysis_state["confirmed_events"]
    structure_trend = analysis_state["structure_trend"]
    previous_swing_high = analysis_state["previous_swing_high"]
    previous_swing_low = analysis_state["previous_swing_low"]

    # Preliminary may assess the forming candle against already-known structure,
    # but never confirms a signal or pivot.
    if state == "PRELIMINARY":
        provisional = None
        if latest_high is not None and latest_low is not None:
            row = data.iloc[last_i]
            a = atr.iloc[last_i]
            if pd.notna(a) and float(a) > 0:
                op, hi, lo, close = map(float, (row.open, row.high, row.low, row.close))
                if lo < latest_low[1] and close > latest_low[1] and close > op and abs(close-op) >= cfg.displacement_atr*float(a) and close > latest_high[1]:
                    provisional = "CALL"
                elif hi > latest_high[1] and close < latest_high[1] and close < op and abs(close-op) >= cfg.displacement_atr*float(a) and close < latest_low[1]:
                    provisional = "PUT"
        features = _build_features(
            data, atr, last_i, latest_high, latest_low,
            highs, lows, pending, cfg, timeframe,
            provisional_event=None,
        )
        features["provisional_direction"] = provisional
        features["is_final"] = False
        return _result(provisional or "SKIP", "PRELIMINARY_ONLY" if provisional else "PRELIMINARY_NOT_CONFIRMED", **features)
    features = _build_features(
        data, atr, last_i, latest_high, latest_low,
        highs, lows, pending, cfg, timeframe,
    )
    features["is_final"] = True
    # Resolve conflicting same-window signals conservatively.
    latest_events = [e for e in confirmed_events if e["index"] == last_i]
    directions = {e["direction"] for e in latest_events}
    if len(directions) > 1:
        return _result("SKIP", "CONFLICTING_CALL_PUT", **features)
    if latest_events:
        event = latest_events[-1]

        direction = event["direction"]
        displacement_index = event.get("displacement_index")

        if direction in ("CALL", "PUT") and displacement_index is not None:
            ob_direction = (
                "BULLISH" if direction == "CALL"
                else "BEARISH"
            )

            order_block = _detect_order_block(
                data,
                displacement_index,
                ob_direction,
            )

            if order_block is not None:
                order_block["confirmed"] = (
                    event.get("structure_event") == "BOS"
                )

            features["order_block"] = order_block

        features["confirmed_event"] = event

        return _result(
            direction,
            "SWEEP_DISPLACEMENT_STRUCTURE_BREAK_CONFIRMED",
            **features,
        )
    return _result("SKIP", "REQUIRED_SMC_SEQUENCE_NOT_CONFIRMED", **features)



def analyze_smc_batch(
    df: pd.DataFrame,
    timeframe: str = "M1",
    config: Optional[SMCConfig] = None,
) -> list:
    """Analyze a complete FINAL history in one sequential pass.

    Returns a list of (candle_index, result) pairs only for candles
    with confirmed signals or conflicting CALL/PUT confirmations.
    Each result matches the structure returned by analyze_smc().
    """
    cfg = config or SMCConfig()

    if timeframe not in ("M1", "M5"):
        return []

    error = _validate_frame(df)
    if error or not _validate_config(cfg):
        return []

    min_history = max(
        cfg.atr_period + 2,
        cfg.pivot_left + cfg.pivot_right + 5,
    )
    if len(df) < min_history:
        return []

    data = df.loc[:, REQUIRED_COLUMNS].astype(float).copy()
    atr = _atr(data, cfg.atr_period)

    analysis_state = _process_closed_candles(
        data, atr, cfg, len(data)
    )

    results = []

    for candle_index, snapshot in sorted(
        analysis_state["snapshots"].items()
    ):
        prefix_data = data.iloc[:candle_index + 1]
        prefix_atr = atr.iloc[:candle_index + 1]

        events = snapshot["confirmed_events"]
        directions = {event["direction"] for event in events}

        features = _build_features(
            prefix_data,
            prefix_atr,
            candle_index,
            snapshot["latest_high"],
            snapshot["latest_low"],
            snapshot["highs"],
            snapshot["lows"],
            snapshot["pending"],
            cfg,
            timeframe,
        )
        features["is_final"] = True

        if len(directions) > 1:
            result = _result(
                "SKIP",
                "CONFLICTING_CALL_PUT",
                **features,
            )
            results.append((candle_index, result))
            continue

        event = events[-1]
        direction = event["direction"]
        displacement_index = event.get("displacement_index")

        if direction in ("CALL", "PUT") and displacement_index is not None:
            ob_direction = (
                "BULLISH" if direction == "CALL"
                else "BEARISH"
            )

            order_block = _detect_order_block(
                prefix_data,
                displacement_index,
                ob_direction,
            )

            if order_block is not None:
                order_block["confirmed"] = (
                    event.get("structure_event") == "BOS"
                )

            features["order_block"] = order_block

        features["confirmed_event"] = event

        result = _result(
            direction,
            "SWEEP_DISPLACEMENT_STRUCTURE_BREAK_CONFIRMED",
            **features,
        )
        results.append((candle_index, result))

    return results


def _build_features(
    data,
    atr,
    last_i,
    latest_high,
    latest_low,
    highs,
    lows,
    pending,
    cfg,
    timeframe,
    provisional_event=None,
):
    last = data.iloc[last_i]
    a = atr.iloc[last_i]

    midpoint = None
    zone = None

    if latest_high is not None and latest_low is not None:
        midpoint = (latest_high[1] + latest_low[1]) / 2.0
        close = float(last.close)

        zone = (
            "DISCOUNT" if close < midpoint
            else "PREMIUM" if close > midpoint
            else "EQUILIBRIUM"
        )

    tolerance = (
        float(a) * cfg.equal_level_atr
        if pd.notna(a) else 0.0
    )

    lookback_start = max(0, last_i - cfg.liquidity_lookback)

    eqh = (
        _equal_cluster(
            [x for x in highs if x[0] >= lookback_start],
            latest_high[1],
            tolerance,
        )
        if latest_high and tolerance else None
    )

    eql = (
        _equal_cluster(
            [x for x in lows if x[0] >= lookback_start],
            latest_low[1],
            tolerance,
        )
        if latest_low and tolerance else None
    )

    # Detect FVG using the dedicated helper.
    fvg = None

    if last_i >= 2:
        middle_direction = _is_displacement(
            data.iloc[last_i - 1],
            atr.iloc[last_i - 1],
            cfg.displacement_atr,
        )

        if middle_direction is not None:
            fvg = _detect_fvg(
                data,
                atr,
                last_i,
                middle_direction,
                cfg.displacement_atr,
            )

    # OB is added only after final event confirmation.
    order_block = None

    return {
        "timeframe": timeframe,
        "candle_timestamp": data.index[last_i].isoformat(),
        "close": float(last.close),
        "atr14": float(a) if pd.notna(a) else None,
        "swing_high": latest_high[1] if latest_high else None,
        "swing_low": latest_low[1] if latest_low else None,
        "premium_discount": zone,
        "dealing_range_midpoint": midpoint,
        "eqh": eqh,
        "eql": eql,
        "fvg": fvg,
        "order_block": order_block,
        "pending_call_sweep": (
            dict(pending["CALL"]) if pending["CALL"] else None
        ),
        "pending_put_sweep": (
            dict(pending["PUT"]) if pending["PUT"] else None
        ),
    }

