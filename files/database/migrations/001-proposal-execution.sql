-- Only for an existing database created with the previous baseline.
-- New installations already include this column in script-noctua.sql.
-- Apply explicitly before publishing the reconciled proposal workflow.
USE NOCTUA;
ALTER TABLE Processamento
    ADD COLUMN execution_id VARCHAR(191) NULL,
    ADD UNIQUE KEY uq_processamento_execution (execution_id);
