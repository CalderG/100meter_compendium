"""A small transformer over each race's field, tuned with Optuna, against LightGBM v3 w/ peaking.

Each race is a set of athletes. Every athlete's features go through an encoder (a 2-layer MLP to a
64-128 dimensional embedding); 2-4 transformer layers with 4 attention heads then let each athlete's
embedding attend to the rest of the field; and two heads read each athlete's final embedding:
  * a ranking score (higher is better), trained with a listwise loss: the Plackett-Luce negative
    log-likelihood of the actual finishing order, or ListNet (cross-entropy between the softmax of the
    scores and the softmax of the relevance, n - place), which Optuna chooses between;
  * the athlete's relative time (their time less the race's mean, in training SDs), trained with MSE.
The loss is ranking + reg_weight * regression; places are predicted from the ranking score alone.
There's no positional encoding, so the model treats a race's athletes as a set: the rows' stored
order (finishing order, as model_results.races() sorts them) can't leak into the predictions.

Data, split and scoring are model_results.py's, as LightGBM v3 w/ peaking's (lightgbm_v3.py
--peaking, "before the race" features): races with 2 or more athletes from 1980, trained on races to
2022, validated on 2023 and tested on 2024 on. The candidate features are that model's 38 (dart #68's,
V3_FEATURES and the PeakingAbility columns). Each goes in three ways: standardised on the training races,
less the race's mean of it (how the athlete compares with this field), and a 0/1 flag for missing
(missing values are 0 after standardising).

Feature selection: the candidates are ranked by their mutual information (information gain) with the
relative time, on training rows, each feature taken against the race's mean as the model sees it.
Optuna then picks how many of the top-ranked features to use (n_features) together with the network's
settings, so the number of features is chosen by validation accuracy rather than fixed in advance.

Tuning: Optuna's TPE sampler maximises placement accuracy on the 2023 validation races (as
lightgbm_tuning.py), each trial trained with early stopping on it, with the median pruner stopping
poor trials early. The best settings are refitted and scored on the test races (2024 on) with
model_results.py's placement_scores() and classification_scores(), and printed beside the latest
LightGBM v3 w/ peaking run (_lightgbm_v3_peaking_results).

With the test scores come the test races' championship finals (the transformer's predicted order, its
Plackett-Luce win and podium chances rescaled on the validation races, and LightGBM v3 w/ peaking's
predicted places, from a refit of it) and MEETS race by race against LightGBM.

The results go to the _small_transformer_results table, the Model Results page's "Small transformer"
tab, with the data summary, the simple baselines (random order, personal best, Glicko rating) and that
LightGBM run's scores to compare with. --from-json saves a finished run's --json file instead of training
(the data summary and baselines are worked out again, which takes minutes, not hours).

Run with:  docker compose run --rm models app.small_transformer_test
     or:   python -m app.small_transformer_test [--sample 0.1] [--trials 40] [--hours 3] [--json out.json] [--no-save]
     or:   python -m app.small_transformer_test --from-json out.json
"""
import argparse
import copy
import json
import os
import time
import warnings
from datetime import datetime, timezone

import numpy as np
import optuna
import pandas as pd
import psycopg
import sklearn
import torch
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from sklearn.feature_selection import mutual_info_regression
from torch import nn

from . import lightgbm_v3 as v3
from . import model_results as mr
from .plackett_results import RaceLayout, rescaled_pair, rescaling_of, win_and_podium

SEED = mr.SEED
# Championships compared race by race with LightGBM v3 w/ peaking on the tab, by competitionId.
MEETS = [(13075950, "2024 Kenyan Olympic Trials"), (13076570, "2024 US Olympic Trials"),
         (13079218, "2024 Olympic Games"), (13110717, "2025 US Championships"),
         (13112510, "2025 World Championships")]
