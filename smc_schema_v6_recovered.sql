-- SMC dataset schema, recovered V6
-- Reconstructed from V2 + V3/V4/V5 protections and the recorded V6 fixes.
-- TEST ONLY: apply to a new, isolated SMC database.
-- Does not access research_dataset.db or market_history.db.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS smc_backtest_runs (
    backtest_run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL CHECK (mode IN ('SMC_M1', 'SMC_M5')),
    pair TEXT NOT NULL,
    timeframe TEXT NOT NULL CHECK (timeframe IN ('M1', 'M5')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    history_from TEXT,
    history_to TEXT,
    parameters_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(parameters_json)),
    status TEXT NOT NULL DEFAULT 'RUNNING'
        CHECK (status IN ('RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED')),
    candles_checked INTEGER NOT NULL DEFAULT 0 CHECK (candles_checked >= 0),
    signals_created INTEGER NOT NULL DEFAULT 0 CHECK (signals_created >= 0),
    error_message TEXT,
    CHECK (
        (mode = 'SMC_M1' AND timeframe = 'M1') OR
        (mode = 'SMC_M5' AND timeframe = 'M5')
    )
);

CREATE TABLE IF NOT EXISTS smc_signals (
    signal_id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_key TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL CHECK (source IN ('LIVE', 'BACKTEST')),
    backtest_run_id INTEGER,
    mode TEXT NOT NULL CHECK (mode IN ('SMC_M1', 'SMC_M5')),
    pair TEXT NOT NULL,
    timeframe TEXT NOT NULL CHECK (timeframe IN ('M1', 'M5')),
    analysis_timestamp TEXT NOT NULL,
    candle_timestamp TEXT NOT NULL,
    signal_timestamp TEXT NOT NULL,
    analysis_price REAL,
    direction TEXT NOT NULL CHECK (direction IN ('CALL', 'PUT')),
    status TEXT NOT NULL DEFAULT 'CREATED'
        CHECK (status IN ('CREATED', 'WAITING_ENTRY', 'OPEN', 'COMPLETED',
                          'SKIPPED', 'ERROR', 'CANCELLED')),
    entry_timestamp TEXT,
    entry_price REAL,
    expiry_timestamp TEXT,
    expiry_price REAL,
    result TEXT CHECK (result IS NULL OR result IN ('WIN', 'LOSS', 'DRAW')),
    analysis_data TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(analysis_data)),
    config_data TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(config_data)),
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (backtest_run_id)
        REFERENCES smc_backtest_runs(backtest_run_id) ON DELETE RESTRICT,
    CHECK (
        (mode = 'SMC_M1' AND timeframe = 'M1') OR
        (mode = 'SMC_M5' AND timeframe = 'M5')
    ),
    CHECK (
        (source = 'LIVE' AND backtest_run_id IS NULL) OR
        (source = 'BACKTEST' AND backtest_run_id IS NOT NULL)
    ),
    CHECK (
        (entry_timestamp IS NULL AND entry_price IS NULL) OR
        (entry_timestamp IS NOT NULL AND entry_price IS NOT NULL)
    ),
    CHECK (
        (expiry_timestamp IS NULL AND expiry_price IS NULL) OR
        (expiry_timestamp IS NOT NULL AND expiry_price IS NOT NULL)
    ),
    CHECK (result IS NULL OR status = 'COMPLETED'),
    CHECK (status != 'OPEN' OR
           (entry_timestamp IS NOT NULL AND entry_price IS NOT NULL)),
    CHECK (
        status != 'COMPLETED' OR
        (entry_timestamp IS NOT NULL AND entry_price IS NOT NULL AND
         expiry_timestamp IS NOT NULL AND expiry_price IS NOT NULL AND
         result IS NOT NULL)
    )
);

