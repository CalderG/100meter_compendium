"""A Bradley-Terry model (pairwise logistic regression) of the finishing order of 100m races,
trained on the races from 1980 on.

Each athlete gets a strength, a weighted sum of their features, and the chance that one athlete
finishes ahead of another is the logistic function of the difference in their strengths. It is a
logistic regression on the feature differences of every pair of athletes in a race, fitted by
minimising log-loss, and orders a race by strength.

The races, the features and the scoring are model_results.py's (the boosted models), with the same
time split: races from 1980 to 2022 train the model, 2023 picks its penalty, and 2024-2025 is the
test set. The races before 1980 still count toward later races' features (an athlete's personal
best, for one). The features are the boosted models' and PreviousResult. It is scored the same way as the boosted models, plus its
log-loss on the test pairs; its weights stand in for split gain, and shap.LinearExplainer gives its
SHAP values. Both feature sets are run ("before the race" and "as stored"; see model_results.py).

Version 2 (--variant v2) adds model_results.py's finals-only features (FINALS_FEATURES: the moving
averages, placement average and home and away median placements of the athlete's finals), before the
race's conditions, with the home and away finals medians rebuilt for "before the race" as there. The
same option runs plackett_results.py's v2, each saved to its own table.
Version 3 (--variant v3) adds, on top of v2's, the Bayesian model's inputs from the athlete's earlier
races (model_results.py's V3_FEATURES and v3_inputs(): slow races, consistency, home, and coasting so
far, alone and times how early the round is), the same in both feature sets.
--variant cumulative adds model_results.py's CUMULATIVE_FEATURES to v1 (the mean time, time-corrected time
and place of every earlier race of the season, and the mean time and place of every earlier final of the
season), and --variant v3_cumulative adds them to v3; both are kept as stored, as they use earlier races only.

The results go to the _bradley_results table (v2: _bradley_v2_results, v3: _bradley_v3_results),
which the site's Model Results page reads.
Run with:  docker compose run --rm models app.bradley_results [--variant v2|v3]
     or:   python -m app.bradley_results [--sample 0.1] [--no-save] [--variant v1|v2|v3]
"""
import argparse
import json
import os
import time
from datetime import datetime, timezone

import numpy as np
import psycopg
import scipy
import shap
import sklearn
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from scipy.special import expit
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

# The race table, the features as they stood before each race and the placement scores are the
# boosted models'.
from .model_results import (BT_FEATURES, CUMULATIVE_FEATURES, FINALS_FEATURES, GLICKO_DB, SEED, SHAP_ROWS, TABLE, TRAIN_END, TRAIN_START,
                            V3_FEATURES, VALID_END, _clean, baselines, before_the_finals, before_the_race, describe,
                            load, permutation, placement_scores, predicted_places, races, summarise_shap, v3_inputs)

# The boosted models' features with PreviousResult (the previous race's time) after PreviousPlacement.
# Of the race's conditions, RoundStage and altitude are the same for everyone in a race, so they
# can't move one athlete ahead of another here: their weights come out at 0. Wind differs only in
# the few races that group several heats under one Round. A list of its own, which run() extends in
# place for v2 (plackett_results.py imports this same list).
FEATURES = list(BT_FEATURES)
# Each version's added features: (loaded from the race table, worked out by v3_inputs()). v2 adds the
# finals-only features; v3 those and the Bayesian model's inputs from the athlete's earlier races
# (model_results.py's V3_FEATURES). Each model's v2 or v3 saves to its table with _v2 or _v3 before _results.
# "cumulative" is v1 with the cumulative performance and placement averages (CUMULATIVE_FEATURES), and
# "v3_cumulative" v3 with them; saved with _cumulative or _v3_cumulative before _results.
VARIANT_EXTRA = {"v1": ([], []), "v2": (FINALS_FEATURES, []), "v3": (FINALS_FEATURES, V3_FEATURES),
                 "cumulative": (CUMULATIVE_FEATURES, []),
                 "v3_cumulative": ([*FINALS_FEATURES, *CUMULATIVE_FEATURES], V3_FEATURES)}


