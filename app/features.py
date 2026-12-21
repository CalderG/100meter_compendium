"""Derived ranking columns for rankingData_static_reranked.parquet, built in SQL.

Row-level columns are PostgreSQL GENERATED ALWAYS AS ... STORED columns. Columns that
depend on an athlete's other races (bests, previous race, moving averages, rates)
cannot be generated columns, because PostgreSQL only allows same-row expressions
there, so they are plain columns kept current by statement-level triggers that
recompute every row of each affected athlete.

Race order within an athlete follows what the reference data (rankingData_v14)
was built with, which differs by column group:
  * previous-race columns and rolling averages: date, then round
    (heat < quarterfinal < semifinal < final), then import order
  * bests and sub-10 rates: date, then import order
Bests only count wind-legal marks (wind <= 2.0 m/s), except the Corrected
variants, which are already wind-adjusted.

Home and away: a race is at home when its venueCountry equals the row's country (the
athlete's country), and away when they differ; with either missing it is neither.

The _Finals columns are their namesakes counting finals only (the round letter in pos is f, which
is every Round starting "Final", so "Final 2" too): every row gets them, a heat included, from the
athlete's finals up to it.
"""
from psycopg import sql

# Files whose table gets the derived columns.
SOURCE_FILES = {"rankingData_static_reranked.parquet", "rankingData_static_reranked_wikiRounds.parquet"}

# dateOfBirth is m/d/yyyy, with a few yyyy-mm-dd values.
_DOB_YEAR = """CASE
    WHEN "dateOfBirth" ~ '^\\d{4}-\\d{1,2}-\\d{1,2}$' THEN split_part("dateOfBirth", '-', 1)::integer
    WHEN "dateOfBirth" ~ '^\\d{1,2}/\\d{1,2}/\\d{4}$' THEN split_part("dateOfBirth", '/', 3)::integer
END"""
_DOB_DATE = """CASE
    WHEN "dateOfBirth" ~ '^\\d{4}-\\d{1,2}-\\d{1,2}$' THEN make_date(split_part("dateOfBirth", '-', 1)::integer,
        split_part("dateOfBirth", '-', 2)::integer, split_part("dateOfBirth", '-', 3)::integer)
    WHEN "dateOfBirth" ~ '^\\d{1,2}/\\d{1,2}/\\d{4}$' THEN make_date(split_part("dateOfBirth", '/', 3)::integer,
        split_part("dateOfBirth", '/', 1)::integer, split_part("dateOfBirth", '/', 2)::integer)
END"""
_ISO_DATE_OK = """"date" ~ '^\\d{4}-\\d{1,2}-\\d{1,2}$'"""
_RESULT_DATE = """CASE WHEN "date" ~ '^\\d{4}-\\d{1,2}-\\d{1,2}$' THEN make_date(split_part("date", '-', 1)::integer,
    split_part("date", '-', 2)::integer, split_part("date", '-', 3)::integer) END"""
# Jonas Mureika's wind and altitude correction (sprintFeatureBuilding.time_correction).
_TIME_CORRECTED = """result * (1.027 - 0.027 * exp(-0.000125 * altitude) * power(1 - (wind * result) / 100, 2))"""
# The weather columns (temp_humidity.py): plain columns, added here too when a table doesn't have them
# yet, so the pressure correction below can be generated from them (they're NULL until filled).
WEATHER_COLUMNS = ("Temp", "Humidity", "SurfacePressureKPA")
# The same correction with altitude replaced by final_pressure / 0.0143, where
#   final_pressure = SurfacePressureKPA / (287.05 * Temp) + rho_v / (461.5 * Temp)
#   rho_v = 10^((7.5 * Temp) / (237.7 + Temp)) * (Humidity / 100)
# with each column as stored (Temp in °C, Humidity in %, SurfacePressureKPA in kPa). Where that's
# undefined (Temp 0 °C, or no weather) the fraction is taken as 0, so the correction is the wind's alone.
_PRESSURE_FRACTION = """coalesce((
    "SurfacePressureKPA" / (287.05 * nullif("Temp", 0))
    + power(10, (7.5 * "Temp") / (237.7 + "Temp")) * ("Humidity" / 100) / (461.5 * nullif("Temp", 0))
) / 0.0143, 0)"""
_TIME_CORRECTED_PRESSURE = (
    f"""result * (1.027 - 0.027 * exp(-0.000125 * {_PRESSURE_FRACTION}) * power(1 - (wind * result) / 100, 2))""")

