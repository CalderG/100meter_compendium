"""
Builds head-to-head records between every pair of athletes who ran in the same race.

Reads race rows from the sprint site's `rankingdata_static_reranked` table and writes
two tables to the same sprint database:

  raw_h2h_results         one row per athlete per opponent per race, with the winner
  cumulative_h2h_records  each athlete's running totals against each opponent

Rules:
  * A race is a group of rows sharing venue, date, Round and competitionId.
    competitionId keeps apart separate meets that reuse the same round label on the
    same day (e.g. junior and senior national championship heats).
  * Finishing order is the first integer in pos, then result (rounded to 2 decimals,
    to ignore float noise) to break a tie on pos.
  * Two athletes with the same pos AND the same result drew.
  * Opponents are identified by athleteId, not name. When an athlete and their
    opponent share a name, opponent_name becomes "Name (opponent athleteId)".
  * If an athlete appears more than once in a race, only their best row is used.
  * rate = wins / (wins + losses + draws).
  * The final_ variants of wins, losses, draws, rate and win_loss_difference count only
    races whose Round is a final ("Final 1", "Final 2", ...). final_rate is NULL for a pair
    that never met in a final.
  * Names are repaired with fix_mojibake.repair(), as the Glicko builder does.

Every run is a full rebuild inside one transaction: both tables are dropped and
recreated, and readers keep seeing the old tables until the new ones are committed.
Both are registered in _datasets so they appear on the site.

Usage (inside the web container, from /srv):
    python -m app.sprinter_h2h [--source-table NAME]
"""

import argparse
import os

import psycopg
from psycopg import sql

from . import fix_mojibake

DEFAULT_SOURCE_TABLE = "rankingdata"
RAW_TABLE = "raw_h2h_results"
CUMULATIVE_TABLE = "cumulative_h2h_records"
SOURCE_FILE = "sprinter_h2h.py"
FINAL_ROUND = "final%"        # Round values of finals, matched case-insensitively with ILIKE


def database_url():
    return os.environ.get("DATABASE_URL", "postgresql://sprint:sprint@localhost:5432/sprint")


def load_names(conn, source_table):
    """Temp table mapping each stored (athleteId, name) to its repaired name."""
    pairs = conn.execute(sql.SQL('SELECT DISTINCT "athleteId", name FROM {}').format(
        sql.Identifier(source_table))).fetchall()
    conn.execute("CREATE TEMP TABLE h2h_names (athlete_id BIGINT, raw_name TEXT, name TEXT) ON COMMIT DROP")
    with conn.cursor().copy("COPY h2h_names (athlete_id, raw_name, name) FROM STDIN") as copy:
        for athlete_id, raw_name in pairs:
            copy.write_row((athlete_id, raw_name, fix_mojibake.repair(raw_name)))
    repaired = sum(1 for _, raw_name in pairs if fix_mojibake.repair(raw_name) != raw_name)
    print(f"read {len(pairs)} athlete names ({repaired} repaired)")


def build_entries(conn, source_table):
    """Temp table of one row per athlete per race: place, rounded result and repaired name."""
    conn.execute(sql.SQL("""
        CREATE TEMP TABLE h2h_entries ON COMMIT DROP AS
        SELECT DISTINCT ON (s.venue, s.date, s."Round", s."competitionId", s."athleteId")
               s.venue, s.date, s."Round", s."competitionId", s."athleteId" AS athlete_id, n.name,
               substring(s.pos from '^\\s*(\\d+)')::int AS place,
               round(s.result::numeric, 2) AS result,
               s.date || lpad(s._row_id::text, 12, '0') AS recency
        FROM {} s
        JOIN h2h_names n ON n.athlete_id = s."athleteId" AND n.raw_name IS NOT DISTINCT FROM s.name
        ORDER BY s.venue, s.date, s."Round", s."competitionId", s."athleteId", place, result, s._row_id
    """).format(sql.Identifier(source_table)))
    print(f"{conn.execute('SELECT count(*) FROM h2h_entries').fetchone()[0]} race entries")


def build_pairs(conn):
    """Temp table of every ordered pair of athletes in a race, with the outcome for the first."""
    conn.execute("""
        CREATE TEMP TABLE h2h_pairs ON COMMIT DROP AS
        SELECT a.athlete_id, a.name, a.recency,
               b.athlete_id AS opponent_id,
               CASE WHEN a.name = b.name THEN b.name || ' (' || b.athlete_id || ')' ELSE b.name END AS opponent_name,
               b.recency AS opponent_recency,
               CASE WHEN a.place = b.place AND a.result = b.result THEN 0
                    WHEN (a.place, a.result) < (b.place, b.result) THEN 1
                    ELSE -1 END AS outcome,
               a.venue, a.date, a."Round", a."competitionId", a.place, b.place AS opponent_place
        FROM h2h_entries a
        JOIN h2h_entries b
          ON a.venue = b.venue AND a.date = b.date AND a."Round" = b."Round"
         AND a."competitionId" IS NOT DISTINCT FROM b."competitionId"
         AND a.athlete_id <> b.athlete_id
    """)


