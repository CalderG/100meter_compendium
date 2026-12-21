"""The championship history columns in rankingdata (features.CHAMPS_COLUMNS), from
model_results.champs_inputs(): an athlete's mean time and place at their earlier championships.

    AvgAllChampsTime, AvgAllChampsPlacement   their NC, OG, WC and OT finals' mean time and place (pos)
    AvgChampsTime, AvgChampsPlacement         the same, OG and WC finals only
    AvgChampsRoundsPlacement                  their mean overall finish at OG and WC, from the furthest
                                              round reached (after everyone who went further, then by
                                              time among those out in the same round)
    AvgChampsRoundsTime                       their mean time in the furthest round reached, NC/OG/WC/OT
    ..._Time-Corrected                        the three time averages from the time-corrected values
    PeakingAbility...(_Time-Corrected)        their furthest major final each year against their season
                                              going in (season best, top 3, form, median, z-score,
                                              percentile, previous round), a weighted mean with recent
                                              years weighted most (model_results.py has the formulas)

Each row's values count only championships before the race, so the stored columns leave the race
out. Rows without a result or athleteId get NULL.

These are plain columns, not kept current by features.py's triggers (an overall finish depends on the
other athletes at the championship), so run this again after rankingdata changes or is reloaded:

    docker compose --profile models build models
    docker compose run --rm models app.champs_columns
"""
import io
import logging
import os

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from . import model_results as mr
from .features import CHAMPS_COLUMNS

log = logging.getLogger("champs_columns")


def apply(conn, glicko_conn):
    t = sql.Identifier(mr.TABLE)
    df = mr.load(conn, glicko_conn)
    values = mr.champs_inputs(df)
    log.info("Worked out %s for %d rows", ", ".join(CHAMPS_COLUMNS), len(values))

    cols = sql.SQL(", ").join(sql.Identifier(c) for c in CHAMPS_COLUMNS)
    conn.execute(sql.SQL("ALTER TABLE {} {}").format(t, sql.SQL(", ").join(
        sql.SQL("ADD COLUMN IF NOT EXISTS {} DOUBLE PRECISION").format(sql.Identifier(c)) for c in CHAMPS_COLUMNS)))
    conn.execute(sql.SQL("CREATE TEMP TABLE _champs (_row_id bigint PRIMARY KEY, {}) ON COMMIT DROP").format(
        sql.SQL(", ").join(sql.SQL("{} double precision").format(sql.Identifier(c)) for c in CHAMPS_COLUMNS)))
    out = values.assign(_row_id=df["_row_id"])[["_row_id", *CHAMPS_COLUMNS]]
    buf = io.StringIO()
    out.to_csv(buf, index=False, header=False, na_rep="", float_format="%.6f")
    with conn.cursor().copy(sql.SQL("COPY _champs (_row_id, {}) FROM STDIN WITH (FORMAT csv)").format(cols)) as copy:
        copy.write(buf.getvalue())

    # As temp_humidity.apply: this UPDATE touches most rows, and features.py's update trigger would
    # refresh every athlete's history columns again for nothing.
    trigger = f"{mr.TABLE}_features_upd"
    has_trigger = conn.execute("SELECT 1 FROM pg_trigger WHERE tgname = %s", (trigger,)).fetchone()
    if has_trigger:
        conn.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER {}").format(t, sql.Identifier(trigger)))
    new = sql.SQL(", ").join(sql.SQL("s.{}").format(sql.Identifier(c)) for c in CHAMPS_COLUMNS)
    old = sql.SQL(", ").join(sql.SQL("x.{}").format(sql.Identifier(c)) for c in CHAMPS_COLUMNS)
    changed = conn.execute(sql.SQL("""
        WITH s AS (SELECT x._row_id, {names} FROM {t} x LEFT JOIN _champs c USING (_row_id))
        UPDATE {t} x SET ({cols}) = ({new}) FROM s
        WHERE x._row_id = s._row_id AND ({old}) IS DISTINCT FROM ({new})""").format(
        t=t, cols=cols, new=new, old=old,
        names=sql.SQL(", ").join(sql.SQL("c.{}").format(sql.Identifier(c)) for c in CHAMPS_COLUMNS))).rowcount
    if has_trigger:
        conn.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER {}").format(t, sql.Identifier(trigger)))

    # Listed with the table's derived columns, so the site and the parquet export treat them as such.
    conn.execute("""UPDATE _datasets SET computed_columns = ARRAY(
                        SELECT DISTINCT unnest(computed_columns || %s::text[]))
                    WHERE table_name = %s""", (CHAMPS_COLUMNS, mr.TABLE))
    counts = conn.execute(sql.SQL("SELECT count(*), {} FROM {}").format(
        sql.SQL(", ").join(sql.SQL("count({})").format(sql.Identifier(c)) for c in CHAMPS_COLUMNS), t)).fetchone()
    conn.commit()
    log.info("Updated %d rows", changed)
    for name, n in zip(CHAMPS_COLUMNS, counts[1:]):
        log.info("  %-26s %7d of %d rows (%.1f%%)", name, n, counts[0], 100 * n / counts[0])


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    url = os.environ.get("DATABASE_URL", "postgresql://sprint:sprint@localhost:5432/sprint")
    with psycopg.connect(url) as conn, psycopg.connect(make_conninfo(url, dbname=mr.GLICKO_DB)) as glicko_conn:
        apply(conn, glicko_conn)


if __name__ == "__main__":
    main()
