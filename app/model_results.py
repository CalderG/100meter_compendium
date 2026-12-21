"""Predicting the finishing order of 100m races with XGBoost, CatBoost and LightGBM.

A race is the athletes in rankingdata with the same venue, date and
Round. Races with a single athlete are left out, since there is no order to predict. Each algorithm
is trained two ways:

  1. Regression: predict each athlete's time (result), then order the race by the predicted times.
     Scored by the root mean squared error (RMSE) of the predicted times, and by the places that
     ordering gives.
  2. Learning to rank: score the athletes of a race so that a better finisher scores higher
     (XGBoost rank:pairwise, LightGBM lambdarank, CatBoost YetiRank), then order the race by score.

The models train on the races from 1980 on (TRAIN_START); the races before still count toward
later races' features, such as personal bests.

Both are scored on placement accuracy: the share of athletes whose predicted place in their race
(1st, 2nd, 3rd, ...) is their actual place, i.e. correct predictions out of all predictions.
Winning and making the podium (top 3) are also scored as yes/no predictions: precision, recall,
F1 and ROC-AUC (within races) for the predicted winner and predicted top 3.

Feature importance for the placements is measured two ways:
  * permutation importance: how much placement accuracy drops when one feature's values are
    shuffled among the test athletes (sklearn.inspection.permutation_importance);
  * split gain (information gain): how much each feature's splits improved the model's loss while
    training. Gradient-boosted trees split on the gain in their loss, not on a Gini index as a
    classification tree does, so gain is the boosting equivalent.
SHAP values (shap.TreeExplainer) explain the regression models' predicted times.

The Bradley-Terry and Plackett-Luce models (bradley_results.py, plackett_results.py) use the data,
features and scoring here.

Two feature sets are run:
  * "Before the race": every feature is worked out from the athlete's earlier races only. Several of
    the stored columns (PersonalBest, SeasonBest and their corrected versions, time-corrected, the
    seasonal sub-10 rates and the home and away medians) include the race being predicted, so these
    are rebuilt from the base columns without it. GlickoRating is the athlete's rating_after from
    their previous race, the rating they took into this one.
  * "As stored": the columns as they are in the table, and GlickoRating as the race's own
    rating_after, so the models can read part of the answer off them (time-corrected is the race's
    own time, adjusted for wind and altitude, and rating_after already counts the race's outcome).
The race's conditions are the same in both: its wind, its round (RoundStage), the athlete's age
on the day (ageDuringResult) and the venue's altitude.

The results go to the _model_results table, which the site's Model Results page reads.

Version 2 (--variant v2) adds the finals-only features (FINALS_FEATURES: the moving averages,
placement average and home and away median placements of the athlete's finals), before the race's
conditions. The stored home and away finals medians count the race itself when it's a final, so for
"before the race" they're rebuilt from the season's earlier finals (before_the_finals()). It's saved to
_model_v2_results, the page's "Gradient boosted v2" tab.

Run with:  docker compose run --rm models [app.model_results --variant v2]
     or:   python -m app.model_results [--sample 0.1] [--no-save] [--variant v1|v2]
"""
import argparse
import bisect
import json
import math
import os
import time
from datetime import datetime, timezone

import catboost
import lightgbm
import numpy as np
import pandas as pd
import psycopg
import shap
import sklearn
import xgboost
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from sklearn.inspection import permutation_importance
from sklearn.metrics import mean_absolute_error, mean_squared_error

from .features import CHAMPS_COLUMNS, PEAKING_COLUMNS, PEAKING_VARIANTS

TABLE = "rankingdata"

# The athlete features each model takes in, in this order. PreviousResult (the previous race's raw
# time) is left out. The last four are the race's conditions: its wind (m/s), its round as a stage
# (RoundStage: heat 0, quarterfinal 1, semifinal 2, final 3, from the Round column, e.g. "Heat 3"),
# the athlete's age that day and the venue's altitude (m). A race is a venue, date and Round, so
# RoundStage and altitude are the same for everyone in it, and wind nearly always is.
FEATURES = [
    "PersonalBest", "SeasonBest", "PersonalBest_Corrected", "SeasonBest_Corrected", "time-corrected",
    "PreviousPlacement", "PerformanceMovingAverage", "PerformanceMovingAverage_Time-Corrected",
    "Sub10Rate-Time-Corrected-Seasonal", "Sub10Rate-Regular-Seasonal", "PlacementAverage",
    "AwayMedianPlacement", "HomeMedianPlacement", "LastRaceDays", "GlickoRating",
    "wind", "RoundStage", "ageDuringResult", "altitude",
]
# The Bradley-Terry and Plackett-Luce models' features: the same, with PreviousResult after
# PreviousPlacement. Loaded and worked out before the race here for them.
BT_FEATURES = [*FEATURES[:6], "PreviousResult", *FEATURES[6:]]
# The features read straight from the race table. GlickoRating comes from rating_after in the
# glicko_rankings database (dbBuilder.py), RoundStage is worked out from Round, and wind is loaded
# with the base columns.
TABLE_FEATURES = [f for f in BT_FEATURES if f not in ("GlickoRating", "RoundStage", "wind")]
GLICKO_DB = os.environ.get("GLICKO_DB", "glicko_rankings")
# Version 2 (--variant v2) adds the finals-only features (features.py): the moving averages, placement
# average and home and away median placements of the athlete's finals. The medians count the race
# itself when it's a final, so before_the_finals() rebuilds them for "before the race"; the rest only
# use earlier finals and are kept as stored. Each version is saved to its own table.
FINALS_FEATURES = ["PerformanceMovingAverage_Finals", "PerformanceMovingAverage_Finals_Time-Corrected",
                   "PlacementAverage_Finals", "AwayMedianPlacement_Finals", "HomeMedianPlacement_Finals"]
# The cumulative performance and placement averages (features.py): the mean time (time-corrected time,
# place) of every earlier race of the season, and of every earlier final, restarting each season. They
# use earlier races only, so they're kept as stored for "before the race". Added to the Bradley-Terry,
# Plackett-Luce and ridge models by bradley_results.py's cumulative variants, and to LightGBM v3 by
# lightgbm_v3.py --cumulative.
CUMULATIVE_FEATURES = ["PerformanceCumulativeAverage", "PerformanceCumulativeAverage_Time-Corrected",
                       "PlacementCumulativeAverage", "PerformanceCumulativeAverage_Finals",
                       "PlacementCumulativeAverage_Finals"]
VARIANTS = {"v1": {"table": "_model_results", "extra": []},
            "v2": {"table": "_model_v2_results", "extra": FINALS_FEATURES}}
# Version 3 of the Bradley-Terry, Plackett-Luce and ridge models (bradley_results.py --variant v3) and
# LightGBM v3 (lightgbm_v3.py) add the Bayesian model's inputs from the athlete's earlier races
# (history(), v3_inputs()): slow races, consistency, home, and coasting so far, alone and times how
# early the round is. RoundStage itself is already among the race's conditions.
V3_FEATURES = ["SlowRaces", "Consistency", "Home", "CoastHistory", "CoastHistory_Round"]
# Interactions between features for lightgbm_v3.py --interactions: each the product of the two, from the
# feature set's own values (so "before the race" ones are worked out from earlier races only).
INTERACTIONS = [("PerformanceMovingAverage_Time-Corrected", "LastRaceDays"),
                ("SeasonBest_Corrected", "LastRaceDays"),
                ("GlickoRating", "RoundStage"),
                ("PerformanceMovingAverage_Time-Corrected", "ageDuringResult")]