def variant_table(table, variant):
    return table if variant == "v1" else table.replace("_results", f"_{variant}_results")
# The regularisation strengths tried (scikit-learn's C: smaller is stronger); the one with the
# lowest log-loss on the validation races is kept.
BT_C = (0.001, 0.01, 0.1, 1.0, 10.0, 100.0)
RESULTS_TABLE = "_bradley_results"


# ---- pairs --------------------------------------------------------------------------------------

def race_pairs(race, true_place):
    """Every pair of athletes in the same race where one finished ahead of the other, as row
    positions (ahead, behind). The rows must be grouped by race, in finishing order within each."""
    starts = np.flatnonzero(np.r_[True, race[1:] != race[:-1]])
    sizes = np.diff(np.r_[starts, len(race)])
    ahead, behind = [], []
    for n in np.unique(sizes):
        i, j = np.triu_indices(n, k=1)                 # every pair of places in a race of n athletes
        first = starts[sizes == n][:, None]            # where each such race starts
        ahead.append((first + i).ravel())
        behind.append((first + j).ravel())
    ahead, behind = np.concatenate(ahead), np.concatenate(behind)
    level = true_place[ahead] == true_place[behind]   # athletes sharing a place: neither finished ahead
    return ahead[~level], behind[~level]


# ---- the model ----------------------------------------------------------------------------------

class BradleyTerry:
    """Bradley-Terry model with athlete features: athlete i's strength is s_i = w . x_i, and
    P(i finishes ahead of j) = 1 / (1 + exp(-(s_i - s_j))).

    That is a logistic regression without an intercept on the difference of the two athletes'
    features, fitted on every pair of athletes in the training races by minimising log-loss (with
    an L2 penalty set by C). Missing values are filled with the training median, with an indicator
    column per feature saying it was missing, and every column is standardised, so each weight is
    per standard deviation of its feature."""

    def __init__(self, C=1.0):
        self.C = C

    def fit(self, X, race, true_place):
        self.prepare = make_pipeline(SimpleImputer(strategy="median", add_indicator=True), StandardScaler()).fit(X)
        Z = self.prepare.transform(X)
        ahead, behind = race_pairs(race, true_place)
        # Each pair in a random order, labelled 1 when its first athlete finished ahead, so both
        # labels are equally common and no intercept is needed.
        swap = np.random.default_rng(SEED).random(len(ahead)) < 0.5
        first, second = np.where(swap, behind, ahead), np.where(swap, ahead, behind)
        logit = LogisticRegression(C=self.C, fit_intercept=False, max_iter=2000)
        logit.fit(Z[first] - Z[second], (~swap).astype(int))
        self.weights = logit.coef_[0]
        self.pairs = len(ahead)
        return self

    def predict(self, X):
        """Each athlete's strength; the stronger athlete is predicted to finish ahead."""
        return self.prepare.transform(X) @ self.weights

    def pair_scores(self, X, race, true_place):
        """Log-loss over every pair of athletes in the races (the mean of -log P(the athlete who
        finished ahead does), as sklearn.metrics.log_loss), the share of pairs it puts in the right
        order (a tie in strength counts half), the Brier score of the head-to-head probabilities (the
        mean of (1 - P(the athlete who finished ahead does))^2, the same whichever athlete of the
        pair is asked about; 0.25 for guessing 50%), and the number of pairs."""
        s = self.predict(X)
        ahead, behind = race_pairs(race, true_place)
        margin = s[ahead] - s[behind]
        loss = np.logaddexp(0, -margin).mean()        # -log(1 / (1 + exp(-margin))), without overflow
        right = (margin > 0).mean() + 0.5 * (margin == 0).mean()
        brier = (1 - expit(margin)) ** 2
        return float(loss), float(right), float(brier.mean()), int(len(ahead))

    def coefficients(self, features):
        """Each feature's weight per standard deviation, and how much being missing changes the
        strength (the indicator's weight per unit, i.e. missing against the median filled in)."""
        names = self.prepare.get_feature_names_out()
        weights = dict(zip(names, self.weights))
        scale = dict(zip(names, self.prepare[-1].scale_))
        out = {}
        for f in features:
            indicator = f"missingindicator_{f}"
            out[f] = {"weight": float(weights[f]),
                      "missing": float(weights[indicator] / scale[indicator]) if indicator in weights else None}
        return out

    def shap_summary(self, X_background, X_test, features):
        """SHAP values of the strength (log-odds) with shap.LinearExplainer, each indicator's value
        added to its feature's."""
        names = list(self.prepare.get_feature_names_out())
        background = self.prepare.transform(
            X_background.sample(n=min(SHAP_ROWS, len(X_background)), random_state=SEED))
        sample = X_test.sample(n=min(SHAP_ROWS, len(X_test)), random_state=SEED)
        explainer = shap.LinearExplainer((self.weights, 0.0), shap.maskers.Independent(background))
        values = np.asarray(explainer.shap_values(self.prepare.transform(sample)))
        per_feature = np.column_stack([
            values[:, names.index(f)] + (values[:, names.index(f"missingindicator_{f}")]
                                         if f"missingindicator_{f}" in names else 0)
            for f in features])
        return summarise_shap(sample, per_feature, float(np.ravel(explainer.expected_value)[0]), features)


