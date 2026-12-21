"""LightGBM v3: the best LightGBM model on the test races (lightgbm_tuning.py's ranking trial dart #68,
48.13% placement accuracy) with the Bayesian model's inputs from the athlete's earlier races added.

The settings are dart #68's exactly (DART_68: lambdarank, dart boosting, 550 trees, GOSS, extra trees and
monotone constraints on the times and rating, ...), fitted deterministically as in lightgbm_tuning.py, on
model_results.py's data, split and scoring. The added features are model_results.py's V3_FEATURES
(v3_inputs()): SlowRaces (log(1 + the races more than 0.30 s over their best before them)), Consistency
(the log SD of their last 10 time-corrected results), Home (1 when the race is in their country),
CoastHistory (how much slower they've run, against their best, in earlier heats, quarterfinals and
semifinals than in earlier finals) and CoastHistory_Round (that times how early the round is). They go
before the race's conditions; RoundStage is already one of those. The new features get no monotone
constraint.

Both feature sets are run ("before the race" and "as stored"; the added features are worked out from
earlier races in both). In each, the model is fitted twice: with dart #68's features (the reference,
which reproduces the tuning's score) and with the added ones, and the second is scored and explained as
the Gradient boosting tab's models are (placement and classification scores, permutation importance and
split gain).

The model with the added features also gets win and podium probabilities, as the Plackett-Luce model's
(plackett_results.py): lambdarank fits P(i ahead of j) = 1 / (1 + exp(-(s_i - s_j))) on the score
differences, so its scores are taken as Plackett-Luce strengths: P(i wins) = e^s_i / the race's sum of
e^s, and P(i in the top 3) summed exactly over who takes the places in front. They're rescaled (Platt
scaling) on the 2023 validation races, and scored by the Brier score, log-loss and calibration. With them,
each championship final in the test races (model_results.py's championship_finals) is saved with its
athletes' scores, predicted places and probabilities beside the actual results.

The results go to the _lightgbm_v3_results table, the Model Results page's "LightGBM v3" tab; with
--champs, to _lightgbm_v3_champs_results, its "LightGBM v3 w/ champs" tab (the same run, kept apart so
the first tab stays as it was).

With --cumulative, the added features are model_results.py's CUMULATIVE_FEATURES (the cumulative
performance and placement averages of the season's earlier races and finals) instead of V3_FEATURES,
kept as stored in both feature sets since they use earlier races only; saved to
_lightgbm_v3_cumulative_results.

With --peaking, model_results.py's 14 PeakingAbility columns (PEAKING_COLUMNS: how the athlete's earlier
championship finals compared with their season going into them, by seven measures, each raw and
time-corrected, as a weighted mean over the years with weight e^(-0.5 years ago)) are added after
V3_FEATURES; they use earlier finals only, so they're the same in both feature sets. Saved to
_lightgbm_v3_peaking_results, the "LightGBM v3 w/ peaking" tab.

With --interactions, as --peaking with model_results.py's INTERACTION_FEATURES added after the
PeakingAbility columns: products of two features (e.g. PerformanceMovingAverage_Time-Corrected *
LastRaceDays), each from the feature set's own values, so "before the race" uses earlier races only. They
get no monotone constraint. Saved to _lightgbm_v3_interactions_results, the "LightGBM v3 w/ interactions" tab.

Run with:  docker compose run --rm models app.lightgbm_v3 [--cumulative | --champs | --peaking | --interactions]
     or:   python -m app.lightgbm_v3 [--sample 0.1] [--no-save] [--cumulative | --champs | --peaking | --interactions]
"""
import argparse
import json
import os
import time
from datetime import datetime, timezone

import lightgbm
import numpy as np
import psycopg
import sklearn
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from . import model_results as mr
from .bradley_results import arrays
from .plackett_results import RaceLayout, rescaled_pair, rescaling_of, scored_probabilities, win_and_podium