INTERACTION_FEATURES = [f"{a}*{b}" for a, b in INTERACTIONS]
# A slow race: more than this many seconds slower (time-corrected) than the athlete's best before it.
SLOW_MARGIN = 0.30
# Consistency: the standard deviation of the athlete's last this many time-corrected results (3 at least).
CONSISTENCY_RACES = 10

# A time split, so the models are tested on races after the ones they learned from:
# races from TRAIN_START to TRAIN_END train the models, races up to VALID_END decide when to stop
# adding trees (early stopping), and every race after VALID_END is the test set the results are
# reported on. Races before TRAIN_START are left out, but still count toward later races' features.
TRAIN_START, TRAIN_END, VALID_END = "1980-01-01", "2022-12-31", "2023-12-31"

LEGAL_WIND = 2.0          # m/s; bests count wind-legal marks only, as in features.py
MAX_TREES = 2000          # upper limit; early stopping picks the number actually used
EARLY_STOP = 100          # stop after this many trees without improvement on the validation races
PERMUTATION_REPEATS = 5   # shuffles per feature in the permutation importance
SHAP_ROWS = 2000          # test rows the SHAP values are computed for
SHAP_POINTS = 300         # of those, rows kept for the page's SHAP summary plot
FIELD_SIZES = [(2, 2, "2"), (3, 3, "3"), (4, 5, "4–5"), (6, 8, "6–8"), (9, 999, "9+")]
# Winner accuracy by number of athletes: each size up to 8 on its own (few test races have more).
WINNER_FIELD_SIZES = [*((n, n, str(n)) for n in range(2, 9)), (9, 999, "9+")]
# Championship races scored on their own: National Championships, Olympic Games, World
# Championships and Olympic Trials (the competition column); every other race is "Other".
CHAMPIONSHIPS = ("NC", "OG", "WC", "OT")
SEED = 42

# Monotone constraints for lightgbm_tuning.py and lightgbm_v3.py (dart #68), as the direction
# of the predicted time (+1: a higher value, a slower time); the ranking models' scores go the other way
# (monotone_signs flips them). "times": the features that are times; "times + rating": those and the
# Glicko rating and sub-10 rates. The directions are each feature's Spearman correlation with the time on
# the training races: at least +0.8 for the times, -0.69 for GlickoRating, about -0.2 for the sub-10 rates.
MONOTONE_TIMES = ("PersonalBest", "SeasonBest", "PersonalBest_Corrected", "SeasonBest_Corrected", "time-corrected",
                  "PerformanceMovingAverage", "PerformanceMovingAverage_Time-Corrected")
MONOTONE = {"none": {},
            "times": {f: 1 for f in MONOTONE_TIMES},
            "times + rating": {**{f: 1 for f in MONOTONE_TIMES}, "GlickoRating": -1,
                               "Sub10Rate-Time-Corrected-Seasonal": -1, "Sub10Rate-Regular-Seasonal": -1}}


def monotone_signs(choice, approach):
    """A MONOTONE choice as {feature: +1 or -1} in the approach's direction (ranking: higher is better)."""
    sign = 1 if approach == "regression" else -1
    return {f: sign * d for f, d in MONOTONE[choice].items()}


ALGORITHMS = ("XGBoost", "CatBoost", "LightGBM")
APPROACHES = ("regression", "ranking")


# ---- data ---------------------------------------------------------------------------------------

def load(conn, glicko_conn, extra=()):
    """Every row of the race table with the base columns needed here and the feature columns (and
    the extra columns asked for), and each race's Glicko rating."""
    features = ", ".join(f'"{c}"' for c in [*TABLE_FEATURES, *extra])
    query = f"""
        SELECT _row_id, "athleteId", date, "yearOfResult" AS year, venue, "Round", result, wind, competition,
               "competitionId",
               is_sub10_windlegal AS s10, is_sub10_time_corrected AS s10c,
               -- at home: the venue is in the athlete's country (NULL when either is missing)
               ("venueCountry" = country)::int AS home,
               -- the place: the first number in pos
               substring(pos FROM '\\d+')::double precision AS place,
               -- heats before quarterfinals, semifinals and finals on the same day, as features.py orders them
               CASE lower(substring(pos FROM '\\d+([a-zA-Z])'))
                    WHEN 'h' THEN 0 WHEN 'q' THEN 1 WHEN 's' THEN 2 WHEN 'f' THEN 3 ELSE 9 END AS round_rank,
               -- the round's stage, a feature: "Heat 3" -> 0, "Quarterfinal 1" -> 1, "Semifinal 2" -> 2, "Final 1" -> 3
               CASE regexp_replace("Round", '\\s*\\d+$', '')
                    WHEN 'Heat' THEN 0 WHEN 'Quarterfinal' THEN 1 WHEN 'Semifinal' THEN 2 WHEN 'Final' THEN 3
                    END AS "RoundStage",
               {features},
               -- pairs the rare athlete with two rows for one race with their two Glicko rows
               row_number() OVER (PARTITION BY "athleteId", venue, date, "Round" ORDER BY _row_id) AS nth
        FROM {TABLE}
        WHERE result IS NOT NULL AND "athleteId" IS NOT NULL"""
    with conn.cursor() as cur:
        cur.execute(query)
        df = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    df = df.merge(glicko_ratings(glicko_conn), how="left", on=["athleteId", "venue", "date", "Round", "nth"])
    numeric = list(dict.fromkeys(["result", "wind", "s10", "s10c", "home", "place", *BT_FEATURES, *extra,
                                  "GlickoRating_before"]))
    df[numeric] = df[numeric].apply(pd.to_numeric, errors="coerce").astype(float)
    # A few ages are impossible (below 0, above 140: wrong dates of birth); outside 12-60 they're missing.
    df["ageDuringResult"] = df["ageDuringResult"].where(df["ageDuringResult"].between(12, 60))
    return df.drop(columns="nth")


def glicko_ratings(conn):
    """Each race's Glicko rating from rating_history: rating_after (the rating once the race is
    counted) and the athlete's rating_after from their previous race (the rating going into it).
    rating_history has one row per athlete per race, in the order the ratings were computed (id),
    with races grouped by venue, date and round as here."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT athlete_id, venue, date, round, rating_after,
                   lag(rating_after) OVER (PARTITION BY athlete_id ORDER BY id) AS before,
                   row_number() OVER (PARTITION BY athlete_id, venue, date, round ORDER BY id) AS nth
            FROM rating_history WHERE athlete_id ~ '^\\d+$'""")
        rows = cur.fetchall()
    ratings = pd.DataFrame(rows, columns=["athleteId", "venue", "date", "Round", "GlickoRating",
                                          "GlickoRating_before", "nth"])
    ratings["athleteId"] = ratings["athleteId"].astype("int64")
    return ratings


