-- SMC dataset schema, version 1
-- This file creates a dedicated database schema.
-- It does not access or modify research_dataset.db or market_history.db.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS smc_backtest_runs (
    backtest_run_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    mode                  TEXT NOT NULL CHECK (mode IN ('SMC_M1', 'SMC_M5')),
    pair                  TEXT NOT NULL,
    timeframe             TEXT NOT NULL CHECK (timeframe IN ('M1', 'M5')),
    started_at            TEXT NOT NULL,
    finished_at           TEXT,
    history_from          TEXT,
    history_to            TEXT,
    parameters_json       TEXT NOT NULL DEFAULT '{}'
                          CHECK (json_valid(parameters_json)),
    status                TEXT NOT NULL DEFAULT 'RUNNING'
                          CHECK (status IN ('RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED')),
    candles_checked       INTEGER NOT NULL DEFAULT 0 CHECK (candles_checked >= 0),
    signals_created       INTEGER NOT NULL DEFAULT 0 CHECK (signals_created >= 0),
    error_message         TEXT,
    CHECK (
        (mode = 'SMC_M1' AND timeframe = 'M1') OR
        (mode = 'SMC_M5' AND timeframe = 'M5')
    )
);

CREATE TABLE IF NOT EXISTS smc_signals (
    signal_id             INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_key            TEXT NOT NULL UNIQUE,
    source                TEXT NOT NULL CHECK (source IN ('LIVE', 'BACKTEST')),
    backtest_run_id       INTEGER,
    mode                  TEXT NOT NULL CHECK (mode IN ('SMC_M1', 'SMC_M5')),
    pair                  TEXT NOT NULL,
    timeframe             TEXT NOT NULL CHECK (timeframe IN ('M1', 'M5')),

    analysis_timestamp    TEXT NOT NULL,
    candle_timestamp      TEXT NOT NULL,
    signal_timestamp      TEXT NOT NULL,
    analysis_price        REAL,

    direction             TEXT NOT NULL CHECK (direction IN ('CALL', 'PUT')),
    status                TEXT NOT NULL DEFAULT 'CREATED'
                          CHECK (status IN (
                              'CREATED', 'WAITING_ENTRY', 'OPEN', 'COMPLETED',
                              'SKIPPED', 'ERROR', 'CANCELLED'
                          )),

    entry_timestamp       TEXT,
    entry_price           REAL,
    expiry_timestamp      TEXT,
    expiry_price          REAL,
    result                TEXT CHECK (result IS NULL OR result IN ('WIN', 'LOSS', 'DRAW')),

    analysis_data         TEXT NOT NULL DEFAULT '{}'
                          CHECK (json_valid(analysis_data)),
    config_data           TEXT NOT NULL DEFAULT '{}'
                          CHECK (json_valid(config_data)),
    error_message         TEXT,
    created_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY (backtest_run_id)
        REFERENCES smc_backtest_runs(backtest_run_id)
        ON DELETE RESTRICT,

    CHECK (
        (mode = 'SMC_M1' AND timeframe = 'M1') OR
        (mode = 'SMC_M5' AND timeframe = 'M5')
    ),
    CHECK (
        (source = 'LIVE' AND backtest_run_id IS NULL) OR
        (source = 'BACKTEST' AND backtest_run_id IS NOT NULL)
    ),
    CHECK (
        status != 'OPEN' OR
        (entry_timestamp IS NOT NULL AND entry_price IS NOT NULL)
    ),
    CHECK (
        status != 'COMPLETED' OR
        (
            entry_timestamp IS NOT NULL AND entry_price IS NOT NULL AND
            expiry_timestamp IS NOT NULL AND expiry_price IS NOT NULL AND
            result IS NOT NULL
        )
    )
);

CREATE TABLE IF NOT EXISTS smc_signal_events (
    event_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id             INTEGER NOT NULL,
    event_type            TEXT NOT NULL CHECK (event_type IN (
                              'SIGNAL_CREATED',
                              'DIRECTION_CONFIRMED',
                              'WAITING_ENTRY',
                              'ENTRY_RECORDED',
                              'EXPIRY_RECORDED',
                              'RESULT_CALCULATED',
                              'SIGNAL_SKIPPED',
                              'SIGNAL_ERROR',
                              'SIGNAL_CANCELLED',
                              'RECOVERY_RESUMED'
                          )),
    event_timestamp       TEXT NOT NULL,
    event_data            TEXT NOT NULL DEFAULT '{}'
                          CHECK (json_valid(event_data)),
    FOREIGN KEY (signal_id)
        REFERENCES smc_signals(signal_id)
        ON DELETE CASCADE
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
