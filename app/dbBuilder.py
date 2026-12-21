"""
Builds Glicko ratings for every athlete in the dataset, keyed on athleteId.

Reads race data from the sprint site's `rankingdata_static_reranked` table (the
static data with wind-split rounds and time-ordered positions) and writes the
ratings to a separate PostgreSQL database, `glicko_rankings`, on the same server
(so it lives in the same pgdata volume). The rating maths is unchanged: it is all
in rankingSystem.py, novelty.py and fix_mojibake.repair().

Pipeline:
  1. Read the source table (the SQL-derived columns included) from the sprint
     database, repairing double-encoded names on the way in.
  2. Order the distinct races (venue, date, Round) chronologically (ties broken by
     round stage: Heat < Quarterfinal < Semifinal < Final, since those can share
     the same date/venue), then by venue and Round in code-point order - the order
     SQLite's BINARY collation gave the original script.
  3. Count novelty precedents over that race order (novelty.py) and store the
     snapshot in glicko_rankings.results.
  4. Walk the races in that order. For each race:
       - fetch the field and each athlete's current rating/RD (or 1000/350 if new);
       - compute the Glicko update for every athlete in that race (rankingSystem.py),
         using the other athletes in the SAME race as opponents;
       - record the new rating and a rating_history row.
  5. Write athlete_ratings and rating_history.

Every run is a full rebuild inside one transaction: the three tables are emptied
and refilled, so ratings are never replayed on top of a previous run's final
ratings, and readers keep seeing the old tables until the new ones are committed.

The working set (the results rows and each athlete's current rating) is held in
memory rather than re-queried per race. That gives the same results as the
SQLite version's per-race SELECTs, which only ever read back what this script
had just written, without ~250,000 round trips to the server.

Usage (inside the web container, from /srv):
    flask build-glicko [--option NAME] [--limit N]
    python -m app.dbBuilder [--option NAME] [--limit N]
"""

import argparse
import os
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

# Novelty is a script to account for the first time a major performance is ran, e.g. Maurice Greene's 9.79
# is the first 9.79, so it is weighted more than a 9.79 today

# fix_mojibake is a script to fix names that were broken due to stuff like accent characters
# rankingSystem is the script that does the glicko calculations
from . import fix_mojibake
from . import novelty
from . import rankingSystem as glicko

HERE = Path(__file__).resolve().parent
SCHEMA_PATH = HERE / "schema_by_id.sql"
DEFAULT_SOURCE_TABLE = "rankingdata"
DEFAULT_TARGET_DB = "glicko_rankings"

# results column <- source table column. The SQL-derived columns come
# straight from the table the site keeps current.
SOURCE_COLUMNS = {
    "source_row_id": "_row_id",
    "venue": "venue",
    "date": "date",
    "athleteId": "athleteId",
    "name": "name",
    "time_corrected": "time-corrected",
    "SeasonBest_Corrected": "SeasonBest_Corrected",
    "PersonalBest_Corrected": "PersonalBest_Corrected",
    "Round": "Round",
    "PreviousPlacement": "PreviousPlacement",
    "PreviousTime_Corrected": "PreviousTime-Corrected",
    "PerformanceMovingAverage_Time_Corrected": "PerformanceMovingAverage_Time-Corrected",
    "PlacementAverage": "PlacementAverage",
}
# --pressure: the same, with the time-corrected columns' -Pressure variants (features.py: the wind
# and pressure correction in place of the wind and altitude one), into glicko_ratings_pressureTest.
PRESSURE_COLUMNS = {**SOURCE_COLUMNS,
                    "time_corrected": "TimeCorrected-Pressure",
                    "SeasonBest_Corrected": "SeasonBest_Corrected-Pressure",
                    "PersonalBest_Corrected": "PersonalBest_Corrected-Pressure",
                    "PreviousTime_Corrected": "PreviousTime-Corrected-Pressure",
                    "PerformanceMovingAverage_Time_Corrected": "PerformanceMovingAverage_Time-Corrected-Pressure"}
PRESSURE_TARGET_DB = "glicko_ratings_pressureTest"

# Round stage used to order races that share a date (SQLite's LIKE was
# case-insensitive, hence lower()).
STAGES = (("heat", 0), ("quarterfinal", 1), ("semifinal", 2), ("final", 3))

# Converts dates to ISO Format for later
DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y")


def to_iso(raw):
    raw = raw.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"unrecognised date format: {raw!r}")


def database_url():
    return os.environ.get("DATABASE_URL", "postgresql://sprint:sprint@localhost:5432/sprint")


def ensure_database(source_url, target_db):
    """Create the target database next to the sprint database if it is missing."""
    with psycopg.connect(source_url, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (target_db,)).fetchone()
        if not exists:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target_db)))
            print(f"created database {target_db}")