def before_the_race(df):
    """The features as they stood before each race, from the athlete's earlier races only.

    The columns that already leave the current race out are kept as stored: PreviousPlacement,
    the moving averages (the 3 races before) and LastRaceDays. The others are
    rebuilt here without it."""
    # Races in the order the table's previous-race columns use: date, then round (heats before
    # finals on the same day), then import order.
    df = df.sort_values(["athleteId", "date", "round_rank", "_row_id"])
    out = df[BT_FEATURES].copy()
    career = df["athleteId"]
    season = [df["athleteId"], df["year"]]

    def best_before(values, groups):
        # The fastest of the earlier values in each group (NaN when there are none): move every
        # value down one race, then take the running minimum.
        earlier = values.groupby(groups, sort=False).shift().fillna(np.inf)
        return earlier.groupby(groups, sort=False).cummin().replace(np.inf, np.nan)

    legal = df["result"].where(df["wind"] <= LEGAL_WIND)
    out["PersonalBest"] = best_before(legal, career)
    out["SeasonBest"] = best_before(legal, season)
    out["PersonalBest_Corrected"] = best_before(df["time-corrected"], career)
    out["SeasonBest_Corrected"] = best_before(df["time-corrected"], season)
    # The rating the athlete took into the race: their rating_after from the race before.
    out["GlickoRating"] = df["GlickoRating_before"]
    # The race's own time-corrected result is its time; the previous race's is known beforehand.
    out["time-corrected"] = df["time-corrected"].groupby(career, sort=False).shift()

    # Share of the season's earlier races that were sub-10; NaN for the season's first race.
    earlier_races = df.groupby(season, sort=False).cumcount().replace(0, np.nan)
    for column, flag in (("Sub10Rate-Regular-Seasonal", "s10"), ("Sub10Rate-Time-Corrected-Seasonal", "s10c")):
        earlier_sub10 = df[flag].groupby(season, sort=False).cumsum() - df[flag]
        out[column] = earlier_sub10 / earlier_races

    # PlacementAverage: the mean of PreviousPlacement over this race and the 2 before it, which only
    # uses the places of earlier races; worked out again in this race order.
    previous = df["PreviousPlacement"].groupby(career, sort=False)
    out["PlacementAverage"] = pd.concat(
        [df["PreviousPlacement"], previous.shift(1), previous.shift(2)], axis=1).mean(axis=1)

    # The median place of the season's earlier home (or away) races, kept as sorted lists per
    # athlete, season and home/away while walking through the races in order.
    home_median, away_median = np.full(len(df), np.nan), np.full(len(df), np.nan)
    places_so_far = {}
    rows = zip(df["athleteId"].to_numpy(), df["year"].to_numpy(), df["home"].to_numpy(), df["place"].to_numpy())
    for i, (athlete, year, home, place) in enumerate(rows):
        for at_home, median in ((1.0, home_median), (0.0, away_median)):
            earlier = places_so_far.get((athlete, year, at_home))
            if earlier:
                mid = len(earlier) // 2
                median[i] = earlier[mid] if len(earlier) % 2 else (earlier[mid - 1] + earlier[mid]) / 2
        if not (math.isnan(home) or math.isnan(place)):
            bisect.insort(places_so_far.setdefault((athlete, year, home), []), place)
    out["HomeMedianPlacement"] = home_median
    out["AwayMedianPlacement"] = away_median
    return out


def before_the_finals(df):
    """Version 2's finals features as they stood before each race. The moving averages and placement
    average use the athlete's earlier finals only, so they're kept as stored; the home and away
    medians count the race itself when it's a final, so they're rebuilt here: the median place of the
    season's earlier home (or away) finals, as before_the_race() does for every race. A final is a
    Round starting "Final" (RoundStage 3), as in features.py."""
    df = df.sort_values(["athleteId", "date", "round_rank", "_row_id"])
    out = df[FINALS_FEATURES].copy()
    home_median, away_median = np.full(len(df), np.nan), np.full(len(df), np.nan)
    places_so_far = {}
    rows = zip(df["athleteId"].to_numpy(), df["year"].to_numpy(), df["home"].to_numpy(), df["place"].to_numpy(),
               (df["RoundStage"] == 3).to_numpy())
    for i, (athlete, year, home, place, final) in enumerate(rows):
        for at_home, median in ((1.0, home_median), (0.0, away_median)):
            earlier = places_so_far.get((athlete, year, at_home))
            if earlier:
                mid = len(earlier) // 2
                median[i] = earlier[mid] if len(earlier) % 2 else (earlier[mid - 1] + earlier[mid]) / 2
        if final and not (math.isnan(home) or math.isnan(place)):
            bisect.insort(places_so_far.setdefault((athlete, year, home), []), place)
    out["HomeMedianPlacement_Finals"] = home_median
    out["AwayMedianPlacement_Finals"] = away_median
    return out


def history(df):
    """The Bayesian model's inputs worked out from each athlete's earlier races (before the race, in
    both feature sets): races run, slow races, consistency, coasting so far, and whether the race is
    at home. First built for the Bayesian model (bayesian_results.py, since deleted); the v3 models use them."""
    df = df.sort_values(["athleteId", "date", "round_rank", "_row_id"])     # before_the_race()'s order
    career = df["athleteId"]
    out = pd.DataFrame(index=df.index)
    out["RacesRun"] = df.groupby(career, sort=False).cumcount().astype(float)

    corrected = df["time-corrected"]
    earlier = corrected.groupby(career, sort=False).shift()
    best_before = earlier.fillna(np.inf).groupby(career, sort=False).cummin().replace(np.inf, np.nan)
    # Seconds slower than their best before the race (NaN in their first race).
    over_best = corrected - best_before
    slow = (over_best > SLOW_MARGIN).astype(float)
    out["SlowRaces"] = slow.groupby(career, sort=False).cumsum() - slow
    out["Consistency"] = (earlier.groupby(career, sort=False).rolling(CONSISTENCY_RACES, min_periods=3).std()
                          .reset_index(level=0, drop=True))

    # Coasting so far: the mean time over their best in earlier heats, quarterfinals and semifinals,
    # less the same in earlier finals (NaN until they've run both). Above 0: slower in early rounds.
    final = df["RoundStage"] == 3
    means = {}
    for name, rows in (("final", final), ("early", ~final)):
        value = over_best.where(rows)
        total = value.fillna(0).groupby(career, sort=False).cumsum() - value.fillna(0)
        count = value.notna().astype(float).groupby(career, sort=False).cumsum() - value.notna()
        means[name] = total / count.replace(0, np.nan)
    out["CoastHistory"] = means["early"] - means["final"]
    out["Home"] = df["home"]
    return out


def v3_inputs(df):
    """Version 3's added features (V3_FEATURES), from history(), as the Bayesian model takes them in:
    the slow races as log(1 + count), the consistency (an SD) as its log; Home is 1 at home, 0 away
    and missing when either country is; and CoastHistory_Round is the coasting so far times how
    early the round is (heat 1, quarterfinal 2/3, semifinal 1/3, final 0), the Bayesian model's
    coasting term, which a weighted sum can't build from the two on its own."""
    h = history(df)
    out = pd.DataFrame(index=h.index)
    out["SlowRaces"] = np.log1p(h["SlowRaces"])
    out["Consistency"] = np.log(h["Consistency"].clip(lower=0.01))
    out["Home"] = h["Home"]
    out["CoastHistory"] = h["CoastHistory"]
    out["CoastHistory_Round"] = h["CoastHistory"] * (3 - df["RoundStage"]) / 3
    return out[V3_FEATURES]