# name -> (type, expression). Generated columns may not reference each other, so
# expressions are written out in full.
GENERATED = {
    "yearOfBirth": ("BIGINT", _DOB_YEAR),
    "time-corrected": ("DOUBLE PRECISION", _TIME_CORRECTED),
    "TimeCorrected-Pressure": ("DOUBLE PRECISION", _TIME_CORRECTED_PRESSURE),
    "yearOfResult": ("BIGINT", f"""CASE WHEN {_ISO_DATE_OK} THEN split_part("date", '-', 1)::integer END"""),
    "monthOfResult": ("BIGINT", f"""CASE WHEN {_ISO_DATE_OK} THEN split_part("date", '-', 2)::integer END"""),
    "dayOfResult": ("BIGINT", f"""CASE WHEN {_ISO_DATE_OK} THEN split_part("date", '-', 3)::integer END"""),
    "ageDuringResult": ("DOUBLE PRECISION", f"(({_RESULT_DATE}) - ({_DOB_DATE}))::double precision / 365"),
    "is_sub10_windlegal": ("BIGINT", "CASE WHEN result < 10 AND wind <= 2.0 THEN 1 ELSE 0 END"),
    "is_sub10_time_corrected": ("BIGINT", f"CASE WHEN ({_TIME_CORRECTED}) < 10 THEN 1 ELSE 0 END"),
}

# name -> (type, expression over the `src` CTE in refresh_function_sql).
# `career`/`season` windows order by date then import order; the `_round` variants
# put round order before import order. `season` windows restart each calendar year.
# Expressions in DERIVED_FROM_HISTORY run in a second pass over these results.
HISTORY = {
    "PersonalBest": ("DOUBLE PRECISION", "min(result) FILTER (WHERE wind <= 2.0) OVER (career ROWS UNBOUNDED PRECEDING)"),
    "SeasonBest": ("DOUBLE PRECISION", "min(result) FILTER (WHERE wind <= 2.0) OVER (season ROWS UNBOUNDED PRECEDING)"),
    "PersonalBest_Corrected": ("DOUBLE PRECISION", "min(tc) OVER (career ROWS UNBOUNDED PRECEDING)"),
    "SeasonBest_Corrected": ("DOUBLE PRECISION", "min(tc) OVER (season ROWS UNBOUNDED PRECEDING)"),
    "PreviousPlacement": ("DOUBLE PRECISION", "lag(place) OVER career_round"),
    "PreviousResult": ("DOUBLE PRECISION", "lag(result) OVER career_round"),
    "PreviousTime-Corrected": ("DOUBLE PRECISION", "lag(tc) OVER career_round"),
    # Days since the athlete's previous race in the same season (0 for another race that day); NULL
    # for the season's first race.
    "LastRaceDays": ("BIGINT", "race_day - lag(race_day) OVER season_round"),
    "PerformanceMovingAverage": (
        "DOUBLE PRECISION", "avg(result) OVER (season_round ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING)"),
    "PerformanceMovingAverage_Time-Corrected": (
        "DOUBLE PRECISION", "avg(tc) OVER (season_round ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING)"),
    # The cumulative versions: the mean over every earlier race of the season (not just the last 3),
    # restarting each season as the moving averages do; NULL for the season's first race.
    "PerformanceCumulativeAverage": (
        "DOUBLE PRECISION", "avg(result) OVER (season_round ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)"),
    "PerformanceCumulativeAverage_Time-Corrected": (
        "DOUBLE PRECISION", "avg(tc) OVER (season_round ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)"),
    # The mean place (the first number in pos) of the season's earlier races.
    "PlacementCumulativeAverage": (
        "DOUBLE PRECISION", "avg(place) OVER (season_round ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)"),
    # The -Pressure variants: as their namesakes, from TimeCorrected-Pressure instead of time-corrected.
    "PersonalBest_Corrected-Pressure": ("DOUBLE PRECISION", "min(tcp) OVER (career ROWS UNBOUNDED PRECEDING)"),
    "SeasonBest_Corrected-Pressure": ("DOUBLE PRECISION", "min(tcp) OVER (season ROWS UNBOUNDED PRECEDING)"),
    "PreviousTime-Corrected-Pressure": ("DOUBLE PRECISION", "lag(tcp) OVER career_round"),
    "PerformanceMovingAverage_Time-Corrected-Pressure": (
        "DOUBLE PRECISION", "avg(tcp) OVER (season_round ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING)"),
    "PerformanceCumulativeAverage_Time-Corrected-Pressure": (
        "DOUBLE PRECISION", "avg(tcp) OVER (season_round ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)"),
    "Sub10Rate-Regular": ("DOUBLE PRECISION", "avg(s10::double precision) OVER (career ROWS UNBOUNDED PRECEDING)"),
    "Sub10Rate-Time-Corrected": (
        "DOUBLE PRECISION", "avg(s10c::double precision) OVER (career ROWS UNBOUNDED PRECEDING)"),
    "Sub10Rate-Time-Corrected-Seasonal": (
        "DOUBLE PRECISION", "avg(s10c::double precision) OVER (season ROWS UNBOUNDED PRECEDING)"),
    "Sub10Rate-Regular-Seasonal": (
        "DOUBLE PRECISION", "avg(s10::double precision) OVER (season ROWS UNBOUNDED PRECEDING)"),
}