RESULTS_TABLE = "_lightgbm_v3_results"
SOURCE = "lightgbm_tuning.py, ranking, dart trial 68"
# dart #68's settings, as saved in _lightgbm_tuning_results.
DART_68 = {
    "boosting": "dart", "num_iterations": 550, "learning_rate": 0.27355420847798106,
    "drop_rate": 0.02233940430351419, "num_leaves": 12, "min_data_in_leaf": 744,
    "feature_fraction": 0.8938906286185531, "lambda_l1": 1.3389917892322707, "lambda_l2": 3.784403178401414,
    "min_gain_to_split": 0.00038043356954085947, "path_smooth": 0.0000005115033258646672, "max_bin": 511,
    "linear_tree": False, "extra_trees": True, "data_sample_strategy": "goss",
    "top_rate": 0.4179715381810366, "other_rate": 0.260835429341315,
    "monotone": "times + rating", "monotone_constraints_method": "advanced",
    "monotone_penalty": 0.6592122305348559,
}
# lightgbm_tuning.py's: every fit the same from run to run.
DETERMINISTIC = {"deterministic": True, "force_col_wise": True, "num_threads": os.cpu_count()}
# dart #68's features (model_results.py's), and the same with V3_FEATURES before the race's conditions.
REFERENCE_FEATURES = list(mr.FEATURES)
FEATURES = [*mr.FEATURES[:-4], *mr.V3_FEATURES, *mr.FEATURES[-4:]]
CUMULATIVE_TABLE = "_lightgbm_v3_cumulative_results"
CHAMPS_TABLE = "_lightgbm_v3_champs_results"
PEAKING_TABLE = "_lightgbm_v3_peaking_results"
INTERACTIONS_TABLE = "_lightgbm_v3_interactions_results"
KEY = "LightGBM ranking"


def with_added(added):
    """dart #68's features with these added before the race's conditions."""
    return [*mr.FEATURES[:-4], *added, *mr.FEATURES[-4:]]


def fit(split, X, features, max_label):
    """Fit dart #68's settings on the training races with these features (dart runs all its trees;
    there's no early stopping). Returns the booster."""
    params = dict(DART_68)
    rounds = params.pop("num_iterations")
    signs = mr.monotone_signs(params.pop("monotone"), "ranking")
    params["monotone_constraints"] = [signs.get(f, 0) for f in features]
    train_set = split["train"]
    dataset = lightgbm.Dataset(X["train"][features], train_set["relevance"].to_numpy(),
                               group=train_set.groupby("race", sort=False).size().to_numpy(),
                               params={"max_bin": params["max_bin"], "linear_tree": False,
                                       "feature_pre_filter": False, "verbose": -1})
    full = {**params, "seed": mr.SEED, "verbose": -1, **DETERMINISTIC, "objective": "lambdarank",
            "label_gain": list(range(max_label + 1)), "metric": "ndcg", "ndcg_eval_at": [3]}
    return lightgbm.train(full, dataset, num_boost_round=rounds)


def accuracy(rows, score):
    places = mr.predicted_places(rows["race"].to_numpy(), score)
    return float((places == rows["true_place"].to_numpy()).mean())


def scores_of(booster, split, X, features, seconds):
    """Test scores as model_results.py's, and the validation accuracy."""
    test = split["test"]
    score = booster.predict(X["test"][features])
    places = mr.predicted_places(test["race"].to_numpy(), score)
    return {"algorithm": "LightGBM", "approach": "ranking", "trees": booster.current_iteration(),
            "fit_seconds": round(seconds, 1), "valid_accuracy": accuracy(split["valid"], booster.predict(X["valid"][features])),
            **mr.placement_scores(test, places), "classification": mr.classification_scores(test, places, score)}


class Model:
    """A booster with a predict() of the features in order, for mr.permutation() (scikit-learn's
    permutation_importance asks for a fit() too, which it never calls)."""

    def __init__(self, booster):
        self.booster = booster

    def fit(self, *_):
        return self

    def predict(self, X):
        return self.booster.predict(X)


