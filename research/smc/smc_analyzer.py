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
from typing import Any, Dict, Optional, Tuple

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
    if cfg.atr_period < 2 or cfg.pivot_left < 1 or cfg.pivot_right < 1 or cfg.sweep_confirmation_bars < 1:
        return _result("SKIP", "INVALID_CONFIG")
    min_history = max(cfg.atr_period + 2, cfg.pivot_left + cfg.pivot_right + 5)
    if len(df) < min_history:
        return _result("SKIP", "INSUFFICIENT_HISTORY", candles=len(df))

    data = df.loc[:, REQUIRED_COLUMNS].astype(float).copy()
    atr = _atr(data, cfg.atr_period)
    n = len(data)
    last_i = n - 1
    closed_end = n if state == "FINAL" else n - 1

    highs, lows = [], []
    latest_high = latest_low = None
    pending = {"CALL": None, "PUT": None}
    confirmed_events = []
    structure_trend = None
    previous_swing_high = previous_swing_low = None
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

        a = atr.iloc[i]
        if pd.isna(a) or float(a) <= 0 or latest_high is None or latest_low is None:
            continue
        row = data.iloc[i]
        op, hi, lo, close = map(float, (row.open, row.high, row.low, row.close))
        body = abs(close - op)
        bull_disp = close > op and body >= cfg.displacement_atr * float(a)
        bear_disp = close < op and body >= cfg.displacement_atr * float(a)
        bull_break = close > latest_high[1]
        bear_break = close < latest_low[1]

        # Expire after exactly N subsequent closed candles.
        for d in ("CALL", "PUT"):
            s = pending[d]
            if s is not None and i - s["index"] > cfg.sweep_confirmation_bars:
                pending[d] = None

        bull_sweep = lo < latest_low[1] and close > latest_low[1]
        bear_sweep = hi > latest_high[1] and close < latest_high[1]
        if bull_sweep:
            old = pending["CALL"]
            same = old is not None and abs(old["level"] - latest_low[1]) <= cfg.equal_level_atr * float(a)
            pending["CALL"] = {
                "index": i, "level": latest_low[1],
                "repeats": old["repeats"] + 1 if same else 1,
                "displacement": False, "structure_break": False,
                "displacement_index": None, "break_index": None,
            }
        if bear_sweep:
            old = pending["PUT"]
            same = old is not None and abs(old["level"] - latest_high[1]) <= cfg.equal_level_atr * float(a)
            pending["PUT"] = {
                "index": i, "level": latest_high[1],
                "repeats": old["repeats"] + 1 if same else 1,
                "displacement": False, "structure_break": False,
                "displacement_index": None, "break_index": None,
            }

        call_s = pending["CALL"]
        put_s = pending["PUT"]
        if call_s is not None:
            if bull_disp and not call_s["displacement"]:
                call_s["displacement"] = True
                call_s["displacement_index"] = i
            if bull_break and not call_s["structure_break"]:
                call_s["structure_break"] = True
                call_s["break_index"] = i
                # CHoCH when the prior established structure was bearish; else BOS.
                bos_type["CALL"] = "CHoCH" if structure_trend == "BEARISH" else "BOS"
            if call_s["displacement"] and call_s["structure_break"] and i - call_s["index"] <= cfg.sweep_confirmation_bars:
                confirmed_events.append({
                    "direction": "CALL", "index": i,
                    "sweep_index": call_s["index"],
                    "displacement_index": call_s["displacement_index"],
                    "break_index": call_s["break_index"],
                    "structure_event": bos_type["CALL"] or "BOS",
                    "liquidity_level": call_s["level"],
                    "sweep_repeats": call_s["repeats"],
                })
                pending["CALL"] = None
        if put_s is not None:
            if bear_disp and not put_s["displacement"]:
                put_s["displacement"] = True
                put_s["displacement_index"] = i
            if bear_break and not put_s["structure_break"]:
                put_s["structure_break"] = True
                put_s["break_index"] = i
                bos_type["PUT"] = "CHoCH" if structure_trend == "BULLISH" else "BOS"
            if put_s["displacement"] and put_s["structure_break"] and i - put_s["index"] <= cfg.sweep_confirmation_bars:
                confirmed_events.append({
                    "direction": "PUT", "index": i,
                    "sweep_index": put_s["index"],
                    "displacement_index": put_s["displacement_index"],
                    "break_index": put_s["break_index"],
                    "structure_event": bos_type["PUT"] or "BOS",
                    "liquidity_level": put_s["level"],
                    "sweep_repeats": put_s["repeats"],
                })
                pending["PUT"] = None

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
        features = _build_features(data, atr, last_i, latest_high, latest_low, highs, lows, pending, cfg, provisional_event=None)
        features["provisional_direction"] = provisional
        features["is_final"] = False
        return _result(provisional or "SKIP", "PRELIMINARY_ONLY" if provisional else "PRELIMINARY_NOT_CONFIRMED", **features)
    features = _build_features(data, atr, last_i, latest_high, latest_low, highs, lows, pending, cfg)
    features["is_final"] = True
    # Resolve conflicting same-window signals conservatively.
    latest_events = [e for e in confirmed_events if e["index"] == last_i]
    directions = {e["direction"] for e in latest_events}
    if len(directions) > 1:
        return _result("SKIP", "CONFLICTING_CALL_PUT", **features)
    if latest_events:
        event = latest_events[-1]
        features["confirmed_event"] = event
        return _result(event["direction"], "SWEEP_DISPLACEMENT_STRUCTURE_BREAK_CONFIRMED", **features)
    return _result("SKIP", "REQUIRED_SMC_SEQUENCE_NOT_CONFIRMED", **features)