# The championship history features (champs_inputs()): an athlete's mean time and place at earlier
# championships (the competition column). "All" counts NC, OG, WC and OT; the others OG and WC only.
#   AvgAllChampsTime, AvgChampsTime: the mean time (result) of their championship finals.
#   AvgAllChampsPlacement, AvgChampsPlacement: the mean place (pos) of their championship finals.
#   AvgChampsRoundsPlacement (OG, WC): the mean of their overall finish at each championship, from the
#     furthest round they reached: a finalist's place in the final; an athlete out in an earlier round
#     is placed after everyone who went further, then by time among those out in the same round
#     (8 finalists and the fastest semifinalist out: 9th).
#   AvgChampsRoundsTime (NC, OG, WC, OT): the mean of their time in the furthest round they reached.
#   The _Time-Corrected variants of the three time averages: the same with the time-corrected values
#     (wind and altitude) in place of the results.
#   PeakingAbility: how the athlete's championship finals compared with their season going into them,
#     as a weighted mean over the years i with a final before the race, recent years weighted most:
#         sum_i w_i * g_i / sum_i w_i,   w_i = e^(-0.5 (c - i)),   g_i = x_f,i - x_s,i
#     x_f,i is their time in the furthest major final of year i (the highest championship whose final
#     they ran: OG or WC above OT or NC; the last one where there are two) and c the row's year. In a
#     weighted mean e^(-0.5 c) (and any constant) cancels, so only the years between finals set the
#     weights. Below 0: better in the final than the reference x_s,i, which is, from the athlete's races of
#     year i before the final (wind-legal ones for the raw bests, every race otherwise):
#       PeakingAbility              their season best (SeasonBest going into the final)
#       PeakingAbility_Top3         the mean of their 3 fastest (fewer if that's all they ran)
#       PeakingAbility_Form         the mean of their last 3 (form, as PerformanceMovingAverage)
#       PeakingAbility_Median       their median
#       PeakingAbility_Z            not a gap: (x_f - their mean) / their SD (0.01 s at least), 3 races
#                                   at least
#       PeakingAbility_Percentile   not a gap: the share of them faster than the final (0: the final
#                                   beat every earlier race that season; 1: slower than all of them)
#       PeakingAbility_Progression  their previous round at the same championship (heat, quarterfinal or
#                                   semifinal), so missing for a straight final
#   Each also _Time-Corrected: from time-corrected, in place of result, for the final and the races.
# Only championships before the race count: a final from the day it's run, a championship's furthest
# round once the championship's last day is over (the overall finish isn't known before then).
# Stored in rankingdata too, by champs_columns.py.
CHAMPS_FEATURES = list(CHAMPS_COLUMNS)
MAJOR_CHAMPIONSHIPS = ("OG", "WC")
# PeakingAbility: the championships' order for the furthest major final (lower is further), the decay
# of a year's weight (e^(-PEAK_DECAY * years ago)), and the year the weights are worked out from (so
# e^(0.5 * year) stays in range).
PEAK_TIERS = {"OG": 0, "WC": 0, "OT": 1, "NC": 1}
PEAK_DECAY, PEAK_BASE_YEAR = 0.5, 1900
# The z-score needs 3 earlier races, and takes their SD as 0.01 s at least (as Consistency's log does),
# so a season of identical times doesn't divide by about 0.
PEAK_MIN_Z_RACES, PEAK_MIN_SD = 3, 0.01


def championship_rounds(df):
    """Each athlete's furthest round at each championship they ran: one row per athlete and
    championship, with its code, the round (RoundStage), their time in it, their overall finish
    (OG and WC only) and the championship's last day. A championship is a competition code and meet
    (competitionId), or the code, year and venue where the meet is missing."""
    code = df["competition"].str.upper()
    rows = df[code.isin(CHAMPIONSHIPS) & df["RoundStage"].notna()].assign(code=code)
    meet = pd.to_numeric(rows["competitionId"], errors="coerce")
    rows["champ"] = rows.assign(meet=meet).groupby(["code", "meet", "year", "venue"], dropna=False).ngroup()
    rows["day"] = pd.to_datetime(rows["date"])
    last_day = rows.groupby("champ")["day"].max()
    # The athlete's row in the furthest round they reached (the last one if they ran it twice).
    rows = rows.sort_values(["champ", "athleteId", "RoundStage", "date", "round_rank", "_row_id"])
    best = rows.drop_duplicates(["champ", "athleteId"], keep="last").copy()
    best["last_day"] = best["champ"].map(last_day)

    # Overall finish: finalists by their place in the final (by time where it's missing); others after
    # everyone who went further, then by time among those out in the same round.
    further = np.zeros(len(best))
    stage, champ = best["RoundStage"].to_numpy(), best["champ"].to_numpy()
    for s in (0, 1, 2):
        out_here = stage == s
        reached = best.loc[best["RoundStage"] > s].groupby("champ").size()
        further[out_here] = best.loc[out_here, "champ"].map(reached).fillna(0).to_numpy()
    by_time = best.groupby(["champ", "RoundStage"])["result"].rank(method="min")
    final_place = best["place"].where(best["place"].notna(), by_time)
    best["finish"] = np.where(stage == 3, final_place, further + by_time)
    best.loc[~best["code"].isin(MAJOR_CHAMPIONSHIPS), "finish"] = np.nan
    return best[["athleteId", "champ", "code", "RoundStage", "result", "time-corrected", "finish", "last_day"]]


def _peak_references(final, earlier, best, previous_round):
    """A final's measure for each PEAKING_VARIANTS entry, from the time of the final, the season's
    earlier times in race order, the earlier ones that count for bests, and the previous round's time
    at the championship (NaN if none)."""
    nan = np.nan
    if np.isnan(final):
        return [nan] * len(PEAKING_VARIANTS)
    fastest = np.sort(best)
    return [
        final - fastest[0] if len(fastest) else nan,                                  # season best
        final - fastest[:3].mean() if len(fastest) else nan,                          # top 3
        final - earlier[-3:].mean() if len(earlier) else nan,                         # form
        final - np.median(earlier) if len(earlier) else nan,                          # median
        ((final - earlier.mean()) / max(earlier.std(ddof=1), PEAK_MIN_SD) if len(earlier) >= PEAK_MIN_Z_RACES
         else nan),                                                                   # z
        float((earlier < final).mean()) if len(earlier) else nan,                     # percentile
        final - previous_round,                                                       # progression
    ]


def peaking_finals(df):
    """Each athlete's furthest major final of each year (PEAK_TIERS), with its measure for every
    PeakingAbility column (PEAKING_COLUMNS), from their races of that season before it."""
    code = df["competition"].str.upper()
    df = df.assign(code=code, legal=df["result"].where(df["wind"] <= LEGAL_WIND),
                   meet=code + "|" + df["competitionId"].astype(str) + "|" + df["venue"].astype(str))
    finals = df[code.isin(PEAK_TIERS) & (df["RoundStage"] == 3)]
    finals = finals.assign(tier=finals["code"].map(PEAK_TIERS))
    # The furthest tier last, and the latest final within it.
    finals = finals.sort_values(["athleteId", "year", "tier", "date", "round_rank", "_row_id"],
                                ascending=[True, True, False, True, True, True])
    finals = finals.drop_duplicates(["athleteId", "year"], keep="last").copy()

    # Those athletes' seasons, in before_the_race()'s race order.
    season = df.merge(finals[["athleteId", "year"]], on=["athleteId", "year"])
    season = season.sort_values(["athleteId", "year", "date", "round_rank", "_row_id"]).reset_index(drop=True)
    start = np.arange(len(season)) - season.groupby(["athleteId", "year"], sort=False).cumcount().to_numpy()
    position = pd.Series(np.arange(len(season)), index=season["_row_id"].to_numpy())
    meet, stage = season["meet"].to_numpy(), season["RoundStage"].to_numpy()
    times = {"": (season["result"].to_numpy(float), season["legal"].to_numpy(float)),
             "_Time-Corrected": (season["time-corrected"].to_numpy(float),) * 2}

    measures = {c: np.full(len(finals), np.nan) for c in PEAKING_COLUMNS}
    for k, p in enumerate(position.loc[finals["_row_id"].to_numpy()].to_numpy()):
        s = start[p]
        rounds = np.flatnonzero((meet[s:p] == meet[p]) & (stage[s:p] < 3))
        for suffix, (value, best) in times.items():
            earlier, bests = value[s:p], best[s:p]
            previous = value[s + rounds[-1]] if len(rounds) else np.nan
            refs = _peak_references(value[p], earlier[~np.isnan(earlier)], bests[~np.isnan(bests)], previous)
            for variant, measure in zip(PEAKING_VARIANTS, refs):
                measures[f"PeakingAbility{variant}{suffix}"][k] = measure
    return finals.assign(when=pd.to_datetime(finals["date"]), **measures)


