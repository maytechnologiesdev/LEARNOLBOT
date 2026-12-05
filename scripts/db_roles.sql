-- Least-privilege database roles (spec N7). Run ONCE as the Postgres owner/superuser, BEFORE the first migration:
--   docker compose -f docker-compose.prod.yml exec -T postgres psql -U learnol -d learnol \
--     -v app_password="'CHOOSE-A-LONG-RANDOM-PASSWORD'" -f - < scripts/db_roles.sql
-- Then put the app role in .env:  DATABASE_URL=postgresql+asyncpg://learnol_app:PASSWORD@postgres:5432/learnol
--                                 DATABASE_URL_SYNC=postgresql+psycopg://learnol_app:PASSWORD@postgres:5432/learnol
-- and keep the owner role only in MIGRATE_DATABASE_URL_SYNC (used by the `migrate` service, which needs DDL).
-- The app role can read and write rows but cannot create, alter or drop tables, and cannot TRUNCATE.
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'learnol_app') THEN
    CREATE ROLE learnol_app LOGIN;
  END IF;
END $$;
ALTER ROLE learnol_app PASSWORD :app_password;
GRANT CONNECT ON DATABASE learnol TO learnol_app;
GRANT USAGE ON SCHEMA public TO learnol_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO learnol_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO learnol_app;
-- Tables and sequences the migrator creates later are granted automatically:
ALTER DEFAULT PRIVILEGES FOR ROLE learnol IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO learnol_app;
ALTER DEFAULT PRIVILEGES FOR ROLE learnol IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO learnol_app;