def _build_features(data, atr, last_i, latest_high, latest_low, highs, lows, pending, cfg, provisional_event=None):
    last = data.iloc[last_i]
    a = atr.iloc[last_i]
    midpoint = None
    zone = None
    if latest_high is not None and latest_low is not None:
        midpoint = (latest_high[1] + latest_low[1]) / 2.0
        close = float(last.close)
        zone = "DISCOUNT" if close < midpoint else "PREMIUM" if close > midpoint else "EQUILIBRIUM"

    tolerance = float(a) * cfg.equal_level_atr if pd.notna(a) else 0.0
    lookback_start = max(0, last_i - cfg.liquidity_lookback)
    eqh = _equal_cluster([x for x in highs if x[0] >= lookback_start], latest_high[1], tolerance) if latest_high and tolerance else None
    eql = _equal_cluster([x for x in lows if x[0] >= lookback_start], latest_low[1], tolerance) if latest_low and tolerance else None

    # FVG is measured on the last three chronological candles; middle candle
    # must itself meet the displacement threshold using its own ATR.
    fvg = None
    if last_i >= 2 and pd.notna(atr.iloc[last_i-1]):
        mid = data.iloc[last_i-1]
        mid_atr = float(atr.iloc[last_i-1])
        body = abs(float(mid.close) - float(mid.open))
        if float(mid.close) > float(mid.open) and body >= cfg.displacement_atr * mid_atr and float(last.low) > float(data.high.iloc[last_i-2]):
            fvg = {"type": "BULLISH", "low": float(data.high.iloc[last_i-2]), "high": float(last.low)}
        elif float(mid.close) < float(mid.open) and body >= cfg.displacement_atr * mid_atr and float(last.high) < float(data.low.iloc[last_i-2]):
            fvg = {"type": "BEARISH", "low": float(last.high), "high": float(data.low.iloc[last_i-2])}

    return {
        "timeframe": None,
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
        "order_block": None,  # populated only from the confirmed displacement event in the next integration layer
        "pending_call_sweep": dict(pending["CALL"]) if pending["CALL"] else None,
        "pending_put_sweep": dict(pending["PUT"]) if pending["PUT"] else None,
    }
