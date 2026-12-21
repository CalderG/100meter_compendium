"""Tuning the LightGBM models of model_results.py (regression and lambdarank) with Optuna.

The data, the "before the race" features, the time split and the scoring are model_results.py's. Each
trial fits a model on the training races with one set of settings and is scored on the validation
races' placement accuracy (the share of athletes whose predicted place is their actual place), the
number the search maximises. The test races play no part in choosing: each trial's test accuracy is
recorded only to show how far the validation gains carry over, and the chosen settings are reported on
the test races.

What's searched (SEARCH below): the tree settings num_leaves, min_data_in_leaf, feature_fraction,
lambda_l1, lambda_l2, min_gain_to_split, path_smooth and max_bin; the row sampling (bagging with its
bagging_fraction, or GOSS with its top_rate and other_rate); linear_tree (with linear_lambda) and
extra_trees; and monotone constraints (model_results.py's MONOTONE: none, "times" or "times + rating", with
monotone_constraints_method and monotone_penalty), only when linear_tree is off: LightGBM accepts them with
linear trees but doesn't keep them (the constraints govern the splits, and each leaf's linear model can slope
the other way), as a test of LightGBM 4.7 showed. Each boosting type is its own study, so each gets a full
search of its own:
  * gbdt: plain gradient boosting, at model_results.py's learning rate (0.05), with early stopping;
  * dart: drops a random share of the earlier trees (drop_rate) while fitting each new one. Early
    stopping doesn't work with it (dropping changes the earlier trees' outputs), so the number of trees
    and the learning rate are searched too;
  * rf: a random forest (each tree fitted to the original targets, the forest's average the
    prediction), with early stopping. LightGBM's rf needs bagging, so it has no GOSS.
Each study starts from model_results.py's settings (with dart's and rf's own on top), then 20 random
trials, then Optuna's TPE sampler (multivariate, grouped, so the settings that only exist for some
choices are handled). The fitted model with model_results.py's settings exactly is the "current"
reference. Every fit is deterministic (DETERMINISTIC), so a trial and a refit of it score the same, and
each study's time limit is kept by perf_counter, not the wall clock, which jumps when the computer sleeps.

The results go to the _lightgbm_tuning_results table, the Model Results page's "LightGBM Tuning
Results" tab: for each approach the best trial and the best with each choice of boosting type,
sampling, linear_tree and extra_trees, scored on the test races; every trial's settings and scores;
and Optuna's fANOVA importance of each setting within each study.

Run with:  docker compose run --rm models app.lightgbm_tuning
     or:   python -m app.lightgbm_tuning [--sample 0.1] [--trials 0.1] [--approaches ranking] [--no-save]
"""
import argparse
import json
import os
import time
import warnings
from datetime import datetime, timezone

import lightgbm
import numpy as np
import optuna
import psycopg
import sklearn
from optuna.importance import FanovaImportanceEvaluator, get_param_importances
from optuna.samplers import TPESampler
from optuna.trial import FixedTrial, TrialState
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from sklearn.metrics import mean_absolute_error, mean_squared_error

from . import model_results as mr

RESULTS_TABLE = "_lightgbm_tuning_results"
FEATURES = mr.FEATURES
SEED = mr.SEED
APPROACHES = ("regression", "ranking")
LEARNING_RATE = 0.05        # model_results.py's, for gbdt (rf doesn't use one; dart's is searched)
# Trials per study (one per boosting type and approach), and the most time each may take (s).
TRIALS = {"gbdt": 400, "dart": 100, "rf": 150}
TIMEOUT = {"gbdt": 3600, "dart": 3600, "rf": 1800}
STARTUP_TRIALS = 20         # random trials before TPE takes over
PROGRESS_EVERY = 10         # log every this many trials
MAX_BINS = [15, 31, 63, 127, 255, 511, 1023]
# The lower end of the log-scaled penalties: effectively 0 (the LightGBM default).
TINY = 1e-8
# Every fit the same from run to run. With linear_tree, LightGBM's multithreaded fits otherwise differ by
# up to 0.2 points of validation accuracy between identical runs (the order its threads' sums are added
# up in), which dart's dropping amplifies, and a search over hundreds of trials would pick out lucky
# runs. A fixed thread count, deterministic mode and column-wise histograms (LightGBM otherwise picks
# row- or column-wise by timing both) make them repeatable.
DETERMINISTIC = {"deterministic": True, "force_col_wise": True, "num_threads": os.cpu_count()}