RESULTS_TABLE = "_small_transformer_results"
BASELINE_TABLE = "_lightgbm_v3_peaking_results"
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://sprint:sprint@localhost:5432/sprint")
# LightGBM v3 w/ peaking's features, in its order (lightgbm_v3.with_added()).
CANDIDATES = [*mr.FEATURES[:-4], *mr.V3_FEATURES, *mr.PEAKING_COLUMNS, *mr.FEATURES[-4:]]
HEADS = 4
MAX_EPOCHS = 30
PATIENCE = 5                # epochs without a better validation accuracy before stopping
MI_ROWS = 60_000            # training rows the mutual information is estimated on
TARGET_CLIP = 5.0           # relative times beyond this many SDs are clipped (falls, walk-ins)
N_FEATURES = [8, 12, 16, 20, 24, 28, 32, len(CANDIDATES)]


# ---- data ---------------------------------------------------------------------------------------

def load_data(sample, log, with_features=True):
    """The races, the candidate features before each race (None without with_features), the features
    before the race (for the baselines) and the latest LightGBM v3 w/ peaking scores."""
    with psycopg.connect(DATABASE_URL) as conn, \
            psycopg.connect(make_conninfo(DATABASE_URL, dbname=mr.GLICKO_DB)) as glicko_conn:
        log(f"Loading {mr.TABLE} and the Glicko ratings …")
        df = mr.load(conn, glicko_conn, ())
        row = conn.execute(f"SELECT results FROM {BASELINE_TABLE} ORDER BY id DESC LIMIT 1").fetchone()
    baseline = row[0]["feature_sets"]["before"]["models"][0] if row else None
    data = mr.races(df, sample)
    data = data[data["date"] >= mr.TRAIN_START]
    log(f"{data['race'].nunique():,} races from {mr.TRAIN_START[:4]}, {len(data):,} athletes in races")
    before = mr.before_the_race(df)
    features = None
    if with_features:
        inputs = mr.v3_inputs(df).join(mr.peaking_inputs(df))
        features = before.join(inputs).loc[data.index, CANDIDATES].astype(float)
        features = features.replace([np.inf, -np.inf], np.nan)
    return data, features, before, baseline


def race_starts(race):
    """The first row of each race (rows sorted by race) and each race's size."""
    starts = np.r_[0, np.flatnonzero(np.diff(race)) + 1]
    return starts, np.diff(np.r_[starts, len(race)])


class Split:
    """One split's rows as model inputs: [standardised, less the race mean, missing] for every
    candidate, the relative-time target and true places; races grouped by size (buckets), so a batch
    of races of one size needs no padding."""

    def __init__(self, rows, values, mean, std, time_std):
        self.rows = rows
        self.race = rows["race"].to_numpy()
        self.place = rows["true_place"].to_numpy(np.float32)
        starts, sizes = race_starts(self.race)
        self.buckets = {int(n): starts[sizes == n][:, None] + np.arange(n) for n in np.unique(sizes)}
        z = (values - mean) / std
        centred = np.full_like(z, np.nan)
        for idx in self.buckets.values():
            v = z[idx]                                          # races, athletes, features
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)  # a race where a feature is all missing
                centred[idx] = v - np.nanmean(v, axis=1, keepdims=True)
        missing = np.isnan(z)
        self.X = np.concatenate([np.nan_to_num(z), np.nan_to_num(centred), missing], axis=1).astype(np.float32)
        result = rows["result"].to_numpy(float)
        relative = result - rows.groupby("race")["result"].transform("mean").to_numpy()
        self.target = np.clip(relative / time_std, -TARGET_CLIP, TARGET_CLIP).astype(np.float32)
        self.centred = centred


def columns(selected, k):
    """The input columns of the selected candidates (their three parts)."""
    sel = np.asarray(selected)
    return np.concatenate([sel, k + sel, 2 * k + sel])