def peaking_ability(df, finals, column):
    """A PeakingAbility column for each row of df: the weighted mean of the finals' measures over the
    athlete's years i with a final before the row's day, weighted e^(-0.5 (c - i)). The row's year c
    cancels, so the weights are e^(0.5 i), relative to PEAK_BASE_YEAR."""
    weight = np.exp(PEAK_DECAY * (finals["year"] - PEAK_BASE_YEAR)).where(finals[column].notna())
    events = finals.assign(weight=weight, weighted=weight * finals[column])
    total, _ = _sums_before(df, events, "weighted")
    weights, _ = _sums_before(df, events, "weight")
    return total / weights


def _mean_before(df, events, value):
    """For each row of df, the mean of the athlete's event values from before the row's day (NaN
    when there are none). events: athleteId, when (the day the value is known) and the value."""
    total, count = _sums_before(df, events, value)
    return total / count


def _sums_before(df, events, value):
    """For each row of df, the total and count of the athlete's event values from before the row's
    day (NaN when there are none)."""
    ev = events[["athleteId", "when", value]].dropna().sort_values(["athleteId", "when"])
    grouped = ev.groupby("athleteId", sort=False)
    ev["total"] = grouped[value].cumsum()
    ev["count"] = grouped.cumcount() + 1
    ev = ev.drop_duplicates(["athleteId", "when"], keep="last").sort_values("when")
    rows = pd.DataFrame({"athleteId": df["athleteId"].to_numpy(), "when": pd.to_datetime(df["date"]).to_numpy(),
                         "i": np.arange(len(df))}).sort_values("when")
    # The athlete's running totals as of the last day strictly before the row's.
    matched = pd.merge_asof(rows, ev[["athleteId", "when", "total", "count"]], on="when", by="athleteId",
                            allow_exact_matches=False)
    total, count = np.full(len(df), np.nan), np.full(len(df), np.nan)
    total[matched["i"].to_numpy()] = matched["total"].to_numpy()
    count[matched["i"].to_numpy()] = matched["count"].to_numpy()
    return total, count


def interaction_inputs(features):
    """The INTERACTIONS as columns (INTERACTION_FEATURES): each the product of its two features in this
    feature frame; missing when either is."""
    return pd.DataFrame({f"{a}*{b}": features[a] * features[b] for a, b in INTERACTIONS}, index=features.index)


def peaking_inputs(df):
    """The PeakingAbility columns (PEAKING_COLUMNS) before each race, from earlier championship finals
    only, so the same in both feature sets."""
    peaks = peaking_finals(df)
    return pd.DataFrame({c: peaking_ability(df, peaks, c) for c in PEAKING_COLUMNS}, index=df.index)


def champs_inputs(df):
    """The championship history features (CHAMPS_FEATURES) before each race, from earlier
    championships only, so the same in both feature sets."""
    code = df["competition"].str.upper()
    finals = df[code.isin(CHAMPIONSHIPS) & (df["RoundStage"] == 3)].assign(when=lambda d: pd.to_datetime(d["date"]))
    major = finals[code[finals.index].isin(MAJOR_CHAMPIONSHIPS)]
    rounds = championship_rounds(df).rename(columns={"last_day": "when"})
    out = pd.DataFrame(index=df.index)
    out["AvgAllChampsTime"] = _mean_before(df, finals, "result")
    out["AvgChampsTime"] = _mean_before(df, major, "result")
    out["AvgAllChampsPlacement"] = _mean_before(df, finals, "place")
    out["AvgChampsPlacement"] = _mean_before(df, major, "place")
    out["AvgChampsRoundsPlacement"] = _mean_before(df, rounds, "finish")
    out["AvgChampsRoundsTime"] = _mean_before(df, rounds, "result")
    out["AvgAllChampsTime_Time-Corrected"] = _mean_before(df, finals, "time-corrected")
    out["AvgChampsTime_Time-Corrected"] = _mean_before(df, major, "time-corrected")
    out["AvgChampsRoundsTime_Time-Corrected"] = _mean_before(df, rounds, "time-corrected")
    out = out.join(peaking_inputs(df))
    return out[CHAMPS_FEATURES]


def races(df, sample=None):
    """The rows of races with 2 or more athletes, numbered by date, each with its actual place,
    ranking label and split."""
    df = df.copy()
    # One race per venue, date, round and meet; numbered in date order, so its rows are contiguous once
    # sorted (the ranking libraries need each race's rows together). The meet (competitionId) keeps apart
    # two meets at one venue on one day with the same round names, e.g. Jamaica's senior and junior
    # championships, both with a "Final 2" in Kingston on 2025-06-27. Rows without a competitionId
    # group together, as they did before it was in the key.
    meet = pd.to_numeric(df["competitionId"], errors="coerce")
    df["race"] = df.assign(meet=meet).groupby(["date", "venue", "Round", "meet"], sort=True, dropna=False).ngroup()
    df["field"] = df.groupby("race")["race"].transform("size")
    df = df[df["field"] >= 2]
    if sample:
        keep = np.random.default_rng(SEED).random(df["race"].max() + 1) < sample
        df = df[keep[df["race"].to_numpy()]]
    df = df.sort_values(["race", "place", "result", "_row_id"])

    # The actual order: by place, then by time where places repeat (two meets at one venue on one
    # day can share place numbers). Athletes level on both share the place.
    order_key = df["place"] * 100 + df["result"]
    df["true_place"] = order_key.groupby(df["race"]).rank(method="min")
    # The ranking label: higher is better, 0 for the last finisher.
    df["relevance"] = (df["field"] - df["true_place"]).astype(int)
    df["split"] = np.where(df["date"] <= TRAIN_END, "train", np.where(df["date"] <= VALID_END, "valid", "test"))

    # The race's championship: NC, OG, WC or OT when any of its athletes' rows has it (a few races
    # mix it with rows of another or no competition; the most common code wins), else "Other".
    code = df["competition"].str.upper()
    tagged = pd.DataFrame({"race": df["race"], "code": code})[code.isin(CHAMPIONSHIPS)]
    top = (tagged.groupby(["race", "code"]).size().sort_values(ascending=False).reset_index()
           .drop_duplicates("race").set_index("race")["code"])
    df["championship"] = df["race"].map(top).fillna("Other")
    return df


# ---- scoring ------------------------------------------------------------------------------------

def predicted_places(race, score, seed=SEED):
    """Place 1, 2, 3, ... within each race by descending score; equal scores in random order (so
    rows that happen to be stored in finishing order give no help)."""
    tiebreak = np.random.default_rng(seed).random(len(score))
    order = np.lexsort((tiebreak, -score, race))       # by race, then highest score first
    sorted_race = race[order]
    starts = np.r_[0, np.flatnonzero(np.diff(sorted_race)) + 1]
    lengths = np.diff(np.r_[starts, len(order)])
    places = np.empty(len(score))
    places[order] = np.arange(len(order)) - np.repeat(starts, lengths) + 1
    return places