# model_results.py's LightGBM settings, exactly: the "current" reference.
CURRENT = {"boosting": "gbdt", "num_leaves": 63, "min_data_in_leaf": 50, "feature_fraction": 0.8,
           "lambda_l1": 0.0, "lambda_l2": 0.0, "min_gain_to_split": 0.0, "path_smooth": 0.0, "max_bin": 255,
           "linear_tree": False, "extra_trees": False, "data_sample_strategy": "bagging",
           "bagging_fraction": 0.8, "bagging_freq": 1, "monotone": "none"}
# The same as each study's first trial (TINY for the zeros, which a log scale can't hold), with
# LightGBM's defaults for dart's own settings and 400 trees.
START = {"num_leaves": 63, "min_data_in_leaf": 50, "feature_fraction": 0.8, "lambda_l1": TINY, "lambda_l2": TINY,
         "min_gain_to_split": TINY, "path_smooth": TINY, "max_bin": 255, "linear_tree": False,
         "extra_trees": False, "data_sample_strategy": "bagging", "bagging_fraction": 0.8, "monotone": "none"}
MONOTONE_METHODS = ["basic", "intermediate", "advanced"]
START_DART = {"num_iterations": 400, "learning_rate": 0.1, "drop_rate": 0.1}

# What's searched, for the page: (setting, range, scale, which trials have it).
SEARCH = [
    ("num_leaves", "7 to 255", "log", "all"),
    ("min_data_in_leaf", "5 to 1,000", "log", "all"),
    ("feature_fraction", "0.3 to 1.0", "linear", "all"),
    ("lambda_l1", "0 to 10", "log, from 1e-8", "all"),
    ("lambda_l2", "0 to 10", "log, from 1e-8", "all"),
    ("min_gain_to_split", "0 to 10", "log, from 1e-8", "all"),
    ("path_smooth", "0 to 100", "log, from 1e-8", "all"),
    ("max_bin", ", ".join(map(str, MAX_BINS)), "choice", "all"),
    ("data_sample_strategy", "bagging, goss", "choice", "gbdt and dart (rf: bagging)"),
    ("bagging_fraction", "0.3 to 1.0 (rf: to 0.95), every tree", "linear", "bagging"),
    ("top_rate", "0.05 to 0.5", "linear", "goss: the share of rows with the largest gradients kept"),
    ("other_rate", "0.02 to 0.5", "linear", "goss: the share of the other rows sampled"),
    ("linear_tree", "off, on", "choice", "all"),
    ("linear_lambda", "0 to 10", "log, from 1e-8", "linear_tree on"),
    ("extra_trees", "off, on", "choice", "all"),
    ("monotone", ", ".join(mr.MONOTONE), "choice",
     "linear_tree off (LightGBM doesn't keep the constraints with linear trees)"),
    ("monotone_constraints_method", ", ".join(MONOTONE_METHODS), "choice", "monotone constraints on"),
    ("monotone_penalty", "0 to 3", "linear", "monotone constraints on: no constrained splits in the first that many levels"),
    ("num_iterations", "100 to 1,200, in 50s", "linear", "dart (gbdt and rf: early stopping)"),
    ("learning_rate", "0.02 to 0.6", "log", "dart (gbdt: 0.05)"),
    ("drop_rate", "0.02 to 0.3", "linear", "dart"),
]
# The choices compared as alternatives: each value's best trial is scored on the test races.
ALTERNATIVES = (("boosting", ("gbdt", "dart", "rf")), ("data_sample_strategy", ("bagging", "goss")),
                ("linear_tree", (False, True)), ("extra_trees", (False, True)),
                # Among the trials without linear trees only (the others have no monotone choice).
                ("monotone", tuple(mr.MONOTONE)), ("monotone_constraints_method", tuple(MONOTONE_METHODS)))