# rankingData_v17's definition: with rows sorted by athlete, date, then file order,
#   rankingData.groupby("athleteId")["PreviousPlacement"].rolling(WINDOW, min_periods=1).mean()
# with WINDOW = 3, i.e. the mean of PreviousPlacement over the current race and the
# athlete's two races before it, across dates. avg() skips NULLs and returns NULL when
# all are NULL, like rolling(min_periods=1).mean().
PLACEMENT_WINDOW = 3

# Working columns of the first pass that are not stored: the places of the athlete's home and
# away races so far in the season (the `season` window, as SeasonBest), for the medians below.
# PostgreSQL has no median window function (percentile_cont is not one), so the places are
# collected and their median taken in the second pass. The finals' are collected too: a window's
# frame counts races, so "the last 3 finals" can't be a frame, and they're cut down afterwards.
_EARLIER = "ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING"
HISTORY_WORK = {
    "_home_places": "array_agg(place) FILTER (WHERE home) OVER (season ROWS UNBOUNDED PRECEDING)",
    "_away_places": "array_agg(place) FILTER (WHERE NOT home) OVER (season ROWS UNBOUNDED PRECEDING)",
    "_final_results": f"array_agg(result) FILTER (WHERE round_rank = 3) OVER (season_round {_EARLIER})",
    "_final_tcs": f"array_agg(tc) FILTER (WHERE round_rank = 3) OVER (season_round {_EARLIER})",
    "_final_tcps": f"array_agg(tcp) FILTER (WHERE round_rank = 3) OVER (season_round {_EARLIER})",
    "_final_places": f"array_agg(place) FILTER (WHERE round_rank = 3) OVER (season_round {_EARLIER})",
    "_home_final_places": "array_agg(place) FILTER (WHERE home AND round_rank = 3) OVER (season ROWS UNBOUNDED PRECEDING)",
    "_away_final_places": "array_agg(place) FILTER (WHERE NOT home AND round_rank = 3) OVER (season ROWS UNBOUNDED PRECEDING)",
}


def _median(places):
    """The median of an array of places: the middle one, or the mean of the middle two; NULL when empty."""
    return f"(SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY p) FROM unnest({places}) AS p)"


def _last_three_mean(values):
    """The mean of an array's last 3 values, skipping NULLs as avg() does; NULL when there are none."""
    return f"(SELECT avg(v) FROM unnest({values}[greatest(cardinality({values}) - 2, 1):]) AS v)"


def _mean(values):
    """The mean of all of an array's values, skipping NULLs; NULL when there are none."""
    return f"(SELECT avg(v) FROM unnest({values}) AS v)"


DERIVED_FROM_HISTORY = {
    "PlacementAverage": (
        "DOUBLE PRECISION",
        f'''avg("PreviousPlacement") OVER (PARTITION BY "athleteId" ORDER BY "date", row_key
            ROWS {PLACEMENT_WINDOW - 1} PRECEDING)'''),
    # The median place (the first number in pos) of the athlete's races so far this season, up to
    # and including this one, away from home or at home; NULL until there is one.
    "AwayMedianPlacement": ("DOUBLE PRECISION", _median("_away_places")),
    "HomeMedianPlacement": ("DOUBLE PRECISION", _median("_home_places")),
    # As PerformanceMovingAverage: the athlete's last 3 finals before this race, restarting each season.
    "PerformanceMovingAverage_Finals": ("DOUBLE PRECISION", _last_three_mean("_final_results")),
    "PerformanceMovingAverage_Finals_Time-Corrected": ("DOUBLE PRECISION", _last_three_mean("_final_tcs")),
    "PerformanceMovingAverage_Finals_Time-Corrected-Pressure": ("DOUBLE PRECISION", _last_three_mean("_final_tcps")),
    # The places of the athlete's last 3 finals before this race, restarting each season.
    "PlacementAverage_Finals": ("DOUBLE PRECISION", _last_three_mean("_final_places")),
    # The cumulative versions: every earlier final of the season, not just the last 3.
    "PerformanceCumulativeAverage_Finals": ("DOUBLE PRECISION", _mean("_final_results")),
    "PerformanceCumulativeAverage_Finals_Time-Corrected": ("DOUBLE PRECISION", _mean("_final_tcs")),
    "PlacementCumulativeAverage_Finals": ("DOUBLE PRECISION", _mean("_final_places")),
    # As the medians above: so far this season, up to and including this race if it's a final.
    "AwayMedianPlacement_Finals": ("DOUBLE PRECISION", _median("_away_final_places")),
    "HomeMedianPlacement_Finals": ("DOUBLE PRECISION", _median("_home_final_places")),
}