def rank_features(train, log):
    """The candidates by their mutual information with the relative time, on a sample of training rows,
    each as the model's race-centred value (missing as 0, the race's mean)."""
    rng = np.random.default_rng(SEED)
    rows = rng.choice(len(train.target), size=min(MI_ROWS, len(train.target)), replace=False)
    X = np.nan_to_num(train.centred[rows])
    started = time.perf_counter()
    mi = mutual_info_regression(X, train.target[rows], n_neighbors=3, random_state=SEED)
    log(f"Mutual information on {len(rows):,} training rows ({time.perf_counter() - started:.0f} s)")
    order = np.argsort(-mi)
    return order, mi


# ---- model --------------------------------------------------------------------------------------

class RaceTransformer(nn.Module):
    def __init__(self, n_in, d_model, hidden, layers, ff, dropout):
        super().__init__()
        # The encoder: a 2-layer MLP from an athlete's features to their embedding.
        self.encoder = nn.Sequential(nn.Linear(n_in, hidden), nn.GELU(), nn.Dropout(dropout),
                                     nn.Linear(hidden, d_model))
        layer = nn.TransformerEncoderLayer(d_model, HEADS, ff, dropout, activation="gelu", batch_first=True,
                                           norm_first=True)
        # The field interaction: self-attention across the race's athletes, no positional encoding.
        self.field = nn.TransformerEncoder(layer, layers, enable_nested_tensor=False)
        self.norm = nn.LayerNorm(d_model)
        self.rank_head = nn.Linear(d_model, 1)
        self.time_head = nn.Linear(d_model, 1)

    def forward(self, x):                       # x: races, athletes, inputs
        h = self.norm(self.field(self.encoder(x)))
        return self.rank_head(h).squeeze(-1), self.time_head(h).squeeze(-1)


def plackett_luce_nll(score, place, generator):
    """The negative log-likelihood of the actual order under Plackett-Luce with strengths e^score, per
    place taken (the last athlete's term is 0). Athletes sharing a place are ordered at random."""
    noise = torch.rand(place.shape, generator=generator) * 1e-3
    order = torch.argsort(place + noise, dim=1)
    s = torch.gather(score, 1, order)
    remaining = torch.logcumsumexp(s.flip(1), dim=1).flip(1)    # log Σ_{j ≥ i} e^{s_j}
    return (remaining - s)[:, :-1].mean()


def listnet(score, place):
    """ListNet's top-one cross-entropy against softmax(relevance), relevance = field - place."""
    relevance = place.shape[1] - place
    target = torch.softmax(relevance, dim=1)
    return -(target * torch.log_softmax(score, dim=1)).sum(1).mean()