def suggest(trial, boosting):
    """One trial's LightGBM settings. With a FixedTrial of a finished trial's params, that trial's settings."""
    p = {"boosting": boosting,
         "num_leaves": trial.suggest_int("num_leaves", 7, 255, log=True),
         "min_data_in_leaf": trial.suggest_int("min_data_in_leaf", 5, 1000, log=True),
         "feature_fraction": trial.suggest_float("feature_fraction", 0.3, 1.0),
         "lambda_l1": trial.suggest_float("lambda_l1", TINY, 10.0, log=True),
         "lambda_l2": trial.suggest_float("lambda_l2", TINY, 10.0, log=True),
         "min_gain_to_split": trial.suggest_float("min_gain_to_split", TINY, 10.0, log=True),
         "path_smooth": trial.suggest_float("path_smooth", TINY, 100.0, log=True),
         "max_bin": trial.suggest_categorical("max_bin", MAX_BINS),
         "linear_tree": trial.suggest_categorical("linear_tree", [False, True]),
         "extra_trees": trial.suggest_categorical("extra_trees", [False, True])}
    # LightGBM's random forest samples rows by bagging only.
    strategy = "bagging" if boosting == "rf" else trial.suggest_categorical("data_sample_strategy", ["bagging", "goss"])
    p["data_sample_strategy"] = strategy
    if strategy == "bagging":
        p["bagging_fraction"] = trial.suggest_float("bagging_fraction", 0.3, 0.95 if boosting == "rf" else 1.0)
        p["bagging_freq"] = 1
    else:
        p["top_rate"] = trial.suggest_float("top_rate", 0.05, 0.5)
        p["other_rate"] = trial.suggest_float("other_rate", 0.02, 0.5)
    if p["linear_tree"]:
        p["linear_lambda"] = trial.suggest_float("linear_lambda", TINY, 10.0, log=True)
    else:
        # Monotone constraints only without linear trees, which LightGBM accepts but doesn't keep them with.
        p["monotone"] = trial.suggest_categorical("monotone", list(mr.MONOTONE))
        if p["monotone"] != "none":
            p["monotone_constraints_method"] = trial.suggest_categorical("monotone_constraints_method",
                                                                         MONOTONE_METHODS)
            p["monotone_penalty"] = trial.suggest_float("monotone_penalty", 0.0, 3.0)
    if boosting == "dart":
        # The previous search's best trials sat at the old upper limits (0.3, 800 trees), so both were widened.
        p["num_iterations"] = trial.suggest_int("num_iterations", 100, 1200, step=50)
        p["learning_rate"] = trial.suggest_float("learning_rate", 0.02, 0.6, log=True)
        p["drop_rate"] = trial.suggest_float("drop_rate", 0.02, 0.3)
    # The bottom of a log scale is 0: even 1e-8 isn't quite (a min_gain_to_split of 1e-8 changes lambdarank's trees).
    return {k: 0.0 if isinstance(v, float) and v <= TINY else v for k, v in p.items()}


class Splits:
    """The training, validation and test races with their features, and LightGBM Datasets of them,
    one per approach, max_bin and linear_tree (the settings fixed when a Dataset is built)."""

    def __init__(self, data, before):
        self.rows = {n: data[data["split"] == n] for n in ("train", "valid", "test")}
        self.X = {n: before.loc[r.index, FEATURES] for n, r in self.rows.items()}
        self.race = {n: r["race"].to_numpy() for n, r in self.rows.items()}
        self.group = {n: r.groupby("race", sort=False).size().to_numpy() for n, r in self.rows.items()}
        self.max_label = int(data["relevance"].max())
        self._datasets = {}

    def label(self, approach, split):
        return self.rows[split]["result" if approach == "regression" else "relevance"].to_numpy()

    def datasets(self, approach, max_bin, linear_tree):
        key = (approach, max_bin, linear_tree)
        if key not in self._datasets:
            # feature_pre_filter off, so one Dataset serves every min_data_in_leaf.
            params = {"max_bin": max_bin, "linear_tree": linear_tree, "feature_pre_filter": False, "verbose": -1}
            ranking = approach == "ranking"
            train = lightgbm.Dataset(self.X["train"], self.label(approach, "train"), params=params,
                                     group=self.group["train"] if ranking else None, free_raw_data=False)
            valid = lightgbm.Dataset(self.X["valid"], self.label(approach, "valid"), params=params, reference=train,
                                     group=self.group["valid"] if ranking else None, free_raw_data=False)
            self._datasets[key] = (train, valid)
        return self._datasets[key]

    def predict(self, split, approach, booster, trees):
        """The model's predictions for a split, and the places they give."""
        prediction = booster.predict(self.X[split], num_iteration=trees)
        return prediction, mr.predicted_places(self.race[split], mr.higher_is_better(approach, prediction))

    def accuracy(self, split, approach, booster, trees):
        _, places = self.predict(split, approach, booster, trees)
        return float((places == self.rows[split]["true_place"].to_numpy()).mean())


