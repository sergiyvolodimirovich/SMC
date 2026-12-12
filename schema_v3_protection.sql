-- SMC schema v3 protection layer
-- Apply AFTER schema_v2.sql on a NEW, isolated test database.
-- This file does not alter the existing project databases.

-- A backtest run may remain RUNNING while its counters/progress are updated.
-- Once it reaches a terminal state, its row becomes immutable.
CREATE TRIGGER trg_smc_backtest_terminal_immutable
BEFORE UPDATE ON smc_backtest_runs
WHEN OLD.status IN ('COMPLETED', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'Terminal backtest runs are immutable');
END;

-- Only RUNNING may transition to a terminal state.
CREATE TRIGGER trg_smc_backtest_status_transition
BEFORE UPDATE OF status ON smc_backtest_runs
WHEN NOT (
    OLD.status = NEW.status OR
    (OLD.status = 'RUNNING' AND NEW.status IN ('COMPLETED', 'FAILED', 'CANCELLED'))
)
BEGIN
    SELECT RAISE(ABORT, 'Invalid backtest status transition');
END;

-- Preserve backtest audit records, even when no signals reference them.
CREATE TRIGGER trg_smc_backtest_delete_protected
BEFORE DELETE ON smc_backtest_runs
BEGIN
    SELECT RAISE(ABORT, 'Backtest run deletion is prohibited');
END;

-- Signals are permanent records; corrections must be represented by events,
-- not by deleting the original signal.
CREATE TRIGGER trg_smc_signal_delete_protected
BEFORE DELETE ON smc_signals
BEGIN
    SELECT RAISE(ABORT, 'Signal deletion is prohibited');
END;

-- Event history is append-only.
CREATE TRIGGER trg_smc_event_update_protected
BEFORE UPDATE ON smc_signal_events
BEGIN
    SELECT RAISE(ABORT, 'Signal events are immutable');
END;

CREATE TRIGGER trg_smc_event_delete_protected
BEFORE DELETE ON smc_signal_events
BEGIN
    SELECT RAISE(ABORT, 'Signal event deletion is prohibited');
END;