# The championship history columns (model_results.champs_inputs()): plain columns filled by
# champs_columns.py, not here. An athlete's overall finish at a championship depends on how far the
# other athletes there went, so they can't be kept current per athlete by the triggers below; run
# champs_columns.py again after the table changes. Listed as derived so the loader and the parquet
# export treat them as such.
CHAMPS_COLUMNS = ["AvgAllChampsTime", "AvgChampsTime", "AvgAllChampsPlacement", "AvgChampsPlacement",
                  "AvgChampsRoundsPlacement", "AvgChampsRoundsTime",
                  "AvgAllChampsTime_Time-Corrected", "AvgChampsTime_Time-Corrected",
                  "AvgChampsRoundsTime_Time-Corrected"]
# PeakingAbility (model_results.peaking_finals()): one per way of setting the time a final is measured
# against, each raw and time-corrected.
PEAKING_VARIANTS = ("", "_Top3", "_Form", "_Median", "_Z", "_Percentile", "_Progression")
PEAKING_COLUMNS = [f"PeakingAbility{v}{c}" for v in PEAKING_VARIANTS for c in ("", "_Time-Corrected")]
CHAMPS_COLUMNS += PEAKING_COLUMNS

COMPUTED_COLUMNS = [*GENERATED, *HISTORY, *DERIVED_FROM_HISTORY, *CHAMPS_COLUMNS]


def _q(name):
    return '"' + name.replace('"', '""') + '"'


def refresh_function_sql(table, pk):
    t, fn = _q(table), _q(f"{table}_refresh_features")
    cols = [*HISTORY, *DERIVED_FROM_HISTORY]
    return f"""
CREATE OR REPLACE FUNCTION {fn}(athlete_ids bigint[]) RETURNS void LANGUAGE sql AS $fn$
WITH src AS (
    SELECT {_q(pk)} AS row_key, "athleteId", "date", "yearOfResult", result, wind,
           {_RESULT_DATE} AS race_day,
           "time-corrected" AS tc, "TimeCorrected-Pressure" AS tcp, is_sub10_windlegal AS s10, is_sub10_time_corrected AS s10c,
           -- at home: NULL (neither) when either country is missing
           "venueCountry" = country AS home,
           -- pos_extraction: first run of digits anywhere in pos, else NULL
           substring(pos FROM '\\d+')::double precision AS place,
           -- ROUND_ORDER applied to the round letter in pos (e.g. the "h" in "3h12"); unknown -> 9
           CASE lower(substring(pos FROM '\\d+([a-zA-Z])'))
                WHEN 'h' THEN 0 WHEN 'q' THEN 1 WHEN 's' THEN 2 WHEN 'f' THEN 3 ELSE 9 END AS round_rank
    FROM {t}
    WHERE athlete_ids IS NULL OR "athleteId" = ANY (athlete_ids)
), h AS (
    SELECT row_key, "athleteId", "date", {", ".join(f"{expr} AS {_q(name)}" for name, (_, expr) in HISTORY.items())},
           {", ".join(f"{expr} AS {name}" for name, expr in HISTORY_WORK.items())}
    FROM src
    WINDOW career AS (PARTITION BY "athleteId" ORDER BY "date", row_key),
           season AS (PARTITION BY "athleteId", "yearOfResult" ORDER BY "date", row_key),
           career_round AS (PARTITION BY "athleteId" ORDER BY "date", round_rank, row_key),
           season_round AS (PARTITION BY "athleteId", "yearOfResult" ORDER BY "date", round_rank, row_key)
), f AS (
    SELECT h.*, {", ".join(f"{expr} AS {_q(name)}" for name, (_, expr) in DERIVED_FROM_HISTORY.items())}
    FROM h
)
UPDATE {t} AS t SET {", ".join(f"{_q(c)} = f.{_q(c)}" for c in cols)}
FROM f
WHERE t.{_q(pk)} = f.row_key
  AND ({", ".join(f"t.{_q(c)}" for c in cols)}) IS DISTINCT FROM ({", ".join(f"f.{_q(c)}" for c in cols)});
$fn$"""