def fit(params, approach, splits):
    """Fit one LightGBM model; gbdt and rf stop when the validation races stop improving (RMSE, or NDCG@3
    for ranking, as model_results.py), dart runs its num_iterations. Returns the model and its trees."""
    params = dict(params)
    rounds = params.pop("num_iterations", mr.MAX_TREES)
    # The monotone choice as LightGBM takes it: a direction per feature, in FEATURES' order.
    signs = mr.monotone_signs(params.pop("monotone", "none"), approach)
    if signs:
        params["monotone_constraints"] = [signs.get(f, 0) for f in FEATURES]
    train, valid = splits.datasets(approach, params["max_bin"], params["linear_tree"])
    full = {"learning_rate": LEARNING_RATE, **params, "seed": SEED, "verbose": -1, **DETERMINISTIC}
    if approach == "regression":
        full |= {"objective": "regression", "metric": "rmse"}
    else:
        full |= {"objective": "lambdarank", "label_gain": list(range(splits.max_label + 1)),
                 "metric": "ndcg", "ndcg_eval_at": [3]}
    if params["boosting"] == "dart":
        booster = lightgbm.train(full, train, num_boost_round=rounds)
        return booster, booster.current_iteration()
    booster = lightgbm.train(full, train, num_boost_round=rounds, valid_sets=[valid],
                             callbacks=[lightgbm.early_stopping(mr.EARLY_STOP, verbose=False)])
    return booster, booster.best_iteration or booster.current_iteration()


def evaluate(params, approach, splits):
    """Fit with these settings and score the model on the test races as model_results.py does."""
    started = time.perf_counter()
    booster, trees = fit(params, approach, splits)
    seconds = time.perf_counter() - started
    test = splits.rows["test"]
    prediction, places = splits.predict("test", approach, booster, trees)
    score = mr.higher_is_better(approach, prediction)
    out = {"params": params, "trees": int(trees), "fit_seconds": round(seconds, 1),
           "valid_accuracy": splits.accuracy("valid", approach, booster, trees),
           **mr.placement_scores(test, places), "classification": mr.classification_scores(test, places, score)}
    if approach == "regression":
        out["rmse"] = float(np.sqrt(mean_squared_error(test["result"], prediction)))
        out["mae"] = float(mean_absolute_error(test["result"], prediction))
    return out


