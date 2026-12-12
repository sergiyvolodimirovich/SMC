-- SMC V4: BACKTEST RUN PROTECTION

-- 1. New backtest runs must start in RUNNING state.
CREATE TRIGGER trg_smc_backtest_insert_guard
BEFORE INSERT ON smc_backtest_runs
WHEN NEW.status <> 'RUNNING'
  OR NEW.finished_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'New backtest must start as RUNNING without finished_at');
END;

-- 2. RUNNING must have no finished_at.
--    Terminal states must have finished_at.
CREATE TRIGGER trg_smc_backtest_finish_consistency
BEFORE UPDATE ON smc_backtest_runs
WHEN
    (NEW.status = 'RUNNING' AND NEW.finished_at IS NOT NULL)
    OR
    (NEW.status IN ('COMPLETED', 'FAILED', 'CANCELLED')
     AND NEW.finished_at IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'Backtest status and finished_at are inconsistent');
END;

-- 3. Backtest identity and configuration cannot change after creation.
CREATE TRIGGER trg_smc_backtest_identity_immutable
BEFORE UPDATE OF
    mode,
    pair,
    timeframe,
    started_at,
    history_from,
    history_to,
    parameters_json
ON smc_backtest_runs
BEGIN
    SELECT RAISE(ABORT, 'Backtest identity and parameters are immutable');
END;