CREATE TABLE IF NOT EXISTS smc_signal_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id INTEGER NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN (
        'SIGNAL_CREATED', 'DIRECTION_CONFIRMED', 'WAITING_ENTRY',
        'ENTRY_RECORDED', 'EXPIRY_RECORDED', 'RESULT_CALCULATED',
        'SIGNAL_SKIPPED', 'SIGNAL_ERROR', 'SIGNAL_CANCELLED',
        'RECOVERY_RESUMED'
    )),
    event_timestamp TEXT NOT NULL,
    event_data TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(event_data)),
    FOREIGN KEY (signal_id)
        REFERENCES smc_signals(signal_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_smc_signals_mode_pair_time
    ON smc_signals(mode, pair, candle_timestamp);
CREATE INDEX IF NOT EXISTS idx_smc_signals_status
    ON smc_signals(status);
CREATE INDEX IF NOT EXISTS idx_smc_signals_source
    ON smc_signals(source);
CREATE INDEX IF NOT EXISTS idx_smc_events_signal_time
    ON smc_signal_events(signal_id, event_timestamp);
CREATE INDEX IF NOT EXISTS idx_smc_backtest_runs_mode_status
    ON smc_backtest_runs(mode, status);

-- 1. Signal lifecycle transitions.
CREATE TRIGGER IF NOT EXISTS trg_smc_signal_status_transition
BEFORE UPDATE OF status ON smc_signals
FOR EACH ROW
WHEN NEW.status <> OLD.status
 AND NOT (
      (OLD.status = 'CREATED' AND NEW.status IN ('WAITING_ENTRY', 'SKIPPED', 'ERROR', 'CANCELLED'))
   OR (OLD.status = 'WAITING_ENTRY' AND NEW.status IN ('OPEN', 'SKIPPED', 'ERROR', 'CANCELLED'))
   OR (OLD.status = 'OPEN' AND NEW.status IN ('COMPLETED', 'ERROR', 'CANCELLED'))
 )
BEGIN
    SELECT RAISE(ABORT, 'Invalid SMC signal status transition');
END;

-- 2. Terminal signal immutability; exact no-op updates are permitted.
CREATE TRIGGER IF NOT EXISTS trg_smc_terminal_signal_immutable
BEFORE UPDATE ON smc_signals
FOR EACH ROW
WHEN OLD.status IN ('COMPLETED', 'SKIPPED', 'ERROR', 'CANCELLED')
 AND (
      NEW.signal_key IS NOT OLD.signal_key OR NEW.source IS NOT OLD.source
   OR NEW.backtest_run_id IS NOT OLD.backtest_run_id OR NEW.mode IS NOT OLD.mode
   OR NEW.pair IS NOT OLD.pair OR NEW.timeframe IS NOT OLD.timeframe
   OR NEW.analysis_timestamp IS NOT OLD.analysis_timestamp
   OR NEW.candle_timestamp IS NOT OLD.candle_timestamp
   OR NEW.signal_timestamp IS NOT OLD.signal_timestamp
   OR NEW.analysis_price IS NOT OLD.analysis_price
   OR NEW.direction IS NOT OLD.direction OR NEW.status IS NOT OLD.status
   OR NEW.entry_timestamp IS NOT OLD.entry_timestamp OR NEW.entry_price IS NOT OLD.entry_price
   OR NEW.expiry_timestamp IS NOT OLD.expiry_timestamp OR NEW.expiry_price IS NOT OLD.expiry_price
   OR NEW.result IS NOT OLD.result OR NEW.analysis_data IS NOT OLD.analysis_data
   OR NEW.config_data IS NOT OLD.config_data OR NEW.error_message IS NOT OLD.error_message
   OR NEW.created_at IS NOT OLD.created_at OR NEW.updated_at IS NOT OLD.updated_at
 )
BEGIN
    SELECT RAISE(ABORT, 'Terminal SMC signal is immutable');
END;

-- 3. Signal identity and original analysis snapshot are immutable.
-- Same-value assignments are allowed.
CREATE TRIGGER IF NOT EXISTS trg_smc_signal_identity_immutable
BEFORE UPDATE OF signal_key, source, backtest_run_id, mode, pair, timeframe,
                 analysis_timestamp, candle_timestamp, signal_timestamp,
                 analysis_price, direction, analysis_data, config_data, created_at
ON smc_signals
FOR EACH ROW
WHEN NEW.signal_key IS NOT OLD.signal_key
  OR NEW.source IS NOT OLD.source
  OR NEW.backtest_run_id IS NOT OLD.backtest_run_id
  OR NEW.mode IS NOT OLD.mode
  OR NEW.pair IS NOT OLD.pair
  OR NEW.timeframe IS NOT OLD.timeframe
  OR NEW.analysis_timestamp IS NOT OLD.analysis_timestamp
  OR NEW.candle_timestamp IS NOT OLD.candle_timestamp
  OR NEW.signal_timestamp IS NOT OLD.signal_timestamp
  OR NEW.analysis_price IS NOT OLD.analysis_price
  OR NEW.direction IS NOT OLD.direction
  OR NEW.analysis_data IS NOT OLD.analysis_data
  OR NEW.config_data IS NOT OLD.config_data
  OR NEW.created_at IS NOT OLD.created_at
BEGIN
    SELECT RAISE(ABORT, 'SMC signal identity and analysis snapshot are immutable');
END;

-- 4. Terminal backtest immutability; exact no-op updates are permitted.
CREATE TRIGGER IF NOT EXISTS trg_smc_backtest_terminal_immutable
BEFORE UPDATE ON smc_backtest_runs
FOR EACH ROW
WHEN OLD.status IN ('COMPLETED', 'FAILED', 'CANCELLED')
 AND (
      NEW.backtest_run_id IS NOT OLD.backtest_run_id OR NEW.mode IS NOT OLD.mode
   OR NEW.pair IS NOT OLD.pair OR NEW.timeframe IS NOT OLD.timeframe
   OR NEW.started_at IS NOT OLD.started_at OR NEW.finished_at IS NOT OLD.finished_at
   OR NEW.history_from IS NOT OLD.history_from OR NEW.history_to IS NOT OLD.history_to
   OR NEW.parameters_json IS NOT OLD.parameters_json OR NEW.status IS NOT OLD.status
   OR NEW.candles_checked IS NOT OLD.candles_checked
   OR NEW.signals_created IS NOT OLD.signals_created
   OR NEW.error_message IS NOT OLD.error_message
 )
BEGIN
    SELECT RAISE(ABORT, 'Terminal backtest runs are immutable');
END;

-- 5. Only RUNNING may transition to a terminal backtest state.
CREATE TRIGGER IF NOT EXISTS trg_smc_backtest_status_transition
BEFORE UPDATE OF status ON smc_backtest_runs
FOR EACH ROW
WHEN NOT (OLD.status = NEW.status OR
          (OLD.status = 'RUNNING' AND NEW.status IN ('COMPLETED', 'FAILED', 'CANCELLED')))
BEGIN
    SELECT RAISE(ABORT, 'Invalid backtest status transition');
END;

-- 6. Backtest audit records cannot be deleted.
CREATE TRIGGER IF NOT EXISTS trg_smc_backtest_delete_protected
BEFORE DELETE ON smc_backtest_runs
BEGIN
    SELECT RAISE(ABORT, 'Backtest run deletion is prohibited');
END;

-- 7. Signals cannot be deleted.
CREATE TRIGGER IF NOT EXISTS trg_smc_signal_delete_protected
BEFORE DELETE ON smc_signals
BEGIN
    SELECT RAISE(ABORT, 'Signal deletion is prohibited');
END;

-- 8. Event history is immutable; no-op updates are allowed.
CREATE TRIGGER IF NOT EXISTS trg_smc_event_update_protected
BEFORE UPDATE ON smc_signal_events
FOR EACH ROW
WHEN NEW.event_id IS NOT OLD.event_id
  OR NEW.signal_id IS NOT OLD.signal_id
  OR NEW.event_type IS NOT OLD.event_type
  OR NEW.event_timestamp IS NOT OLD.event_timestamp
  OR NEW.event_data IS NOT OLD.event_data
BEGIN
    SELECT RAISE(ABORT, 'Signal events are immutable');
END;

-- 9. Events cannot be deleted.
CREATE TRIGGER IF NOT EXISTS trg_smc_event_delete_protected
BEFORE DELETE ON smc_signal_events
BEGIN
    SELECT RAISE(ABORT, 'Signal event deletion is prohibited');
END;

-- 10. New backtests must start RUNNING without finished_at.
CREATE TRIGGER IF NOT EXISTS trg_smc_backtest_insert_guard
BEFORE INSERT ON smc_backtest_runs
FOR EACH ROW
WHEN NEW.status <> 'RUNNING' OR NEW.finished_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'New backtest must start as RUNNING without finished_at');
END;