def run_study(approach, boosting, splits, n_trials, timeout, log):
    """One Optuna study: the boosting type's settings searched on validation placement accuracy."""
    def objective(trial):
        params = suggest(trial, boosting)
        started = time.perf_counter()
        booster, trees = fit(params, approach, splits)
        trial.set_user_attr("seconds", round(time.perf_counter() - started, 1))
        trial.set_user_attr("trees", int(trees))
        # Recorded only, never used to choose: how the trial does on the test races.
        trial.set_user_attr("test_accuracy", splits.accuracy("test", approach, booster, trees))
        return splits.accuracy("valid", approach, booster, trees)

    def progress(study, trial):
        done = len(study.trials)
        if done % PROGRESS_EVERY == 0 or done == n_trials:
            best = study.best_trial if any(t.state == TrialState.COMPLETE for t in study.trials) else None
            seconds = [t.user_attrs["seconds"] for t in study.trials if "seconds" in t.user_attrs]
            log(f"    {approach} {boosting}: {done} trials (median {np.median(seconds) if seconds else 0:.0f} s), "
                "best validation accuracy " + (f"{best.value:.4f} (trial {best.number})" if best else "—"))

    started = time.perf_counter()

    def time_limit(study, trial):
        # Optuna's own timeout is by the wall clock, which jumps ahead when the computer sleeps (a
        # 60-minute timeout once stopped a study after 62 s of work); perf_counter doesn't count the sleep.
        if time.perf_counter() - started >= timeout:
            log(f"    {approach} {boosting}: stopped at the {timeout // 60}-minute limit")
            study.stop()

    offset = APPROACHES.index(approach) * 10 + ("gbdt", "dart", "rf").index(boosting)
    sampler = TPESampler(seed=SEED + offset, n_startup_trials=STARTUP_TRIALS, multivariate=True, group=True)
    study = optuna.create_study(direction="maximize", sampler=sampler, study_name=f"{approach}-{boosting}")
    study.enqueue_trial({**START, **(START_DART if boosting == "dart" else {})})
    study.optimize(objective, n_trials=n_trials, callbacks=[progress, time_limit],
                   catch=(lightgbm.basic.LightGBMError,))
    seconds = time.perf_counter() - started

    trials = [{"study": boosting, "number": t.number, "state": t.state.name, "params": t.params,
               "valid_accuracy": t.value, "test_accuracy": t.user_attrs.get("test_accuracy"),
               "trees": t.user_attrs.get("trees"), "seconds": t.user_attrs.get("seconds"),
               "error": t.system_attrs.get("fail_reason")} for t in study.trials]
    complete = [t for t in study.trials if t.state == TrialState.COMPLETE]
    try:
        # fANOVA: how much of the variation in validation accuracy each setting explains, over the
        # settings every finished trial has.
        importance = {k: float(v) for k, v in
                      get_param_importances(study, evaluator=FanovaImportanceEvaluator(seed=SEED)).items()}
    except (RuntimeError, ValueError) as e:
        importance, log_note = {}, str(e)
        log(f"    no setting importance for {approach} {boosting}: {log_note}")
    return {"trials": trials, "seconds": round(seconds, 1), "n_complete": len(complete),
            "n_failed": sum(t.state == TrialState.FAIL for t in study.trials),
            "importance": importance}


def run_approach(approach, splits, scale, log):
    log(f"{approach}: model_results.py's settings")
    current = evaluate(CURRENT, approach, splits)
    log(f"  current: validation {current['valid_accuracy']:.4f}, test {current['placement_accuracy']:.4f} "
        f"({current['trees']} trees)")
    studies = {}
    for boosting in TRIALS:
        n = max(2, round(TRIALS[boosting] * scale))
        log(f"  {boosting}: up to {n} trials, {TIMEOUT[boosting] // 60} min")
        studies[boosting] = run_study(approach, boosting, splits, n, TIMEOUT[boosting], log)

    # Every finished trial, with the settings it ran with (boosting and, for rf, its bagging included).
    finished = [t | {"settings": suggest(FixedTrial(t["params"]), t["study"])}
                for s in studies.values() for t in s["trials"] if t["state"] == "COMPLETE"]
    evaluated = {}

    def scored(t):
        key = f"{t['study']}#{t['number']}"
        if key not in evaluated:
            # The refit should score exactly as the trial did (the fits are deterministic); kept to show it.
            evaluated[key] = evaluate(t["settings"], approach, splits) | {
                "study": t["study"], "number": t["number"], "trial_valid_accuracy": t["valid_accuracy"]}
            if evaluated[key]["valid_accuracy"] != t["valid_accuracy"]:
                log(f"  refit of {key} differs: validation {evaluated[key]['valid_accuracy']:.5f} "
                    f"against {t['valid_accuracy']:.5f} in the study")
        return key

    best = scored(max(finished, key=lambda t: t["valid_accuracy"]))
    alternatives = []
    for option, values in ALTERNATIVES:
        for value in values:
            among = [t for t in finished if t["settings"].get(option) == value]
            if not among:
                alternatives.append({"option": option, "value": value, "trials": 0})
                continue
            top = max(among, key=lambda t: t["valid_accuracy"])
            alternatives.append({"option": option, "value": value, "trials": len(among), "best": scored(top),
                                 "median_valid": float(np.median([t["valid_accuracy"] for t in among]))})
    b = evaluated[best]
    log(f"  best: {b['study']} trial {b['number']}: validation {b['valid_accuracy']:.4f}, "
        f"test {b['placement_accuracy']:.4f} ({b['trees']} trees)")
    return {"current": current, "best": best, "evaluated": evaluated, "alternatives": alternatives,
            "studies": studies}