def load_results(source_conn, source_table, limit=None, columns=SOURCE_COLUMNS):
    """Read the race rows from the sprint database, in the table's import order (columns: results
    column <- source column, SOURCE_COLUMNS or PRESSURE_COLUMNS)."""
    query = sql.SQL("SELECT {} FROM {} ORDER BY _row_id{}").format(
        sql.SQL(", ").join(sql.Identifier(c) for c in columns.values()),
        sql.Identifier(source_table),
        sql.SQL(" LIMIT {}").format(sql.Literal(limit)) if limit else sql.SQL(""),
    )
    rows = []
    for values in source_conn.execute(query):
        row = dict(zip(columns, values))
        row["date"] = to_iso(row["date"])
        row["athleteId"] = str(row["athleteId"])     # TEXT key, as the CSV gave it
        # Names arrive double-encoded; repair on the way in so every database
        # built from here is clean.
        row["name"] = fix_mojibake.repair(row["name"])
        rows.append(row)
    print(f"read {len(rows)} result rows from {source_table}")
    return rows


def race_order(rows):
    """
    Group rows into races and order them like the SQLite version's

        GROUP BY venue, date, Round
        ORDER BY date, <round stage>, venue, Round

    Python compares strings by code point, which is the order SQLite's BINARY
    collation (and PostgreSQL's "C" collation) gives. The database's default
    en_US collation would order venues differently. Rows within a race keep
    import order, as SQLite returned them by rowid.
    """
    races = defaultdict(list)
    for row in rows:
        races[(row["venue"], row["date"], row["Round"])].append(row)

    def stage(round_name):
        lowered = round_name.lower()
        return next((rank for prefix, rank in STAGES if lowered.startswith(prefix)), 4)

    keys = sorted(races, key=lambda k: (k[1], stage(k[2]), k[0], k[2]))
    return [(key, races[key]) for key in keys]


def annotate_novelty(races):
    """Fill prior_faster_count / prior_total_count / prior_window_count on each row."""
    counts, totals, sizes = novelty.prior_faster_counts(
        [[row["time_corrected"] for row in field] for _, field in races],
        [race_date for (_, race_date, _), _ in races],
        glicko.NOVELTY_WINDOW_YEARS,
    )
    annotated = 0
    for (_, field), field_counts, field_totals, field_sizes in zip(races, counts, totals, sizes):
        for row, count, total, size in zip(field, field_counts, field_totals, field_sizes):
            row["prior_faster_count"] = count
            row["prior_total_count"] = total
            row["prior_window_count"] = size
            annotated += 1
    print(f"annotated {annotated} rows with prior_faster_count")


def days_between(earlier_iso, later_iso):
    if not earlier_iso:
        return None
    d1 = date.fromisoformat(earlier_iso)
    d2 = date.fromisoformat(later_iso)
    return (d2 - d1).days


def process_races(races):
    """Replay every race in order. Returns (athlete_ratings rows, rating_history rows)."""
    # Running bests as of BEFORE the race currently being scored. Updated only
    # after a race has been processed, so the anchor can never see the mark it is
    # being asked to bound. personal_best is all-time; season_best is per calendar
    # year, matching how SeasonBest_Corrected is defined.
    prior_pb = {}                # athlete_id -> best time_corrected so far
    prior_sb = {}                # (athlete_id, year) -> best time_corrected so far

    current = {}                 # athlete_id -> (name, rating, rd, last_race_date)
    history_rows = []
    print(f"{len(races)} distinct races to process")

    for i, ((venue, race_date, round_name), field) in enumerate(races):
        participants = []
        before_state = {}
        for row in field:
            athlete_id = row["athleteId"]
            _, rating, rd, last_date = current.get(
                athlete_id, (None, glicko.INITIAL_RATING, glicko.INITIAL_RD, None)
            )
            idle_days = days_between(last_date, race_date)
            # Absence widens RD and, past the grace period, pulls the rating back
            # toward the baseline. Both happen before the race is scored, so
            # rating_history records the prior actually used.
            rating = glicko.apply_inactivity_decay(rating, idle_days)
            rd = glicko.apply_inactivity_growth(rd, idle_days)
            # Option 4 widens RD for an athlete whose form is visibly moving. Applied
            # here, next to the inactivity growth, so rating_history.rd_before records
            # the prior actually used for this race.
            rd = glicko.apply_trend_inflation(rd, row["PreviousTime_Corrected"],
                                              row["PerformanceMovingAverage_Time_Corrected"])
            before_state[athlete_id] = (rating, rd)
            participants.append({
                "athlete_id": athlete_id,
                "name": row["name"],
                "rating": rating,
                "rd": rd,
                "time_corrected": row["time_corrected"],
                "season_best_corrected": row["SeasonBest_Corrected"],
                "personal_best_corrected": row["PersonalBest_Corrected"],
                "form_mean_corrected": row["PerformanceMovingAverage_Time_Corrected"],
                "previous_placement": row["PreviousPlacement"],
                "placement_average": row["PlacementAverage"],
                "previous_time_corrected": row["PreviousTime_Corrected"],
                "prior_faster_count": row["prior_faster_count"],
                "prior_total_count": row["prior_total_count"],
                "prior_window_count": row["prior_window_count"],
                # None on a debut / first race of a season; rankingSystem
                # falls back to the row's own bests in that case.
                "prior_season_best_corrected": prior_sb.get((athlete_id, race_date[:4]),
                                                            prior_pb.get(athlete_id)),
                "prior_personal_best_corrected": prior_pb.get(athlete_id),
            })

        updates = glicko.update_ratings_for_race(participants)

        for p in participants:
            athlete_id = p["athlete_id"]
            result = updates[athlete_id]
            rating_before, rd_before = before_state[athlete_id]
            current[athlete_id] = (p["name"], result["rating"], result["rd"], race_date)
            history_rows.append((
                athlete_id, p["name"], venue, race_date, round_name, p["time_corrected"],
                len(participants) - 1,
                result["opponent_quality_weight"], result["self_consistency_weight"],
                result["placement_surprise_multiplier"], result["novelty_multiplier"],
                rating_before, rd_before, result["rating"], result["rd"],
            ))

        # Roll the running bests forward only now that the race is scored.
        year = race_date[:4]
        for p in participants:
            aid, t = p["athlete_id"], p["time_corrected"]
            if aid not in prior_pb or t < prior_pb[aid]:
                prior_pb[aid] = t
            key = (aid, year)
            if key not in prior_sb or t < prior_sb[key]:
                prior_sb[key] = t

        if (i + 1) % 20000 == 0:
            print(f"  processed {i + 1}/{len(races)} races")

    rating_rows = [(aid, name, rating, rd, last) for aid, (name, rating, rd, last) in current.items()]
    print("done")
    return rating_rows, history_rows