def placement_scores(test, places):
    """Placement accuracy (correct places out of all), how often the predicted winner won, how often
    the whole race was ordered correctly, how far the predicted places are from the actual ones (RMSE
    and MAE, in places), placement accuracy by number of athletes in the race and by championship, and
    winner accuracy by number of athletes (with the number of races of each size)."""
    correct = places == test["true_place"].to_numpy()
    # Off by how many places; athletes sharing a place are each measured against it.
    place_error = places - test["true_place"].to_numpy()
    field = test["field"].to_numpy()
    by_race = pd.DataFrame({"race": test["race"].to_numpy(), "correct": correct,
                            "predicted": places, "actual": test["true_place"].to_numpy(), "field": field})
    championship = test["championship"].to_numpy()
    # One row per race: its predicted winner.
    winners = by_race[by_race["predicted"] == 1]
    won = winners["actual"].to_numpy() == 1
    winner_field = winners["field"].to_numpy()
    return {
        "placement_accuracy": float(correct.mean()),
        "winner_accuracy": float(won.mean()),
        "winner_by_field_size": {label: float(won[(winner_field >= lo) & (winner_field <= hi)].mean())
                                 if ((winner_field >= lo) & (winner_field <= hi)).any() else None
                                 for lo, hi, label in WINNER_FIELD_SIZES},
        "races_by_field_size": {label: int(((winner_field >= lo) & (winner_field <= hi)).sum())
                                for lo, hi, label in WINNER_FIELD_SIZES},
        "order_accuracy": float(by_race.groupby("race")["correct"].all().mean()),
        "place_rmse": float(np.sqrt((place_error ** 2).mean())),
        "place_mae": float(np.abs(place_error).mean()),
        "by_field_size": {label: float(correct[(field >= lo) & (field <= hi)].mean())
                          for lo, hi, label in FIELD_SIZES},
        "by_championship": {code: float(correct[championship == code].mean())
                            for code in (*CHAMPIONSHIPS, "Other")},
    }


def within_race_auc(race, score, positive):
    """ROC-AUC within races: over every pair of a positive and a negative athlete in the same race,
    the share where the positive scored higher (a tie counts half). Scores are compared only within
    a race, as the ranking models' scores mean nothing across races. Per race that's the
    Mann-Whitney U from the ranks of the scores: the positives' rank sum less p(p + 1) / 2."""
    d = pd.DataFrame({"race": race, "positive": positive,
                      # athletes with no score (no personal best yet, as -inf) tie with each other
                      "score": np.nan_to_num(score, posinf=1e12, neginf=-1e12)})
    d["rank"] = d.groupby("race")["score"].rank(method="average")
    d["positive_rank"] = d["rank"] * d["positive"]
    by_race = d.groupby("race").agg(n=("positive", "size"), p=("positive", "sum"), rank_sum=("positive_rank", "sum"))
    u = by_race["rank_sum"] - by_race["p"] * (by_race["p"] + 1) / 2
    pairs = by_race["p"] * (by_race["n"] - by_race["p"])
    return float(u.sum() / pairs.sum())


def classification_scores(test, places, score):
    """Winning and making the podium (top 3) as yes/no predictions, for the boosted models. The
    predicted winner is the athlete placed 1st, the predicted podium the athletes placed 1st-3rd.
    Precision: the share of predicted winners (podium finishers) who were; recall: the share of
    actual winners (podium finishers) predicted; F1: their harmonic mean; ROC-AUC: within races,
    from the scores (higher is better). The podium counts races of 4 or more athletes, since in
    smaller races everyone makes it."""
    race, true_place, field = test["race"].to_numpy(), test["true_place"].to_numpy(), test["field"].to_numpy()
    out = {}
    for name, top, keep in (("win", 1, np.ones(len(race), bool)), ("podium", 3, field > 3)):
        actual, predicted = (true_place <= top) & keep, (places <= top) & keep
        hits = (actual & predicted).sum()
        precision, recall = hits / predicted.sum(), hits / actual.sum()
        out[name] = {"auc": within_race_auc(race[keep], score[keep], actual[keep]),
                     "precision": float(precision), "recall": float(recall),
                     "f1": float(2 * precision * recall / (precision + recall)),
                     "predicted": int(predicted.sum()), "actual": int(actual.sum())}
    return out


def higher_is_better(approach, prediction):
    # A regression model predicts times, where lower is better; a ranking model's score is higher for better finishers.
    return -prediction if approach == "regression" else prediction


# ---- models -------------------------------------------------------------------------------------

# XGBoost ranking's early stopping ignores its first this many trees. After one or two trees about
# half the validation races have athletes with tied scores, and XGBoost's NDCG counts ties
# generously, so a tree-1 score can beat every later one: with the finals features (v2) tree 1
# scored 0.932 against a best of 0.929 after it, and plain early stopping kept 1 tree (40.6% test
# placement accuracy, against 47.8% with 185).
RANK_WARMUP = 10


class WarmEarlyStopping(xgboost.callback.TrainingCallback):
    """XGBoost's early stopping (stop once the validation score hasn't improved for `rounds` trees,
    keep the best), counting only from tree `warmup` on."""

    def __init__(self, rounds, warmup):
        super().__init__()
        self.rounds, self.warmup = rounds, warmup
        self.best, self.best_at = -math.inf, warmup

    def after_iteration(self, model, epoch, evals_log):
        # epoch counts from 0: trees 1 to warmup are epochs 0 to warmup - 1.
        if epoch < self.warmup:
            return False
        score = next(iter(next(iter(evals_log.values())).values()))[-1]
        if score > self.best:
            self.best, self.best_at = score, epoch
        return epoch - self.best_at >= self.rounds

    def after_training(self, model):
        # As XGBoost's own EarlyStopping: predict() then uses the trees up to best_iteration.
        model.set_attr(best_score=str(self.best), best_iteration=str(self.best_at))
        return model