-- 11. Backtest status and finished_at must agree.
CREATE TRIGGER IF NOT EXISTS trg_smc_backtest_finish_consistency
BEFORE UPDATE ON smc_backtest_runs
FOR EACH ROW
WHEN (NEW.status = 'RUNNING' AND NEW.finished_at IS NOT NULL)
  OR (NEW.status IN ('COMPLETED', 'FAILED', 'CANCELLED') AND NEW.finished_at IS NULL)
BEGIN
    SELECT RAISE(ABORT, 'Backtest status and finished_at are inconsistent');
END;

-- 12. Backtest identity/configuration cannot change; same-value assignments are allowed.
CREATE TRIGGER IF NOT EXISTS trg_smc_backtest_identity_immutable
BEFORE UPDATE OF mode, pair, timeframe, started_at, history_from, history_to, parameters_json
ON smc_backtest_runs
FOR EACH ROW
WHEN NEW.mode IS NOT OLD.mode
  OR NEW.pair IS NOT OLD.pair
  OR NEW.timeframe IS NOT OLD.timeframe
  OR NEW.started_at IS NOT OLD.started_at
  OR NEW.history_from IS NOT OLD.history_from
  OR NEW.history_to IS NOT OLD.history_to
  OR NEW.parameters_json IS NOT OLD.parameters_json
BEGIN
    SELECT RAISE(ABORT, 'Backtest identity and parameters are immutable');
END;

-- 13. New signals must start CREATED.
CREATE TRIGGER IF NOT EXISTS trg_smc_signal_insert_guard
BEFORE INSERT ON smc_signals
FOR EACH ROW
WHEN NEW.status <> 'CREATED'
BEGIN
    SELECT RAISE(ABORT, 'New SMC signal must start as CREATED');
END;

-- 14. BACKTEST signal must match linked run pair/mode/timeframe.
CREATE TRIGGER IF NOT EXISTS trg_smc_backtest_signal_link_guard
BEFORE INSERT ON smc_signals
FOR EACH ROW
WHEN NEW.source = 'BACKTEST'
 AND NOT EXISTS (
     SELECT 1 FROM smc_backtest_runs AS r
     WHERE r.backtest_run_id = NEW.backtest_run_id
       AND r.pair = NEW.pair
       AND r.mode = NEW.mode
       AND r.timeframe = NEW.timeframe
 )
BEGIN
    SELECT RAISE(ABORT, 'BACKTEST signal does not match linked run pair/mode/timeframe');
END;