def trigger_sql(table):
    t = _q(table)
    fn, trg = _q(f"{table}_refresh_features"), _q(f"{table}_features_trigger")
    return [
        f"""
CREATE OR REPLACE FUNCTION {trg}() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE ids bigint[];
BEGIN
    -- The refresh itself updates the table; don't react to our own writes.
    IF pg_trigger_depth() > 1 THEN RETURN NULL; END IF;
    IF TG_OP = 'INSERT' THEN
        SELECT array_agg(DISTINCT "athleteId") INTO ids FROM new_rows;
    ELSIF TG_OP = 'DELETE' THEN
        SELECT array_agg(DISTINCT "athleteId") INTO ids FROM old_rows;
    ELSE
        SELECT array_agg(DISTINCT a) INTO ids
        FROM (SELECT "athleteId" AS a FROM new_rows UNION SELECT "athleteId" FROM old_rows) changed;
    END IF;
    IF ids IS NOT NULL THEN PERFORM {fn}(ids); END IF;
    RETURN NULL;
END
$fn$""",
        f"""CREATE TRIGGER {_q(table + "_features_ins")} AFTER INSERT ON {t}
            REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION {trg}()""",
        f"""CREATE TRIGGER {_q(table + "_features_upd")} AFTER UPDATE ON {t}
            REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION {trg}()""",
        f"""CREATE TRIGGER {_q(table + "_features_del")} AFTER DELETE ON {t}
            REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION {trg}()""",
    ]


def apply(conn, table, pk):
    """Add the derived columns to a freshly loaded table and fill them."""
    _ensure_weather(conn, table)
    for name, (pg_type, expr) in GENERATED.items():
        conn.execute(f"ALTER TABLE {_q(table)} ADD COLUMN {_q(name)} {pg_type} GENERATED ALWAYS AS ({expr}) STORED")
    for name, (pg_type, _) in {**HISTORY, **DERIVED_FROM_HISTORY}.items():
        conn.execute(f"ALTER TABLE {_q(table)} ADD COLUMN {_q(name)} {pg_type}")
    conn.execute(f'CREATE INDEX ON {_q(table)} ("athleteId")')
    conn.execute(refresh_function_sql(table, pk))
    conn.execute(sql.SQL("SELECT {}(NULL)").format(sql.Identifier(f"{table}_refresh_features")))
    for statement in trigger_sql(table):
        conn.execute(statement)


def _ensure_weather(conn, table):
    """The weather columns the pressure correction is generated from, empty when the table lacks them."""
    for name in WEATHER_COLUMNS:
        conn.execute(f"ALTER TABLE {_q(table)} ADD COLUMN IF NOT EXISTS {_q(name)} DOUBLE PRECISION")


def upgrade(conn, table, pk):
    """For a table loaded before some derived columns existed: add the missing ones, replace the
    refresh function with the current one and fill every row. Returns the columns added (none when
    the table is up to date, and then nothing is changed)."""
    have = {r[0] for r in conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s",
        (table,)).fetchall()}
    generated = {name: spec for name, spec in GENERATED.items() if name not in have}
    missing = {name: pg_type for name, (pg_type, _) in {**HISTORY, **DERIVED_FROM_HISTORY}.items() if name not in have}
    if not missing and not generated:
        return []
    _ensure_weather(conn, table)
    for name, (pg_type, expr) in generated.items():
        conn.execute(f"ALTER TABLE {_q(table)} ADD COLUMN {_q(name)} {pg_type} GENERATED ALWAYS AS ({expr}) STORED")
    for name, pg_type in missing.items():
        conn.execute(f"ALTER TABLE {_q(table)} ADD COLUMN {_q(name)} {pg_type}")
    conn.execute(refresh_function_sql(table, pk))
    # The fill is one UPDATE of the whole table; the update trigger would only refresh it all again.
    update_trigger = _q(table + "_features_upd")
    conn.execute(f"ALTER TABLE {_q(table)} DISABLE TRIGGER {update_trigger}")
    conn.execute(sql.SQL("SELECT {}(NULL)").format(sql.Identifier(f"{table}_refresh_features")))
    conn.execute(f"ALTER TABLE {_q(table)} ENABLE TRIGGER {update_trigger}")
    return [*generated, *missing]