def write_raw(conn):
    conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(RAW_TABLE)))
    conn.execute(sql.SQL("""
        CREATE TABLE {} (
            _row_id              BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            "athleteId"          BIGINT,
            name                 TEXT,
            "opponent_athleteId" BIGINT,
            opponent_name        TEXT,
            winner               TEXT,
            venue                TEXT,
            date                 TEXT,
            "Round"              TEXT,
            "competitionId"      BIGINT
        )""").format(sql.Identifier(RAW_TABLE)))
    conn.execute(sql.SQL("""
        INSERT INTO {} ("athleteId", name, "opponent_athleteId", opponent_name, winner,
                        venue, date, "Round", "competitionId")
        SELECT athlete_id, name, opponent_id, opponent_name,
               CASE outcome WHEN 0 THEN 'Draw' WHEN 1 THEN name ELSE opponent_name END,
               venue, date, "Round", "competitionId"::bigint
        FROM h2h_pairs
        ORDER BY date, venue, "competitionId", "Round", place, athlete_id, opponent_place, opponent_id
    """).format(sql.Identifier(RAW_TABLE)))
    for column in ("athleteId", "opponent_athleteId"):
        conn.execute(sql.SQL("CREATE INDEX ON {} ({})").format(sql.Identifier(RAW_TABLE), sql.Identifier(column)))


def write_cumulative(conn):
    conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(CUMULATIVE_TABLE)))
    conn.execute(sql.SQL("""
        CREATE TABLE {} (
            _row_id              BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            "athleteId"          BIGINT,
            name                 TEXT,
            "opponent_athleteId" BIGINT,
            opponent_name        TEXT,
            wins                 BIGINT,
            losses               BIGINT,
            draws                BIGINT,
            rate                 DOUBLE PRECISION,
            win_loss_difference  BIGINT,
            final_wins                 BIGINT,
            final_losses               BIGINT,
            final_draws                BIGINT,
            final_rate                 DOUBLE PRECISION,
            final_win_loss_difference  BIGINT
        )""").format(sql.Identifier(CUMULATIVE_TABLE)))
    # Names come from each athlete's most recent race (a few ids carry more than one name).
    conn.execute(sql.SQL("""
        INSERT INTO {} ("athleteId", name, "opponent_athleteId", opponent_name,
                        wins, losses, draws, rate, win_loss_difference,
                        final_wins, final_losses, final_draws, final_rate, final_win_loss_difference)
        SELECT athlete_id, name, opponent_id, opponent_name, wins, losses, draws,
               wins::double precision / (wins + losses + draws), wins - losses,
               final_wins, final_losses, final_draws,
               final_wins::double precision / nullif(final_wins + final_losses + final_draws, 0),
               final_wins - final_losses
        FROM (
            SELECT athlete_id, opponent_id,
                   (array_agg(name ORDER BY recency DESC))[1] AS name,
                   (array_agg(opponent_name ORDER BY opponent_recency DESC))[1] AS opponent_name,
                   count(*) FILTER (WHERE outcome = 1)  AS wins,
                   count(*) FILTER (WHERE outcome = -1) AS losses,
                   count(*) FILTER (WHERE outcome = 0)  AS draws,
                   count(*) FILTER (WHERE outcome = 1 AND "Round" ILIKE %(final)s)  AS final_wins,
                   count(*) FILTER (WHERE outcome = -1 AND "Round" ILIKE %(final)s) AS final_losses,
                   count(*) FILTER (WHERE outcome = 0 AND "Round" ILIKE %(final)s)  AS final_draws
            FROM h2h_pairs
            GROUP BY athlete_id, opponent_id
        ) totals
        ORDER BY athlete_id, opponent_id
    """).format(sql.Identifier(CUMULATIVE_TABLE)), {"final": FINAL_ROUND})
    for column in ("athleteId", "opponent_athleteId"):
        conn.execute(sql.SQL("CREATE INDEX ON {} ({})").format(
            sql.Identifier(CUMULATIVE_TABLE), sql.Identifier(column)))


def register(conn, table):
    """List the table on the site's Datasets page."""
    conn.execute(
        """INSERT INTO _datasets (table_name, source_file, pk_column, synthetic_pk, computed_columns)
           VALUES (%s, %s, '_row_id', true, '{}')
           ON CONFLICT (table_name) DO UPDATE SET source_file = EXCLUDED.source_file,
               pk_column = EXCLUDED.pk_column, synthetic_pk = EXCLUDED.synthetic_pk,
               computed_columns = EXCLUDED.computed_columns, loaded_at = now()""",
        (table, SOURCE_FILE),
    )


def build(source_table=DEFAULT_SOURCE_TABLE, url=None):
    with psycopg.connect(url or database_url()) as conn:     # one transaction: commit on success
        load_names(conn, source_table)
        build_entries(conn, source_table)
        build_pairs(conn)
        write_raw(conn)
        write_cumulative(conn)
        register(conn, RAW_TABLE)
        register(conn, CUMULATIVE_TABLE)
        raw = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(RAW_TABLE))).fetchone()[0]
        cumulative = conn.execute(
            sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(CUMULATIVE_TABLE))).fetchone()[0]
    print(f"wrote {raw} rows to {RAW_TABLE} and {cumulative} rows to {CUMULATIVE_TABLE}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-table", default=DEFAULT_SOURCE_TABLE, help="table in the sprint database to read")
    args = parser.parse_args()
    build(args.source_table)


if __name__ == "__main__":
    main()