def batches(split, tokens, rng):
    """Batches of races of one size each, about `tokens` athletes per batch, in a random order."""
    out = []
    for n, idx in split.buckets.items():
        size = max(1, tokens // n)
        perm = rng.permutation(len(idx))
        out += [idx[perm[i:i + size]] for i in range(0, len(idx), size)]
    rng.shuffle(out)
    return out


@torch.no_grad()
def predict(model, split, cols, tokens=8192):
    model.eval()
    score = np.empty(len(split.race), np.float32)
    for n, idx in split.buckets.items():
        size = max(1, tokens // n)
        for i in range(0, len(idx), size):
            chunk = idx[i:i + size]
            s, _ = model(torch.from_numpy(split.X[chunk][:, :, cols]))
            score[chunk] = s.numpy()
    return score


def accuracy(split, score):
    places = mr.predicted_places(split.race, score.astype(float))
    return float((places == split.place).mean())


def train(params, order, splits, log=None, trial=None):
    """Fit one model with these settings, early-stopped on validation placement accuracy. Returns the
    model at its best epoch, that accuracy and the epoch."""
    torch.manual_seed(SEED)
    rng = np.random.default_rng(SEED)
    generator = torch.Generator().manual_seed(SEED)
    k = len(CANDIDATES)
    cols = columns(order[:params["n_features"]], k)
    d = params["d_model"]
    model = RaceTransformer(len(cols), d, d * params["hidden_mult"], params["layers"], d * params["ff_mult"],
                            params["dropout"])
    optimiser = torch.optim.AdamW(model.parameters(), lr=params["lr"], weight_decay=params["weight_decay"])
    train_split, valid = splits["train"], splits["valid"]
    best, best_epoch, best_state, waited = -1.0, 0, None, 0
    for epoch in range(1, MAX_EPOCHS + 1):
        model.train()
        started = time.perf_counter()
        for idx in batches(train_split, params["tokens"], rng):
            x = torch.from_numpy(train_split.X[idx][:, :, cols])
            place = torch.from_numpy(train_split.place[idx])
            target = torch.from_numpy(train_split.target[idx])
            score, rel_time = model(x)
            rank_loss = (plackett_luce_nll(score, place, generator) if params["rank_loss"] == "plackett_luce"
                         else listnet(score, place))
            loss = rank_loss + params["reg_weight"] * nn.functional.mse_loss(rel_time, target)
            optimiser.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimiser.step()
        acc = accuracy(valid, predict(model, valid, cols))
        if log:
            log(f"    epoch {epoch}: validation {acc:.4f} ({time.perf_counter() - started:.0f} s)")
        if acc > best:
            best, best_epoch, best_state, waited = acc, epoch, copy.deepcopy(model.state_dict()), 0
        else:
            waited += 1
        if trial is not None:
            trial.report(acc, epoch)
            if trial.should_prune():
                raise optuna.TrialPruned()
        if waited >= PATIENCE:
            break
    model.load_state_dict(best_state)
    return model, cols, best, best_epoch


def suggest(trial):
    return {
        "n_features": trial.suggest_categorical("n_features", N_FEATURES),
        "d_model": trial.suggest_categorical("d_model", [64, 96, 128]),
        "hidden_mult": trial.suggest_categorical("hidden_mult", [1, 2]),
        "layers": trial.suggest_int("layers", 2, 4),
        "ff_mult": trial.suggest_categorical("ff_mult", [2, 4]),
        "dropout": trial.suggest_float("dropout", 0.0, 0.3),
        "lr": trial.suggest_float("lr", 1e-4, 3e-3, log=True),
        "weight_decay": trial.suggest_float("weight_decay", 1e-6, 1e-2, log=True),
        "tokens": trial.suggest_categorical("tokens", [1024, 2048, 4096]),
        "rank_loss": trial.suggest_categorical("rank_loss", ["plackett_luce", "listnet"]),
        "reg_weight": trial.suggest_float("reg_weight", 0.03, 3.0, log=True),
    }


# A first trial with every feature and middle-of-the-range settings.
START = {"n_features": len(CANDIDATES), "d_model": 128, "hidden_mult": 2, "layers": 2, "ff_mult": 2, "dropout": 0.1,
         "lr": 1e-3, "weight_decay": 1e-4, "tokens": 2048, "rank_loss": "plackett_luce", "reg_weight": 0.3}


# ---- the run ------------------------------------------------------------------------------------

def comparison(model, cols, splits, data, features, log):
    """The test races' championship finals and MEETS, the transformer against LightGBM v3 w/ peaking.
    The transformer's scores are Plackett-Luce strengths (its ranking loss), so its win and podium chances
    are worked out as plackett_results.py's and rescaled on the validation races, as lightgbm_v3.py does.
    LightGBM v3 w/ peaking is refitted on the same rows (its fit is deterministic, so it's the saved run's
    model) for its predicted places."""
    valid, test = splits["valid"], splits["test"]
    v_place = valid.rows["true_place"].to_numpy()
    v_win, v_podium = win_and_podium(predict(model, valid, cols).astype(float), RaceLayout(valid.race, v_place))
    scale = rescaling_of(v_win, v_podium, valid.race, v_place, valid.rows["field"].to_numpy())
    t_place = test.rows["true_place"].to_numpy()
    score = predict(model, test, cols).astype(float)
    places = mr.predicted_places(test.race, score)
    win, podium = win_and_podium(score, RaceLayout(test.race, t_place))
    win, podium = rescaled_pair(win, podium, test.race, test.rows["field"].to_numpy(), scale)

    rows = {n: s.rows for n, s in splits.items()}
    X = {n: features.loc[s.index, CANDIDATES] for n, s in rows.items()}
    booster = v3.fit(rows, X, CANDIDATES, int(data["relevance"].max()))
    l_places = mr.predicted_places(test.race, booster.predict(X["test"]))
    log(f"LightGBM v3 w/ peaking refitted: test placement accuracy {(l_places == t_place).mean():.4f}")
    with psycopg.connect(DATABASE_URL) as conn:
        people = mr.athletes_named(conn, test.rows["_row_id"])

    finals = mr.championship_finals(test.rows, np.ones(len(score), bool), score, places, win, podium, people)
    lightgbm_place = dict(zip(zip(test.race.tolist(), test.rows["athleteId"].tolist()), l_places.astype(int).tolist()))
    for f in finals:
        for a in f["athletes"]:
            a["lightgbm"] = lightgbm_place[(f["race"], a["athleteId"])]

    meet = pd.to_numeric(test.rows["competitionId"], errors="coerce").to_numpy()
    table = test.rows.assign(t=places.astype(int), l=l_places.astype(int), meet=meet).join(people, on="_row_id")
    meets = []
    for meet_id, label in MEETS:
        m = table[table["meet"] == meet_id]
        if m.empty:
            continue
        races = [{"date": str(g["date"].iloc[0]), "round": g["Round"].iloc[0],
                  "athletes": [{"name": a["name"], "country": a["country"], "time": float(a["result"]),
                                "place": int(a["true_place"]), "transformer": int(a["t"]), "lightgbm": int(a["l"])}
                               for _, a in g.iterrows()]}
                 for _, g in m.sort_values(["date", "race", "true_place"]).groupby("race", sort=False)]
        meets.append({"label": label, "venue": m["venue"].iloc[0], "races": races})
    return {"finals": finals, "meets": meets}


def prepare(sample, log):
    """The data, features, splits and the latest LightGBM v3 w/ peaking scores."""
    data, features, before, baseline = load_data(sample, log)
    train_rows = data["split"] == "train"
    values = features.to_numpy()
    mean = np.nanmean(values[train_rows.to_numpy()], axis=0)
    std = np.nanstd(values[train_rows.to_numpy()], axis=0)
    std = np.where(np.isfinite(std) & (std > 0), std, 1.0)
    mean = np.where(np.isfinite(mean), mean, 0.0)
    tr = data[train_rows]
    time_std = float((tr["result"] - tr.groupby("race")["result"].transform("mean")).std())
    splits = {}
    for name in ("train", "valid", "test"):
        mask = (data["split"] == name).to_numpy()
        splits[name] = Split(data[mask], values[mask], mean, std, time_std)
    log(f"Relative time SD on the training races: {time_std:.3f} s")
    return data, features, before, baseline, splits


def run(sample=None, n_trials=40, hours=3.0, log=print):
    torch.set_num_threads(os.cpu_count())
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    data, features, before, baseline, splits = prepare(sample, log)

    order, mi = rank_features(splits["train"], log)
    log("Features by mutual information with the relative time:")
    for rank, i in enumerate(order, 1):
        log(f"  {rank:2d}. {CANDIDATES[i]:45s} {mi[i]:.4f}")

    started = time.perf_counter()

    def objective(trial):
        params = suggest(trial)
        t0 = time.perf_counter()
        _, _, best, epoch = train(params, order, splits, trial=trial)
        trial.set_user_attr("epoch", epoch)
        log(f"  trial {trial.number}: validation {best:.4f} (epoch {epoch}, {time.perf_counter() - t0:.0f} s) "
            f"{params}")
        return best

    def time_limit(study, trial):
        if time.perf_counter() - started >= hours * 3600:
            log(f"  stopped at the {hours:g}-hour limit")
            study.stop()

    sampler = optuna.samplers.TPESampler(seed=SEED, n_startup_trials=8, multivariate=True)
    pruner = optuna.pruners.MedianPruner(n_startup_trials=5, n_warmup_steps=3)
    study = optuna.create_study(direction="maximize", sampler=sampler, pruner=pruner)
    study.enqueue_trial(START)
    log(f"Optuna: up to {n_trials} trials, {hours:g} h")
    study.optimize(objective, n_trials=n_trials, callbacks=[time_limit])
    complete = [t for t in study.trials if t.state == optuna.trial.TrialState.COMPLETE]
    pruned = sum(t.state == optuna.trial.TrialState.PRUNED for t in study.trials)
    by_k = {}
    for t in complete:
        k = t.params["n_features"]
        by_k[k] = max(by_k.get(k, 0.0), t.value)
    log(f"{len(complete)} trials finished, {pruned} pruned, {(time.perf_counter() - started) / 60:.0f} min")

    best_params = {**study.best_trial.params}
    log(f"Refitting the best trial ({study.best_trial.number}): {best_params}")
    model, cols, valid_acc, epoch = train(best_params, order, splits, log=log)
    test = splits["test"]
    score = predict(model, test, cols).astype(float)
    places = mr.predicted_places(test.race, score)
    scores = {**mr.placement_scores(test.rows, places), "classification": mr.classification_scores(test.rows, places, score),
              "valid_accuracy": valid_acc, "epoch": epoch}
    r = {
        "params": best_params, "features": [CANDIDATES[i] for i in order[:best_params["n_features"]]],
        "mi_ranking": [(CANDIDATES[i], float(mi[i])) for i in order], "best_by_n_features": dict(sorted(by_k.items())),
        "trials": len(study.trials), "complete": len(complete), "pruned": pruned,
        "parameters": sum(p.numel() for p in model.parameters()),
        "transformer": scores, "baseline": baseline, "minutes": round((time.perf_counter() - started) / 60, 1),
        **comparison(model, cols, splits, data, features, log),
    }
    return r, data, before


def refit_comparison(r, sample, log):
    """For a --json file saved without the finals and MEETS: refit its best settings (the fit is
    deterministic, so it's the same model) and work them out. Returns them with the data and features
    before the race."""
    torch.set_num_threads(os.cpu_count())
    data, features, before, _, splits = prepare(sample, log)
    order = np.array([CANDIDATES.index(f) for f, _ in r["mi_ranking"]])
    log(f"Refitting the saved best settings: {r['params']}")
    model, cols, _, _ = train(r["params"], order, splits)
    test = splits["test"]
    accuracy_now = accuracy(test, predict(model, test, cols))
    log(f"Test placement accuracy {accuracy_now:.4f} (saved {r['transformer']['placement_accuracy']:.4f})")
    return comparison(model, cols, splits, data, features, log), data, before


def saved_results(r, data, before, sample, created):
    """A run's results as saved for the Model Results page: as the LightGBM v3 runs' (data, baselines,
    feature_sets), with the transformer's search and feature selection beside them."""
    return mr._clean({
        "created": created, "sample": sample, "features": r["features"], "candidates": CANDIDATES,
        "train_start": mr.TRAIN_START, "train_end": mr.TRAIN_END, "valid_end": mr.VALID_END,
        "versions": {"torch": torch.__version__, "optuna": optuna.__version__, "scikit-learn": sklearn.__version__},
        "data": mr.describe(data), "baselines": mr.baselines(data, before),
        "search": {"n_features": N_FEATURES, "max_epochs": MAX_EPOCHS, "patience": PATIENCE, "heads": HEADS,
                   "mi_rows": MI_ROWS, "target_clip": TARGET_CLIP},
        "transformer": {k: r[k] for k in ("params", "mi_ranking", "best_by_n_features", "trials", "complete",
                                          "pruned", "parameters", "minutes")},
        # The settings the comparison's LightGBM v3 w/ peaking refit used (comparison() fits with v3.fit).
        "lightgbm_params": v3.DART_68,
        # The transformer's test scores, and the LightGBM v3 w/ peaking run they're compared with; the
        # championship finals and MEETS race by race.
        "feature_sets": {"before": {"models": [r["transformer"]], "lightgbm_v3_peaking": r["baseline"],
                                    "finals": r.get("finals"), "meets": r.get("meets")}},
    })


def save(results, log):
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(f"""CREATE TABLE IF NOT EXISTS {RESULTS_TABLE} (
                            id bigserial PRIMARY KEY, created timestamptz NOT NULL DEFAULT now(),
                            results jsonb NOT NULL)""")
        conn.execute(f"INSERT INTO {RESULTS_TABLE} (results) VALUES (%s)", (Jsonb(results),))
    log(f"Saved to {RESULTS_TABLE}")


def report(r):
    t, b = r["transformer"], r["baseline"]

    def pct(v):
        return "—" if v is None else f"{100 * v:.2f}%"

    rows = [("Placement accuracy", t["placement_accuracy"], b and b["placement_accuracy"]),
            ("Winner accuracy", t["winner_accuracy"], b and b["winner_accuracy"]),
            ("Podium precision (races of 4+)", t["classification"]["podium"]["precision"],
             b and b["classification"]["podium"]["precision"]),
            ("Whole race right", t["order_accuracy"], b and b["order_accuracy"]),
            ("Validation accuracy (2023)", t["valid_accuracy"], b and b["valid_accuracy"])]
    rows += [(f"Placement, {k} athletes", t["by_field_size"][k], b and b["by_field_size"].get(k))
             for k in ("2", "3", "4–5", "6–8", "9+")]
    rows += [(f"Winner, {k} athletes", t["winner_by_field_size"][k], b and b.get("winner_by_field_size", {}).get(k))
             for k in t["winner_by_field_size"]]
    rows += [(f"Placement, {c}", t["by_championship"][c], b and b["by_championship"].get(c))
             for c in ("NC", "OG", "WC", "OT", "Other")]
    print(f"\n{'Metric':34s} {'Transformer':>12s} {'LightGBM v3 w/ peaking':>24s}")
    for name, a, c in rows:
        print(f"{name:34s} {pct(a):>12s} {pct(c):>24s}")
    print(f"{'Place MAE':34s} {t['place_mae']:12.3f} {b['place_mae'] if b else float('nan'):24.3f}")
    print(f"\nBest settings: {r['params']}\nFeatures ({len(r['features'])}): {r['features']}")
    print(f"Best validation accuracy by number of features: {r['best_by_n_features']}")
    print(f"{r['complete']} trials finished, {r['pruned']} pruned; {r['parameters']:,} parameters; {r['minutes']} min")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sample", type=float, help="use this fraction of the races (e.g. 0.1 for a quick run)")
    parser.add_argument("--trials", type=int, default=40, help="the most Optuna trials")
    parser.add_argument("--hours", type=float, default=3.0, help="stop starting trials after this many hours")
    parser.add_argument("--json", help="also write the results to this JSON file")
    parser.add_argument("--no-save", action="store_true", help=f"print the results without saving them to {RESULTS_TABLE}")
    parser.add_argument("--from-json", help="don't train: save this finished run's --json file (with --sample as it was run)")
    args = parser.parse_args()
    log = lambda s: print(s, flush=True)                                       # noqa: E731
    if args.from_json:
        with open(args.from_json, encoding="utf-8") as f:
            r = json.load(f)
        created = datetime.fromtimestamp(os.path.getmtime(args.from_json), timezone.utc).isoformat(timespec="seconds")
        if "meets" in r:
            data, _, before, _ = load_data(args.sample, log, with_features=False)
        else:                                   # saved before the finals and MEETS were added: refit for them
            extra, data, before = refit_comparison(r, args.sample, log)
            r.update(extra)
        report(r)
        save(saved_results(r, data, before, args.sample, created), log)
        return
    r, data, before = run(args.sample, args.trials, args.hours, log=log)
    report(r)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(r, f, indent=1, default=float)
    if not args.no_save:
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        save(saved_results(r, data, before, args.sample, created), log)


if __name__ == "__main__":
    main()
