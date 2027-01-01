-- Creates non-superuser application role so PostgreSQL RLS is genuinely enforced.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nexus_app') THEN
        CREATE ROLE nexus_app
            LOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOBYPASSRLS
            PASSWORD 'nexus_app_pass';
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO nexus_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO nexus_app;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO nexus_app;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO nexus_app;

ALTER DEFAULT PRIVILEGES FOR ROLE nexus_admin IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO nexus_app;
ALTER DEFAULT PRIVILEGES FOR ROLE nexus_admin IN SCHEMA public
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO nexus_app;
ALTER DEFAULT PRIVILEGES FOR ROLE nexus_admin IN SCHEMA public
    GRANT EXECUTE ON FUNCTIONS TO nexus_app;
