INSERT INTO ${DW_SCHEMA}.account_state (id, state)
SELECT id, state FROM src.account;