def pair_brier_scores(brier):
    """The head-to-head Brier score and its Brier skill score against guessing 50% for every pair
    (Brier 0.25; with each pair's two athletes as likely to be asked about, 50% is the base rate too)."""
    return {"pair_brier": brier, "pair_brier_skill": 1 - brier / 0.25}


def arrays(rows):
    """A split's race numbers and actual places, as the models take them."""
    return rows["race"].to_numpy(), rows["true_place"].to_numpy()


def bradley_terry(split, X, log):
    """Fit the Bradley-Terry model for each C in BT_C, keep the one with the lowest validation
    log-loss, and score and explain it on the test races."""
    train_set, valid_set, test = split["train"], split["valid"], split["test"]
    started = time.perf_counter()
    validation, best = {}, None
    for C in BT_C:
        model = BradleyTerry(C).fit(X["train"], *arrays(train_set))
        validation[str(C)] = model.pair_scores(X["valid"], *arrays(valid_set))[0]
        if best is None or validation[str(C)] < validation[str(best.C)]:
            best = model
    seconds = time.perf_counter() - started
    strength = best.predict(X["test"])
    loss, pair_accuracy, pair_brier, pairs = best.pair_scores(X["test"], *arrays(test))
    train_loss = best.pair_scores(X["train"], *arrays(train_set))[0]
    scores = {"C": best.C, "validation_log_loss": validation, "train_log_loss": train_loss,
              "log_loss": loss, "pair_accuracy": pair_accuracy, "test_pairs": pairs, "train_pairs": best.pairs,
              **pair_brier_scores(pair_brier), "fit_seconds": round(seconds, 1),
              **placement_scores(test, predicted_places(test["race"].to_numpy(), strength))}
    log(f"  {'Bradley-Terry':16} accuracy {scores['placement_accuracy']:.4f}  winner {scores['winner_accuracy']:.4f}"
        f"  log-loss {loss:.4f}  pairs right {pair_accuracy:.4f}  pair Brier {pair_brier:.4f}"
        f"  (C = {best.C}, {seconds:.0f} s)")
    return {
        "scores": scores,
        "coefficients": best.coefficients(FEATURES),
        "permutation": permutation(best, "ranking", test, X["test"], FEATURES),
        "shap": best.shap_summary(X["train"], X["test"], FEATURES),
    }


# ---- the run ------------------------------------------------------------------------------------

