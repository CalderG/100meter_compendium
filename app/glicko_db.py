"""Read-only access to the glicko_rankings database built by dbBuilder.py.

Browsing uses the app's own login through a small pool. Free-form SQL from the
query page runs as `glicko_reader`, a login that can only connect to
glicko_rankings and SELECT from its tables, inside a read-only transaction with a
statement timeout and a row cap. That matters because the app's own login is the
PostgreSQL superuser, which could otherwise read server files or run programs.
"""
import os
import time
from contextlib import contextmanager

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .db import database_url
from .schema import Column, Dataset, ValidationError, fetch_tuples

GLICKO_DB = os.environ.get("GLICKO_DB", "glicko_rankings")
READER_ROLE = os.environ.get("GLICKO_READER_USER", "glicko_reader")
READER_PASSWORD = os.environ.get("GLICKO_READER_PASSWORD", "glicko-reader")
QUERY_TIMEOUT = os.environ.get("GLICKO_QUERY_TIMEOUT", "15s")
QUERY_MAX_ROWS = 5000

_pool = None


class GlickoUnavailable(RuntimeError):
    """glicko_rankings has not been built yet (run `flask build-glicko`)."""


def glicko_url():
    return make_conninfo(database_url(), dbname=GLICKO_DB)


def reader_url():
    return make_conninfo(database_url(), dbname=GLICKO_DB, user=READER_ROLE, password=READER_PASSWORD,
                         connect_timeout=5)


def exists():
    with psycopg.connect(database_url(), connect_timeout=5) as conn:
        return conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (GLICKO_DB,)).fetchone() is not None


@contextmanager
def connection():
    # Check first: a pool pointed at a missing database retries in the background
    # and only fails after its timeout.
    global _pool
    if _pool is None:
        if not exists():
            raise GlickoUnavailable(GLICKO_DB)
        _pool = ConnectionPool(glicko_url(), min_size=1, max_size=4, kwargs={"row_factory": dict_row}, open=True)
    with _pool.connection() as conn:
        conn.read_only = True
        yield conn


def list_tables(conn):
    """Every table in glicko_rankings as a read-only Dataset."""
    names = [r[0] for r in fetch_tuples(conn, """
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name""")]
    return [get_table(conn, n) for n in names]


def get_table(conn, table):
    cols = fetch_tuples(conn, """
        SELECT column_name, data_type FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position""", (table,))
    if not cols:
        return None
    pk = fetch_tuples(conn, """
        SELECT k.column_name FROM information_schema.table_constraints c
        JOIN information_schema.key_column_usage k USING (constraint_schema, constraint_name, table_name)
        WHERE c.table_schema = 'public' AND c.table_name = %s AND c.constraint_type = 'PRIMARY KEY'
        ORDER BY k.ordinal_position LIMIT 1""", (table,))
    return Dataset(table, GLICKO_DB, pk[0][0] if pk else cols[0][0], False,
                   tuple(Column(n, t) for n, t in cols), read_only=True)


def ensure_reader(admin_url=None):
    """Create/refresh the glicko_reader login and its SELECT-only grants. Idempotent."""
    admin_url = admin_url or database_url()
    with psycopg.connect(admin_url, autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (GLICKO_DB,)).fetchone() is None:
            return False
        role = sql.Identifier(READER_ROLE)
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (READER_ROLE,)).fetchone() is None:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(role, sql.Literal(READER_PASSWORD)))
        conn.execute(sql.SQL("ALTER ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}")
                     .format(role, sql.Literal(READER_PASSWORD)))
        # Defaults for every session, on top of what run_query sets per query.
        conn.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(role))
        conn.execute(sql.SQL("ALTER ROLE {} SET statement_timeout = {}").format(role, sql.Literal(QUERY_TIMEOUT)))
        # It may connect to glicko_rankings; the sprint database lets PUBLIC connect
        # by default, so close that (the app's own login owns it and is unaffected).
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(GLICKO_DB), role))
        main_db = conninfo_to_dict(admin_url).get("dbname")
        if main_db and main_db != GLICKO_DB:
            conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(sql.Identifier(main_db)))
    with psycopg.connect(make_conninfo(admin_url, dbname=GLICKO_DB), autocommit=True) as conn:
        role = sql.Identifier(READER_ROLE)
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
        conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(role))
        conn.execute(sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {}").format(role))
    return True


def run_query(text, limit=500):
    """Run one read-only query as glicko_reader. Returns columns, rows, truncation flag and timing."""
    text = (text or "").strip().rstrip(";").strip()
    if not text:
        raise ValidationError("Enter a SQL query")
    limit = max(1, min(int(limit), QUERY_MAX_ROWS))
    started = time.perf_counter()
    try:
        with psycopg.connect(reader_url()) as conn:
            conn.read_only = True
            conn.execute("SELECT set_config('statement_timeout', %s, true)", (QUERY_TIMEOUT,))
            # A server-side cursor (DECLARE ... CURSOR FOR <query>) only accepts a
            # single row-returning query, and only `limit` + 1 rows are fetched.
            with conn.cursor(name="glicko_query") as cur:
                cur.execute(text)
                rows = [list(r) for r in cur.fetchmany(limit + 1)]   # lists: column names may repeat
                columns = [d.name for d in cur.description] if cur.description else []
    except psycopg.errors.QueryCanceled:
        raise ValidationError(f"Query cancelled: it ran longer than {QUERY_TIMEOUT}") from None
    except psycopg.OperationalError as e:
        if not exists():
            raise GlickoUnavailable(GLICKO_DB) from None
        raise ValidationError(f"Could not connect as {READER_ROLE}: {e}. Run `flask glicko-reader`.") from None
    except psycopg.Error as e:
        message = e.diag.message_primary or str(e)
        if e.diag.message_hint:
            message += f" (hint: {e.diag.message_hint})"
        raise ValidationError(message) from None
    return {
        "columns": columns,
        "rows": rows[:limit],
        "truncated": len(rows) > limit,
        "limit": limit,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }


EXAMPLES = {
    "Current leaderboard": """SELECT name, athlete_id, round(rating::numeric, 1) AS rating,
       round(rd::numeric, 1) AS rd, last_race_date
FROM athlete_ratings
ORDER BY rating DESC
LIMIT 50""",
    "Top 20 by peak rating in 2024": """SELECT athlete_id, max(name) AS name, round(max(rating_after)::numeric, 1) AS peak_rating
FROM rating_history
WHERE date >= '2024-01-01' AND date < '2025-01-01'
GROUP BY athlete_id
ORDER BY peak_rating DESC
LIMIT 20""",
    "Year-end #1 by peak rating, 2000 on": """SELECT DISTINCT ON (year) year, name, athlete_id, round(peak::numeric, 1) AS peak_rating
FROM (SELECT left(date, 4) AS year, athlete_id, max(name) AS name, max(rating_after) AS peak
      FROM rating_history WHERE date >= '2000-01-01'
      GROUP BY 1, 2) p
ORDER BY year, peak DESC""",
    "One athlete's rating history": """SELECT date, venue, round, round(time_corrected::numeric, 3) AS time_corrected,
       round(rating_before::numeric, 1) AS before, round(rating_after::numeric, 1) AS after,
       round(rd_after::numeric, 1) AS rd
FROM rating_history
WHERE name ILIKE '%Usain Bolt%'
ORDER BY date, id""",
    "Biggest single-race gains": """SELECT name, date, venue, round, opponent_count,
       round((rating_after - rating_before)::numeric, 1) AS gain
FROM rating_history
ORDER BY rating_after - rating_before DESC
LIMIT 25""",
}