def probabilities_and_finals(booster, split, X, features, people):
    """The win and podium probabilities from the booster's scores as Plackett-Luce strengths, rescaled on
    the validation races and scored on the test races; and the test races' championship finals."""
    valid, test = split["valid"], split["test"]
    v_race, v_place = arrays(valid)
    v_win, v_podium = win_and_podium(booster.predict(X["valid"][features]), RaceLayout(v_race, v_place))
    scale = rescaling_of(v_win, v_podium, v_race, v_place, valid["field"].to_numpy())
    race, true_place = arrays(test)
    field = test["field"].to_numpy()
    score = booster.predict(X["test"][features])
    win, podium = win_and_podium(score, RaceLayout(race, true_place))
    probabilities = scored_probabilities(win, podium, race, true_place, field, scale)
    places = mr.predicted_places(race, score)
    # Every athlete counts as seen: the trees treat an athlete new to the training races like any other.
    finals = mr.championship_finals(test, np.ones(len(test), bool), score, places,
                                    *rescaled_pair(win, podium, race, field, scale), people)
    return probabilities, finals


def run_feature_set(data, features, max_label, log, all_features=FEATURES, people=None):
    split = {name: data[data["split"] == name] for name in ("train", "valid", "test")}
    X = {name: features.loc[rows.index, all_features] for name, rows in split.items()}
    out = {}
    for name, used in (("reference", REFERENCE_FEATURES), ("v3", all_features)):
        started = time.perf_counter()
        booster = fit(split, X, used, max_label)
        scores = scores_of(booster, split, X, used, time.perf_counter() - started)
        log(f"  {'dart #68' if name == 'reference' else 'dart #68 + added':16} accuracy {scores['placement_accuracy']:.4f}"
            f"  winner {scores['winner_accuracy']:.4f}  validation {scores['valid_accuracy']:.4f}"
            f"  ({scores['fit_seconds']:.0f} s)")
        out[name] = (booster, scores)
    booster, scores = out["v3"]
    gain = np.asarray(booster.feature_importance(importance_type="gain"), dtype=float)
    probabilities, finals = probabilities_and_finals(booster, split, X, all_features, people)
    log(f"  win Brier {probabilities['win']['brier']:.4f} (skill {probabilities['win']['brier_skill']:.3f})"
        f"  podium Brier {probabilities['podium']['brier']:.4f} (skill {probabilities['podium']['brier_skill']:.3f})"
        f"  {len(finals)} championship finals")
    return {
        "models": [scores],
        "reference": out["reference"][1],
        "probabilities": probabilities,
        "finals": finals,
        "permutation": {KEY: mr.permutation(Model(booster), "ranking", split["test"], X["test"], all_features)},
        "gain": {KEY: dict(zip(all_features, (gain / gain.sum()).tolist()))},
        "shap": {},
    }