def train(algorithm, approach, train_set, valid_set, X, X_valid, max_label):
    """Fit one model on the training races, stopping when the validation races stop improving.
    Returns the model and the number of trees it uses."""
    y, y_valid = (train_set["result"], valid_set["result"]) if approach == "regression" else \
        (train_set["relevance"], valid_set["relevance"])
    race, race_valid = train_set["race"].to_numpy(), valid_set["race"].to_numpy()

    if algorithm == "XGBoost" and approach == "regression":
        # Squared error on the time, histogram-based trees of depth 6.
        model = xgboost.XGBRegressor(
            objective="reg:squarederror", n_estimators=MAX_TREES, learning_rate=0.05, max_depth=6,
            min_child_weight=5, subsample=0.8, colsample_bytree=0.8, tree_method="hist",
            eval_metric="rmse", early_stopping_rounds=EARLY_STOP, random_state=SEED)
        model.fit(X, y, eval_set=[(X_valid, y_valid)], verbose=False)
        return model, model.best_iteration + 1

    if algorithm == "XGBoost":
        # rank:pairwise: for pairs of athletes in the same race (qid), learn to score the better
        # finisher higher. NDCG on the validation races, with linear gains (the labels go above 31).
        # Early stopping skips the first RANK_WARMUP trees (WarmEarlyStopping).
        model = xgboost.XGBRanker(
            objective="rank:pairwise", n_estimators=MAX_TREES, learning_rate=0.05, max_depth=6,
            min_child_weight=5, subsample=0.8, colsample_bytree=0.8, tree_method="hist",
            eval_metric="ndcg", ndcg_exp_gain=False, random_state=SEED,
            callbacks=[WarmEarlyStopping(EARLY_STOP, RANK_WARMUP)])
        model.fit(X, y, qid=race, eval_set=[(X_valid, y_valid)], eval_qid=[race_valid], verbose=False)
        return model, model.best_iteration + 1

    if algorithm == "LightGBM" and approach == "regression":
        # Leaf-wise trees of up to 63 leaves, squared error on the time.
        model = lightgbm.LGBMRegressor(
            objective="regression", n_estimators=MAX_TREES, learning_rate=0.05, num_leaves=63,
            min_child_samples=50, subsample=0.8, subsample_freq=1, colsample_bytree=0.8,
            random_state=SEED, verbose=-1)
        model.fit(X, y, eval_X=X_valid, eval_y=y_valid, eval_metric="rmse",
                  callbacks=[lightgbm.early_stopping(EARLY_STOP, verbose=False)])
        return model, model.best_iteration_

    if algorithm == "LightGBM":
        # lambdarank: pairwise gradients weighted by how much swapping the pair changes NDCG.
        # group is the number of athletes in each race, in row order; label_gain gives every
        # label (up to the biggest field) its own gain, linearly.
        group = train_set.groupby("race", sort=False).size().to_numpy()
        group_valid = valid_set.groupby("race", sort=False).size().to_numpy()
        model = lightgbm.LGBMRanker(
            objective="lambdarank", label_gain=list(range(max_label + 1)), n_estimators=MAX_TREES,
            learning_rate=0.05, num_leaves=63, min_child_samples=50, subsample=0.8, subsample_freq=1,
            colsample_bytree=0.8, random_state=SEED, verbose=-1)
        model.fit(X, y, group=group, eval_X=X_valid, eval_y=y_valid, eval_group=[group_valid], eval_at=[3],
                  callbacks=[lightgbm.early_stopping(EARLY_STOP, verbose=False)])
        return model, model.best_iteration_

    if algorithm == "CatBoost" and approach == "regression":
        # Symmetric (oblivious) trees of depth 6, RMSE loss; the best iteration on the validation races is kept.
        model = catboost.CatBoostRegressor(
            loss_function="RMSE", iterations=MAX_TREES, learning_rate=0.08, depth=6,
            early_stopping_rounds=EARLY_STOP, random_seed=SEED, verbose=False, allow_writing_files=False)
        model.fit(X, y, eval_set=(X_valid, y_valid), use_best_model=True)
        return model, model.get_best_iteration() + 1

    # CatBoost ranking: YetiRank, CatBoost's pairwise ranking loss, with each race as a group.
    model = catboost.CatBoostRanker(
        loss_function="YetiRank", eval_metric="NDCG", iterations=MAX_TREES, learning_rate=0.08, depth=6,
        early_stopping_rounds=EARLY_STOP, random_seed=SEED, verbose=False, allow_writing_files=False)
    model.fit(catboost.Pool(X, y, group_id=race),
              eval_set=catboost.Pool(X_valid, y_valid, group_id=race_valid), use_best_model=True)
    return model, model.get_best_iteration() + 1


def gain_importance(algorithm, model):
    """Each feature's share of the model's total split gain (information gain)."""
    if algorithm == "XGBoost":
        gain = model.get_booster().get_score(importance_type="total_gain")
        values = np.array([gain.get(f, 0.0) for f in FEATURES])
    elif algorithm == "LightGBM":
        values = model.booster_.feature_importance(importance_type="gain")
    else:
        # CatBoost's PredictionValuesChange: how much the predictions change, on average, over the
        # splits on each feature, weighted by the rows in each leaf (its counterpart of gain).
        values = np.asarray(model.get_feature_importance(type="PredictionValuesChange"))
    values = np.asarray(values, dtype=float)
    return dict(zip(FEATURES, (values / values.sum()).tolist()))


def permutation(model, approach, test, X_test, features=FEATURES):
    """Permutation importance for the placements: the drop in placement accuracy when a feature's
    values are shuffled among the test athletes, averaged over PERMUTATION_REPEATS shuffles."""
    race = test["race"].to_numpy()

    def placement_accuracy(estimator, X, _y):
        places = predicted_places(race, higher_is_better(approach, estimator.predict(X)))
        return float((places == test["true_place"].to_numpy()).mean())

    result = permutation_importance(model, X_test, test["true_place"], scoring=placement_accuracy,
                                    n_repeats=PERMUTATION_REPEATS, random_state=SEED)
    return {f: [float(m), float(s)] for f, m, s in zip(features, result.importances_mean, result.importances_std)}


def shap_summary(model, X_test):
    """SHAP values of a regression model on SHAP_ROWS test rows: each feature's mean |SHAP| (seconds
    added to or taken off the predicted time), whether higher values of it make the predicted time
    slower or faster, and points for a summary plot."""
    sample = X_test.sample(n=min(SHAP_ROWS, len(X_test)), random_state=SEED)
    explainer = shap.TreeExplainer(model)
    values = np.asarray(explainer.shap_values(sample))
    return summarise_shap(sample, values, float(np.ravel(explainer.expected_value)[0]), FEATURES)


def summarise_shap(sample, values, base, features):
    """Each feature's mean |SHAP|, which way higher values push the prediction, and plot points."""
    summary = {"base": base, "features": {}}
    for j, f in enumerate(features):
        x, s = sample[f].to_numpy(), values[:, j]
        known = ~np.isnan(x)
        # Correlation of the feature's value with its SHAP value: above 0, higher values raise the
        # prediction (a slower time, or a stronger athlete); below 0, they lower it.
        # None when either doesn't vary (a feature a linear model gives no weight has every SHAP value 0).
        varies = known.sum() > 2 and np.std(x[known]) > 0 and np.std(s[known]) > 0
        corr = float(np.corrcoef(x[known], s[known])[0, 1]) if varies else None
        # Feature values as percentiles within the sample (for colouring the points); NaN stays missing.
        pct = sample[f].rank(pct=True).to_numpy()
        summary["features"][f] = {
            "mean_abs": float(np.abs(s).mean()),
            "direction": corr,
            "missing": float(1 - known.mean()),
            "points": [[round(float(s[i]), 5), None if np.isnan(pct[i]) else round(float(pct[i]), 3)]
                       for i in range(min(SHAP_POINTS, len(s)))],
        }
    return summary


def championship_finals(test, known, expected, places, win, podium, people):
    """Each championship final in the test races, with its athletes in predicted order: their expected
    time (or whatever the model orders by), win and podium probabilities, and actual place and time.
    known says which rows' athletes count as seen in training; people is each row's name and country,
    by _row_id. The Bayesian and ridge models report these."""
    final = (test["championship"] != "Other").to_numpy() & (test["RoundStage"] == 3).to_numpy()
    rows = test.assign(expected=expected, predicted=places, win=win, podium=podium, known=known)[final]
    rows = rows.join(people, on="_row_id")
    out = []
    for race, r in rows.sort_values(["date", "race", "predicted"]).groupby("race", sort=False):
        first = r.iloc[0]
        out.append({
            "race": int(race), "date": str(first["date"]), "venue": first["venue"], "round": first["Round"],
            "championship": first["championship"], "wind": first["wind"],
            "athletes": [{"name": a["name"], "country": a["country"], "athleteId": int(a["athleteId"]),
                          "known": bool(a["known"]), "expected": float(a["expected"]), "predicted": int(a["predicted"]),
                          "win": float(a["win"]), "podium": float(a["podium"]),
                          "place": int(a["true_place"]), "time": float(a["result"])} for _, a in r.iterrows()],
        })
    return out


