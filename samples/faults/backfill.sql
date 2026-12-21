MERGE INTO ods.account_state t
USING archive.account_2025 s ON (s.id = t.id)
WHEN MATCHED THEN UPDATE SET t.state = s.state
WHEN NOT MATCHED THEN INSERT (id, state) VALUES (s.id, s.state);