def run(sample=None, scale=1.0, save=True, log=print, approaches=APPROACHES):
    warnings.filterwarnings("ignore", category=optuna.exceptions.ExperimentalWarning)
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    url = os.environ.get("DATABASE_URL", "postgresql://sprint:sprint@localhost:5432/sprint")
    with psycopg.connect(url) as conn, psycopg.connect(make_conninfo(url, dbname=mr.GLICKO_DB)) as glicko_conn:
        log(f"Loading {mr.TABLE} and the Glicko ratings …")
        df = mr.load(conn, glicko_conn)
        data = mr.races(df, sample)
        data = data[data["date"] >= mr.TRAIN_START]
        log(f"{data['race'].nunique():,} races from {mr.TRAIN_START[:4]}, {len(data):,} athletes in races")
        before = mr.before_the_race(df)
        splits = Splits(data, before)
        started = time.perf_counter()
        results = {
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sample": sample, "trial_scale": scale, "features": FEATURES,
            "train_start": mr.TRAIN_START, "train_end": mr.TRAIN_END, "valid_end": mr.VALID_END,
            "versions": {"lightgbm": lightgbm.__version__, "optuna": optuna.__version__,
                         "scikit-learn": sklearn.__version__},
            "data": mr.describe(data), "baselines": mr.baselines(data, before),
            "search": {"space": SEARCH, "trials": TRIALS, "timeout": TIMEOUT, "startup_trials": STARTUP_TRIALS,
                       "learning_rate": LEARNING_RATE, "max_trees": mr.MAX_TREES, "early_stop": mr.EARLY_STOP,
                       "current": CURRENT},
            "feature_sets": {"before": {"approaches": {a: run_approach(a, splits, scale, log) for a in approaches}}},
        }
        results["seconds"] = round(time.perf_counter() - started)
        results = mr._clean(results)
        if save:
            conn.execute(f"""CREATE TABLE IF NOT EXISTS {RESULTS_TABLE} (
                                id bigserial PRIMARY KEY, created timestamptz NOT NULL DEFAULT now(),
                                results jsonb NOT NULL)""")
            conn.execute(f"INSERT INTO {RESULTS_TABLE} (results) VALUES (%s)", (Jsonb(results),))
            log(f"Saved to {RESULTS_TABLE}")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sample", type=float, help="use this fraction of the races (e.g. 0.1 for a quick run)")
    parser.add_argument("--trials", type=float, default=1.0,
                        help="scale the number of trials per study (e.g. 0.1 for a quick run)")
    parser.add_argument("--no-save", action="store_true", help="print a summary instead of saving the results")
    parser.add_argument("--approaches", nargs="+", choices=APPROACHES, default=list(APPROACHES),
                        help="tune only these (e.g. --approaches ranking); the tab then shows only them")
    args = parser.parse_args()
    results = run(args.sample, args.trials, save=not args.no_save, approaches=tuple(args.approaches))
    if args.no_save:
        for approach, r in results["feature_sets"]["before"]["approaches"].items():
            print(approach, json.dumps({k: {kk: vv for kk, vv in v.items() if kk in ("study", "number", "valid_accuracy",
                                                                                      "placement_accuracy", "trees")}
                                        for k, v in r["evaluated"].items()}, indent=1))


if __name__ == "__main__":
    main()
