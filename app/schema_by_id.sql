-- Glicko rating system schema (PostgreSQL), for the glicko_rankings database.
--
-- `results` is a snapshot of the race data read from the sprint database's
-- rankingdata_static_reranked table each time dbBuilder.py runs.
-- `athlete_ratings` holds each athlete's current (most recent) rating/RD,
-- keyed on athleteId so that two people sharing a name stay separate. The
-- name column is carried for display only.
-- `rating_history` is an audit log of every rating update, one row per
-- athlete per race, so ratings over time can be reconstructed.
--
-- Ported from the SQLite schema: REAL -> DOUBLE PRECISION (PostgreSQL's REAL is
-- only 4 bytes), and explicit identity keys replace SQLite's rowid/AUTOINCREMENT.
-- Identifiers are unquoted, so PostgreSQL stores them in lower case
-- (SeasonBest_Corrected -> seasonbest_corrected); unquoted queries still match.

CREATE TABLE IF NOT EXISTS results (
    id                      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,  -- was SQLite's rowid
    source_row_id           BIGINT,             -- rankingdata_static_reranked._row_id
    result                  DOUBLE PRECISION,
    country                 TEXT,
    pos                     TEXT,
    venue                   TEXT    NOT NULL,
    venueCountry            TEXT,
    date                    TEXT    NOT NULL,   -- ISO 'YYYY-MM-DD'
    competitionId           TEXT,
    athleteId               TEXT,
    name                    TEXT    NOT NULL,
    dateOfBirth             TEXT,
    yearOfBirth             INTEGER,
    wind                    DOUBLE PRECISION,
    competition             TEXT,
    height                  DOUBLE PRECISION,
    weight                  DOUBLE PRECISION,
    altitude                DOUBLE PRECISION,
    time_corrected          DOUBLE PRECISION NOT NULL,
    PersonalBest            DOUBLE PRECISION,
    yearOfResult            INTEGER,
    SeasonBest              DOUBLE PRECISION,
    ageDuringResult         DOUBLE PRECISION,
    monthOfResult           INTEGER,
    PersonalBest_Corrected  DOUBLE PRECISION NOT NULL,
    SeasonBest_Corrected    DOUBLE PRECISION NOT NULL,
    dayOfResult             INTEGER,
    Round                   TEXT    NOT NULL,
    -- recent-form columns; NULL on an athlete's first race, and the moving
    -- average is also NULL on each season's first race.
    PreviousPlacement                       DOUBLE PRECISION,
    PreviousTime_Corrected                  DOUBLE PRECISION,
    PerformanceMovingAverage_Time_Corrected DOUBLE PRECISION,
    PlacementAverage                        DOUBLE PRECISION,
    -- performances at least this fast inside the trailing window (novelty.py)
    prior_faster_count                      INTEGER,
    -- performances of any speed preceding this race, for the novelty ramp
    prior_total_count                       INTEGER,
    -- performances of any speed live in the trailing window, the era-quantile
    -- denominator
    prior_window_count                      INTEGER
);

-- Every race is uniquely identified by (venue, date, Round); this index
-- makes grouping/fetching one race's field fast.
CREATE INDEX IF NOT EXISTS idx_results_race ON results(venue, date, Round);
CREATE INDEX IF NOT EXISTS idx_results_athlete ON results(athleteId);

CREATE TABLE IF NOT EXISTS athlete_ratings (
    athlete_id      TEXT PRIMARY KEY,
    name            TEXT,               -- display only; NOT the identity
    rating          DOUBLE PRECISION NOT NULL DEFAULT 1000.0,
    rd              DOUBLE PRECISION NOT NULL DEFAULT 350.0,
    last_race_date  TEXT
);

CREATE TABLE IF NOT EXISTS rating_history (
    id                      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    athlete_id              TEXT    NOT NULL,
    name                    TEXT,
    venue                   TEXT    NOT NULL,
    date                    TEXT    NOT NULL,
    round                   TEXT    NOT NULL,
    time_corrected          DOUBLE PRECISION,
    opponent_count          INTEGER,
    opponent_quality_weight DOUBLE PRECISION,   -- this athlete's own weight when acting as an opponent
    self_consistency_weight DOUBLE PRECISION,   -- this athlete's dampener for this specific result
    placement_surprise_multiplier DOUBLE PRECISION, -- option 3 delta multiplier (1.0 when disabled)
    novelty_multiplier      DOUBLE PRECISION,   -- precedence discount (1.0 when disabled)
    rating_before           DOUBLE PRECISION,
    rd_before               DOUBLE PRECISION,
    rating_after            DOUBLE PRECISION,
    rd_after                DOUBLE PRECISION
);

CREATE INDEX IF NOT EXISTS idx_history_athlete ON rating_history(athlete_id);
CREATE INDEX IF NOT EXISTS idx_history_race ON rating_history(venue, date, round);
