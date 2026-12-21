-- The demo website's database login, demo_web: it can read the two databases and nothing else.
-- DEMO DATABASE ONLY. Run as demo_admin, with the same password as DEMO_WEB_PASSWORD:
--   docker compose -f docker-compose.demo.yml --env-file demo.env exec -T db \
--     psql -U demo_admin -d sprint -v ON_ERROR_STOP=1 -v pw=<password> < demo/demo_web_role.sql
-- Safe to run again: it only (re)sets demo_web and its read permissions.

\set QUIET on

-- The login: not a superuser, can't create databases or roles, owns nothing.
SELECT format('CREATE ROLE demo_web LOGIN PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'demo_web') \gexec
ALTER ROLE demo_web WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT
    PASSWORD :'pw';
-- Defaults for every session: read-only transactions, and a time limit on each query.
ALTER ROLE demo_web SET default_transaction_read_only = on;
ALTER ROLE demo_web SET statement_timeout = '30s';
ALTER ROLE demo_web SET idle_in_transaction_session_timeout = '60s';

-- Databases: PostgreSQL lets everyone (PUBLIC) connect to and make temporary tables in every
-- database by default. Take that away, then let demo_web connect to the two it reads only.
REVOKE ALL ON DATABASE sprint, glicko_rankings, postgres, template1 FROM PUBLIC;
GRANT CONNECT ON DATABASE sprint, glicko_rankings TO demo_web;

-- In each database: use the public schema, SELECT on its tables, and nothing more.
\connect sprint
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO demo_web;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO demo_web;

\connect glicko_rankings
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO demo_web;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO demo_web;

\echo demo_web: read-only login set up
