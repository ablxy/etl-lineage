CREATE CONSTRAINT kettle_uid IF NOT EXISTS FOR (n:KettleEntity) REQUIRE n.uid IS UNIQUE;
CREATE INDEX kettle_project IF NOT EXISTS FOR (n:KettleEntity) ON (n.project);