def athletes_named(conn, row_ids):
    """The name and country of each of these rows of the race table, by _row_id."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT _row_id, name, country FROM {TABLE} WHERE _row_id = ANY(%s)",
                    ([int(r) for r in row_ids],))
        return pd.DataFrame(cur.fetchall(), columns=["_row_id", "name", "country"]).set_index("_row_id")


# ---- the run ------------------------------------------------------------------------------------

def run_feature_set(data, features, max_label, log):
    """Train, score and explain the six models on one feature set."""
    split = {name: data[data["split"] == name] for name in ("train", "valid", "test")}
    X = {name: features.loc[rows.index, FEATURES] for name, rows in split.items()}
    test = split["test"]
    out = {"models": [], "permutation": {}, "gain": {}, "shap": {}}

    for algorithm in ALGORITHMS:
        for approach in APPROACHES:
            key = f"{algorithm} {approach}"
            started = time.perf_counter()
            model, trees = train(algorithm, approach, split["train"], split["valid"], X["train"], X["valid"], max_label)
            seconds = time.perf_counter() - started
            prediction = np.asarray(model.predict(X["test"]), dtype=float)
            score = higher_is_better(approach, prediction)
            places = predicted_places(test["race"].to_numpy(), score)
            scores = {"algorithm": algorithm, "approach": approach, "trees": int(trees),
                      "fit_seconds": round(seconds, 1), **placement_scores(test, places),
                      "classification": classification_scores(test, places, score)}
            if approach == "regression":
                # How far the predicted times are from the actual ones, in seconds.
                scores["rmse"] = float(np.sqrt(mean_squared_error(test["result"], prediction)))
                scores["mae"] = float(mean_absolute_error(test["result"], prediction))
                out["shap"][algorithm] = shap_summary(model, X["test"])
            out["models"].append(scores)
            out["gain"][key] = gain_importance(algorithm, model)
            out["permutation"][key] = permutation(model, approach, test, X["test"], FEATURES)
            log(f"  {key:22} accuracy {scores['placement_accuracy']:.4f}  winner {scores['winner_accuracy']:.4f}"
                + (f"  RMSE {scores['rmse']:.4f}" if approach == "regression" else "")
                + f"  ({trees} trees, {seconds:.0f} s)")
    return out


def baselines(data, before):
    """Simple orderings to compare the models with, on the test races."""
    test = data[data["split"] == "test"]
    race = test["race"].to_numpy()
    # Ordering each race at random gets each athlete's place right with probability 1 / field.
    random_accuracy = float((1 / test["field"]).mean())
    # And is off, in a field of n, by (n^2 - 1) / 6 places squared and (n^2 - 1) / 3n places on average
    # (the predicted place is uniform on 1..n whatever the actual one; ignoring shared places).
    n = test["field"].to_numpy(dtype=float)
    random_place_rmse = float(np.sqrt(((n ** 2 - 1) / 6).mean()))
    random_place_mae = float(((n ** 2 - 1) / (3 * n)).mean())
    # Ordering by personal best before the race (athletes without one last).
    pb = before.loc[test.index, "PersonalBest"].fillna(np.inf).to_numpy()
    pb_places = predicted_places(race, -pb)
    by_pb = {**placement_scores(test, pb_places), "classification": classification_scores(test, pb_places, -pb)}
    # Ordering by the Glicko rating taken into the race (athletes without one last).
    glicko = before.loc[test.index, "GlickoRating"].fillna(-np.inf).to_numpy()
    glicko_places = predicted_places(race, glicko)
    by_glicko = {**placement_scores(test, glicko_places), "classification": classification_scores(test, glicko_places, glicko)}
    # Win and podium scores of one random ordering.
    random_score = np.random.default_rng(SEED).random(len(race))
    random_classification = classification_scores(test, predicted_places(race, random_score), random_score)
    # Predicting every time as the training races' mean time.
    train_mean = data.loc[data["split"] == "train", "result"].mean()
    return {
        "random": {"placement_accuracy": random_accuracy,
                   "place_rmse": random_place_rmse, "place_mae": random_place_mae,
                   "by_championship": (1 / test["field"]).groupby(test["championship"]).mean().to_dict(),
                   "classification": random_classification},
        "personal_best": by_pb,
        "glicko": by_glicko,
        "mean_time": {"rmse": float(np.sqrt(((test["result"] - train_mean) ** 2).mean())),
                      "mae": float((test["result"] - train_mean).abs().mean())},
    }


def describe(data):
    split = data.groupby("split").agg(races=("race", "nunique"), rows=("race", "size"),
                                      first=("date", "min"), last=("date", "max"))
    field = data.groupby("race")["field"].first()
    return {
        "races": int(data["race"].nunique()), "rows": int(len(data)), "athletes": int(data["athleteId"].nunique()),
        "splits": {name: {k: (v if isinstance(v, str) else int(v)) for k, v in split.loc[name].items()}
                   for name in ("train", "valid", "test") if name in split.index},
        "field_sizes": {label: int(((field >= lo) & (field <= hi)).sum()) for lo, hi, label in FIELD_SIZES},
        # Test races and athletes in races of each championship.
        "championships": {code: {"races": int(rows["race"].nunique()), "rows": int(len(rows))}
                          for code, rows in data[data["split"] == "test"].groupby("championship")},
    }


def _clean(value):
    """NaN and infinity become null, so the results are valid JSON."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def run(sample=None, save=True, log=print, variant="v1"):
    global FEATURES
    extra = VARIANTS[variant]["extra"]
    if extra:
        # Before the race's conditions (wind, RoundStage, age, altitude), which stay last.
        FEATURES = [*FEATURES[:-4], *extra, *FEATURES[-4:]]
        log(f"{variant}: adding {', '.join(extra)}")
    url = os.environ.get("DATABASE_URL", "postgresql://sprint:sprint@localhost:5432/sprint")
    with psycopg.connect(url) as conn, psycopg.connect(make_conninfo(url, dbname=GLICKO_DB)) as glicko_conn:
        log(f"Loading {TABLE} and the Glicko ratings …")
        df = load(conn, glicko_conn, extra)
        log(f"Glicko rating found for {df['GlickoRating'].notna().mean():.2%} of rows")
        # The features use every earlier race, from 1948 on; only the races to predict start at TRAIN_START.
        data = races(df, sample)
        data = data[data["date"] >= TRAIN_START]
        log(f"{data['race'].nunique():,} races from {TRAIN_START[:4]}, {len(data):,} athletes in races")
        before = before_the_race(df)
        if extra:
            before = before.join(before_the_finals(df))
        max_label = int(data["relevance"].max())
        results = {
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sample": sample, "features": FEATURES, "variant": variant, "added_features": extra,
            "train_start": TRAIN_START, "train_end": TRAIN_END, "valid_end": VALID_END,
            "versions": {"xgboost": xgboost.__version__, "catboost": catboost.__version__,
                         "lightgbm": lightgbm.__version__, "shap": shap.__version__,
                         "scikit-learn": sklearn.__version__},
            "data": describe(data),
            "baselines": baselines(data, before),
            "feature_sets": {},
        }
        for key, features in (("before", before), ("stored", df)):
            log(f"Feature set: {key}")
            results["feature_sets"][key] = run_feature_set(data, features, max_label, log)
        results = _clean(results)
        if save:
            table = VARIANTS[variant]["table"]
            conn.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
                                id bigserial PRIMARY KEY, created timestamptz NOT NULL DEFAULT now(),
                                results jsonb NOT NULL)""")
            conn.execute(f"INSERT INTO {table} (results) VALUES (%s)", (Jsonb(results),))
            log(f"Saved to {table}")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sample", type=float, help="use this fraction of the races (e.g. 0.1 for a quick run)")
    parser.add_argument("--no-save", action="store_true", help="print the results instead of saving them")
    parser.add_argument("--variant", default="v1", choices=VARIANTS,
                        help="v1: the features above (default); v2: with the finals-only features too, saved to "
                             f"{VARIANTS['v2']['table']}")
    args = parser.parse_args()
    results = run(args.sample, save=not args.no_save, variant=args.variant)
    if args.no_save:
        print(json.dumps({k: v for k, v in results.items() if k != "feature_sets"}, indent=2))


if __name__ == "__main__":
    main()
