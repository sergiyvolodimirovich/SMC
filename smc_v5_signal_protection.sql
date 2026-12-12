-- SMC V5: SIGNAL INITIAL STATUS PROTECTION

CREATE TRIGGER trg_smc_signal_insert_guard
BEFORE INSERT ON smc_signals
WHEN NEW.status <> 'CREATED'
BEGIN
    SELECT RAISE(ABORT, 'New SMC signal must start as CREATED');
END;