def run(sample=None, save=True, log=print, cumulative=False, champs=False, peaking=False, interactions=False):
    url = os.environ.get("DATABASE_URL", "postgresql://sprint:sprint@localhost:5432/sprint")
    peaking = peaking or interactions                   # the interactions run is the peaking run plus them
    added = (mr.CUMULATIVE_FEATURES if cumulative else
             [*mr.V3_FEATURES, *mr.PEAKING_COLUMNS, *(mr.INTERACTION_FEATURES if interactions else [])] if peaking
             else mr.V3_FEATURES)
    features_used = with_added(added)
    table = (CUMULATIVE_TABLE if cumulative else CHAMPS_TABLE if champs else INTERACTIONS_TABLE if interactions
             else PEAKING_TABLE if peaking else RESULTS_TABLE)
    with psycopg.connect(url) as conn, psycopg.connect(make_conninfo(url, dbname=mr.GLICKO_DB)) as glicko_conn:
        log(f"Loading {mr.TABLE} and the Glicko ratings …")
        df = mr.load(conn, glicko_conn, mr.CUMULATIVE_FEATURES if cumulative else ())
        data = mr.races(df, sample)
        data = data[data["date"] >= mr.TRAIN_START]
        log(f"{data['race'].nunique():,} races from {mr.TRAIN_START[:4]}, {len(data):,} athletes in races")
        before = mr.before_the_race(df)
        # The cumulative averages use earlier races only, so they're as stored in both feature sets; the
        # v3 inputs are worked out from earlier races.
        inputs = df[mr.CUMULATIVE_FEATURES] if cumulative else mr.v3_inputs(df)
        if peaking:
            inputs = inputs.join(mr.peaking_inputs(df))
        results = {
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sample": sample, "features": features_used, "reference_features": REFERENCE_FEATURES,
            "added_features": added, "source": SOURCE,
            "variant": ("v3_cumulative" if cumulative else "v3_interactions" if interactions
                        else "v3_peaking" if peaking else "v3"),
            "interactions": [list(pair) for pair in mr.INTERACTIONS] if interactions else None,
            "params": DART_68,
            "train_start": mr.TRAIN_START, "train_end": mr.TRAIN_END, "valid_end": mr.VALID_END,
            "versions": {"lightgbm": lightgbm.__version__, "scikit-learn": sklearn.__version__},
            "data": mr.describe(data), "baselines": mr.baselines(data, before),
            "feature_sets": {},
        }
        max_label = int(data["relevance"].max())
        people = mr.athletes_named(conn, data.loc[data["split"] == "test", "_row_id"])
        stored = df if cumulative else df.join(inputs)      # df already holds the cumulative columns
        for key, features in (("before", before.join(inputs)), ("stored", stored)):
            log(f"Feature set: {key}")
            if interactions:
                features = features.join(mr.interaction_inputs(features))
            results["feature_sets"][key] = run_feature_set(data, features, max_label, log, features_used, people)
        results = mr._clean(results)
        if save:
            conn.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
                                id bigserial PRIMARY KEY, created timestamptz NOT NULL DEFAULT now(),
                                results jsonb NOT NULL)""")
            conn.execute(f"INSERT INTO {table} (results) VALUES (%s)", (Jsonb(results),))
            log(f"Saved to {table}")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sample", type=float, help="use this fraction of the races (e.g. 0.1 for a quick run)")
    parser.add_argument("--no-save", action="store_true", help="print the scores instead of saving them")
    parser.add_argument("--cumulative", action="store_true",
                        help=f"add the cumulative performance and placement averages instead of the v3 inputs, "
                             f"saved to {CUMULATIVE_TABLE}")
    parser.add_argument("--champs", action="store_true",
                        help=f"save to {CHAMPS_TABLE} (the \"LightGBM v3 w/ champs\" tab) instead of {RESULTS_TABLE}")
    parser.add_argument("--peaking", action="store_true",
                        help=f"add the PeakingAbility columns after the v3 inputs, saved to {PEAKING_TABLE} "
                             f"(the \"LightGBM v3 w/ peaking\" tab)")
    parser.add_argument("--interactions", action="store_true",
                        help=f"as --peaking with the interaction features added, saved to {INTERACTIONS_TABLE} "
                             f"(the \"LightGBM v3 w/ interactions\" tab)")
    args = parser.parse_args()
    if args.cumulative + args.champs + args.peaking + args.interactions > 1:
        parser.error("--cumulative, --champs, --peaking and --interactions save to different tables; pick one")
    results = run(args.sample, save=not args.no_save, cumulative=args.cumulative, champs=args.champs,
                  peaking=args.peaking, interactions=args.interactions)
    if args.no_save:
        print(json.dumps({k: {"reference": fs["reference"]["placement_accuracy"],
                              "v3": fs["models"][0]["placement_accuracy"]}
                          for k, fs in results["feature_sets"].items()}, indent=2))


if __name__ == "__main__":
    main()
