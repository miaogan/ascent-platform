-- Fresh HA projects need a separate code_learning database on the shared
-- PostgreSQL instance. The application creates its own tables after startup.
SELECT 'CREATE DATABASE sc_app'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'sc_app')
\gexec