def run(fit=bradley_terry, table=RESULTS_TABLE, sample=None, save=True, log=print, variant="v1"):
    """Load the races from TRAIN_START on, run fit(split, X, log) on both feature sets and save the
    results to table (v2: its _v2 table). plackett_results.py runs its model through this too."""
    loaded, worked_out = VARIANT_EXTRA[variant]
    extra = [*loaded, *worked_out]
    table = variant_table(table, variant)
    if extra:
        # Before the race's conditions (wind, RoundStage, age, altitude), which stay last; in place,
        # so the other scripts' FEATURES (this list) change too.
        FEATURES[:] = [*BT_FEATURES[:-4], *extra, *BT_FEATURES[-4:]]
        log(f"{variant}: adding {', '.join(extra)}")
    url = os.environ.get("DATABASE_URL", "postgresql://sprint:sprint@localhost:5432/sprint")
    with psycopg.connect(url) as conn, psycopg.connect(make_conninfo(url, dbname=GLICKO_DB)) as glicko_conn:
        log(f"Loading {TABLE} and the Glicko ratings …")
        df = load(conn, glicko_conn, loaded)
        # The features use every earlier race, from 1948 on; only the races to predict start at TRAIN_START.
        before = before_the_race(df)
        if FINALS_FEATURES[0] in loaded:
            before = before.join(before_the_finals(df))
        if as_stored := [f for f in loaded if f not in FINALS_FEATURES]:
            # The cumulative averages use earlier races only: kept as stored.
            before = before.join(df[as_stored])
        if worked_out:
            # From the athlete's earlier races only, so the same in both feature sets.
            inputs = v3_inputs(df)
            before, df = before.join(inputs), df.join(inputs)
        data = races(df, sample)
        data = data[data["date"] >= TRAIN_START]
        log(f"{data['race'].nunique():,} races from {TRAIN_START[:4]}, {len(data):,} athletes in races")
        results = {
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sample": sample, "features": FEATURES, "variant": variant, "added_features": extra,
            "train_start": TRAIN_START, "train_end": TRAIN_END, "valid_end": VALID_END,
            "versions": {"scikit-learn": sklearn.__version__, "scipy": scipy.__version__, "shap": shap.__version__},
            "data": describe(data),
            "baselines": baselines(data, before),
            "feature_sets": {},
        }
        for key, features in (("before", before), ("stored", df)):
            log(f"Feature set: {key}")
            split = {name: data[data["split"] == name] for name in ("train", "valid", "test")}
            X = {name: features.loc[rows.index, FEATURES] for name, rows in split.items()}
            results["feature_sets"][key] = fit(split, X, log)
        results = _clean(results)
        if save:
            conn.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
                                 id bigserial PRIMARY KEY, created timestamptz NOT NULL DEFAULT now(),
                                 results jsonb NOT NULL)""")
            conn.execute(f"INSERT INTO {table} (results) VALUES (%s)", (Jsonb(results),))
            log(f"Saved to {table}")
    return results


def main(fit=bradley_terry, table=RESULTS_TABLE, description=__doc__):
    parser = argparse.ArgumentParser(description=description.splitlines()[0])
    parser.add_argument("--sample", type=float, help="use this fraction of the races (e.g. 0.1 for a quick run)")
    parser.add_argument("--no-save", action="store_true", help="print the results instead of saving them")
    parser.add_argument("--variant", default="v1", choices=VARIANT_EXTRA,
                        help="v1: the features above (default); v2: with the finals-only features too, saved to "
                             f"{variant_table(table, 'v2')}; v3: with those and the Bayesian model's inputs from "
                             f"earlier races too, saved to {variant_table(table, 'v3')}; cumulative and "
                             "v3_cumulative: v1 and v3 with the cumulative performance and placement averages too")
    args = parser.parse_args()
    results = run(fit, table, args.sample, save=not args.no_save, variant=args.variant)
    if args.no_save:
        print(json.dumps({k: v for k, v in results.items() if k != "feature_sets"}, indent=2))


if __name__ == "__main__":
    main()