def _copy(conn, table, columns, rows):
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(table), sql.SQL(", ").join(sql.Identifier(c.lower()) for c in columns))
    with conn.cursor().copy(statement) as copy:
        for row in rows:
            copy.write_row(row)


def build(option="corrected", source_url=None, target_db=DEFAULT_TARGET_DB,
          source_table=DEFAULT_SOURCE_TABLE, limit=None, pressure=False):
    settings = glicko.apply_option(option)
    print("option " + option + ": " + ", ".join(k + "=" + str(v) for k, v in settings.items()))

    source_url = source_url or database_url()
    ensure_database(source_url, target_db)

    with psycopg.connect(source_url) as source_conn:
        rows = load_results(source_conn, source_table, limit, PRESSURE_COLUMNS if pressure else SOURCE_COLUMNS)
    if pressure:
        print("using the -Pressure columns: " + ", ".join(
            c for k, c in PRESSURE_COLUMNS.items() if c != SOURCE_COLUMNS[k]))

    races = race_order(rows)
    annotate_novelty(races)
    rating_rows, history_rows = process_races(races)

    target_url = make_conninfo(source_url, dbname=target_db)
    with psycopg.connect(target_url) as conn:     # one transaction: commit on success
        conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.execute("TRUNCATE results, athlete_ratings, rating_history RESTART IDENTITY")
        result_columns = [*SOURCE_COLUMNS, "prior_faster_count", "prior_total_count", "prior_window_count"]
        _copy(conn, "results", result_columns, ([row[c] for c in result_columns] for row in rows))
        _copy(conn, "athlete_ratings", ["athlete_id", "name", "rating", "rd", "last_race_date"], rating_rows)
        _copy(conn, "rating_history", [
            "athlete_id", "name", "venue", "date", "round", "time_corrected", "opponent_count",
            "opponent_quality_weight", "self_consistency_weight",
            "placement_surprise_multiplier", "novelty_multiplier",
            "rating_before", "rd_before", "rating_after", "rd_after",
        ], history_rows)
        print(f"wrote {len(rows)} results, {len(rating_rows)} athlete_ratings, "
              f"{len(history_rows)} rating_history rows to {target_db}")

        top = conn.execute(
            "SELECT athlete_id, name, rating, rd FROM athlete_ratings "
            "ORDER BY rating DESC LIMIT 10"
        ).fetchall()
    print("\nTop 10 by rating:")
    for athlete_id, name, rating, rd in top:
        print(f"  {name:28s} {athlete_id:16s} rating={rating:8.2f}  rd={rd:6.2f}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--option", default="corrected",
                        choices=sorted(glicko.OPTIONS),
                        help="which recent-form weighting preset to apply")
    parser.add_argument("--target-db", help=f"database to write the ratings to (default {DEFAULT_TARGET_DB}, "
                                             f"or {PRESSURE_TARGET_DB} with --pressure)")
    parser.add_argument("--source-table", default=DEFAULT_SOURCE_TABLE, help="table in the sprint database to read")
    parser.add_argument("--limit", type=int, default=None, help="only read the first N rows (testing)")
    parser.add_argument("--pressure", action="store_true",
                        help="rate on the -Pressure variants of the time-corrected columns")
    args = parser.parse_args()
    target_db = args.target_db or (PRESSURE_TARGET_DB if args.pressure else DEFAULT_TARGET_DB)
    build(args.option, target_db=target_db, source_table=args.source_table, limit=args.limit, pressure=args.pressure)


if __name__ == "__main__":
    main()
