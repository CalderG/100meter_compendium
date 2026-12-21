"""The Model Results page: the latest results of LightGBM v3 w/ peaking (app/lightgbm_v3.py --peaking,
saved in _lightgbm_v3_peaking_results), laid out for model_results.html, and its script's source with its
syntax coloured. The layouts for the removed tabs (tuning_view, linear_view, bayesian_view, bart_view)
are still here but unused; their scripts (catboost_tuning.py, ridge_reg_results.py, bayesian_results.py,
bart_model.py) were deleted.

The site doesn't import the scripts (their libraries are only in the models image); it reads the
files as text.
"""
import io
import keyword
import math
import tokenize
from collections import namedtuple
from pathlib import Path

import psycopg
from markupsafe import Markup, escape

from .db import connection

# args: what the script is run with for this tab, after the module; section: the heading the tab is
# grouped under in the tab bar (none: the first group, without a heading).
Model = namedtuple("Model", "label table script about args section", defaults=("", ""))
CUMULATIVE_SECTION = "Model Results with cumulative performance and placement averages"
_CUMULATIVE_ABOUT = ("with the cumulative performance and placement averages added: the mean time, time-corrected time "
                     "and place of every earlier race of the season, and the mean time and place of every earlier final "
                     "of the season. Trained on the races from 1980 on.")
# The page's tabs, in order: ?model= picks one. LightGBM v3 w/ peaking, w/ interactions and the LightGBM tuning are shown;
# the other models' tabs were removed (their results tables and scripts are untouched).
MODELS = {
    "lightgbm_v3_peaking": Model("LightGBM v3 w/ peaking", "_lightgbm_v3_peaking_results", "lightgbm_v3.py",
                                 "LightGBM v3 with 14 peaking-ability features added: how each athlete's earlier "
                                 "championship finals compared with their season going into them, by seven measures "
                                 "(season best, top 3, form, median, z-score, percentile, previous round), each raw and "
                                 "time-corrected, recent years weighted most. With win and podium probabilities and the "
                                 "championship finals in the test races. Trained on the races from 1980 on.",
                                 "--peaking"),
    "lightgbm_v3_interactions": Model("LightGBM v3 w/ interactions", "_lightgbm_v3_interactions_results",
                                      "lightgbm_v3.py",
                                      "LightGBM v3 w/ peaking with interactions between features added, each the "
                                      "product of two: recent time-corrected form and season best against days since "
                                      "the last race, Glicko rating against the round, and form against age. Trained "
                                      "on the races from 1980 on.",
                                      "--interactions"),
    "small_transformer": Model("Small transformer", "_small_transformer_results", "small_transformer_test.py",
                               "A small transformer over each race's field (PyTorch): a 2-layer MLP encodes each "
                               "athlete, 2-4 transformer layers with 4 attention heads compare them with the rest of "
                               "the race, and a ranking head (Plackett-Luce or ListNet) is trained with a relative-time "
                               "regression head. Its settings and the number of features (ranked by information gain) "
                               "are tuned with Optuna. Compared with LightGBM v3 w/ peaking. \"Before the race\" "
                               "features only."),
    "lightgbm_tuning": Model("LightGBM Tuning Results", "_lightgbm_tuning_results", "lightgbm_tuning.py",
                             "LightGBM's settings searched with Optuna, one study per boosting type (gbdt, dart, rf), "
                             "each trial scored on the validation races' placement accuracy: the best trial, the best "
                             "of each choice, the top trials and each setting's importance. \"Before the race\" "
                             "features only.",
                             "--approaches ranking"),
    # Not a model: the write-up (report.py renders updated_report/calder_sprint_report_dec2026.md). No table or script.
    "report": Model("Placement Prediction Report", "", "", ""),
}
DEFAULT_MODEL = "lightgbm_v3_peaking"
# The pages that show a document rather than a model's saved results: the report is /models itself, with
# no tab bar; the model tabs are at /models/tabs.
REPORTS = ("report",)
# /models/tabs' tab bar, in order: (heading, [tab keys]); the report isn't one of them.
SECTIONS = [(s, [k for k, m in MODELS.items() if m.section == s and k not in REPORTS])
            for s in dict.fromkeys(m.section for k, m in MODELS.items() if k not in REPORTS)]
# The tabs that show the boosted models' and the Bayesian model's results.
BOOSTED = ("boosted", "boosted_v2", "lightgbm_v3", "lightgbm_v3_champs", "lightgbm_v3_peaking", "lightgbm_v3_interactions",
           "lightgbm_v3_cumulative")
BAYESIAN = ("bayesian", "bayesian_v2", "bayesian_v3", "bayesian_v3b")
# The tuning tabs (LightGBM's and CatBoost's): "before the race" features only.
TUNINGS = ("lightgbm_tuning", "catboost_tuning")
# The small transformer's tab (small_transformer_test.py): "before the race" features only.
TRANSFORMERS = ("small_transformer",)
# The tabs with one feature set ("before the race"), so no feature-set buttons.
ONE_SET = TUNINGS + TRANSFORMERS
# The Bayesian model's covariates as the page names them, in the script's order.
BAYES_COVARIATES = (("LastRaceDays", "days since last race"), ("ageDuringResult", "age, age²"),
                    ("PerformanceMovingAverage_Time-Corrected", "moving average"),
                    ("PlacementAverage", "placement average"), ("PreviousPlacement", "previous placement"),
                    ("Sub10Rate-Time-Corrected-Seasonal", "seasonal sub-10 rate"), ("RacesRun", "races run"),
                    ("PerformanceCumulativeAverage", "season's average time"),
                    ("PerformanceCumulativeAverage_Time-Corrected", "season's average time (time-corrected)"),
                    ("PlacementCumulativeAverage", "season's average place"),
                    ("PerformanceCumulativeAverage_Finals", "season's average time in finals"),
                    ("PlacementCumulativeAverage_Finals", "season's average place in finals"))
FEATURE_SETS = {
    "before": ("Before the race", "Every feature from the athlete's earlier races only."),
    "stored": ("As stored", "The columns as they are in the table; several include the race being predicted."),
}
ALGORITHMS = ("XGBoost", "CatBoost", "LightGBM")
APPROACH_LABELS = {"regression": "Regression (predicted times)", "ranking": "Learning to rank"}
OBJECTIVES = {
    ("XGBoost", "regression"): "reg:squarederror", ("XGBoost", "ranking"): "rank:pairwise",
    ("CatBoost", "regression"): "RMSE", ("CatBoost", "ranking"): "YetiRank",
    ("LightGBM", "regression"): "regression (L2)", ("LightGBM", "ranking"): "lambdarank",
}

# The SHAP summary plots: size in px, and the labels' column.
PLOT_W, LABEL_W, ROW_H, PLOT_PAD = 560, 220, 20, 14
# Field sizes in order (the saved JSON keeps its keys sorted as text, which puts 9+ before 4–5).
FIELD_SIZES = ("2", "3", "4–5", "6–8", "9+")
# Winner accuracy's field sizes (model_results.py's WINNER_FIELD_SIZES): each up to 8, then 9+.
WINNER_FIELD_SIZES = ("2", "3", "4", "5", "6", "7", "8", "9+")
# The championship table's columns, in this order, by their competition code.
CHAMPIONSHIPS = (("NC", "National Championships"), ("OG", "Olympic Games"), ("WC", "World Championships"),
                 ("OT", "Olympic Trials"), ("Other", "All other races"))


def model_of_script(script):
    """The MODELS key of a script's file name, or None."""
    return next((key for key, m in MODELS.items() if m.script and m.script == script), None)


def latest(model):
    """(results, saved at) of a model's latest run, or (None, None) when it hasn't been run."""
    try:
        with connection() as conn:
            row = conn.execute(f"SELECT results, created FROM {MODELS[model].table} ORDER BY id DESC LIMIT 1").fetchone()
    except psycopg.errors.UndefinedTable:
        return None, None
    return (row["results"], row["created"]) if row else (None, None)


def source_text(model):
    return Path(__file__).with_name(MODELS[model].script).read_text(encoding="utf-8")


def highlighted_source(model):
    """A model's script as HTML: comments and docstrings, strings, keywords and numbers in spans."""
    source = source_text(model)
    starts = [0]
    for line in source.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    string_types = {tokenize.STRING, *(getattr(tokenize, n) for n in ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END")
                                       if hasattr(tokenize, n))}
    out, done, previous = [], 0, tokenize.NEWLINE
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        kind = None
        if tok.type == tokenize.COMMENT:
            kind = "c"
        elif tok.type == tokenize.STRING and tok.string.startswith('"""') and previous in (
                tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT):
            kind = "c"                          # a docstring reads as a comment
        elif tok.type in string_types:
            kind = "s"
        elif tok.type == tokenize.NUMBER:
            kind = "n"
        elif tok.type == tokenize.NAME and keyword.iskeyword(tok.string):
            kind = "k"
        if tok.type not in (tokenize.NL, tokenize.COMMENT):
            previous = tok.type
        if kind:
            start = starts[tok.start[0] - 1] + tok.start[1]
            end = starts[tok.end[0] - 1] + tok.end[1]
            out += [escape(source[done:start]), Markup(f'<span class="py-{kind}">'), escape(source[start:end]),
                    Markup("</span>")]
            done = end
    out.append(escape(source[done:]))
    return Markup("").join(out)


def _order(features, values_by_model):
    """Features by their mean value over the models, largest first."""
    def mean(f):
        vals = [v[f] for v in values_by_model.values() if v.get(f) is not None]
        return sum(vals) / len(vals) if vals else -math.inf
    return sorted(features, key=mean, reverse=True)


def _table(features, values_by_model, scale_max=None):
    """Rows of (feature, [(value, bar width %)]) for a feature-by-model table with bars."""
    order = _order(features, values_by_model)
    top = scale_max or max((v for m in values_by_model.values() for v in m.values() if v is not None), default=0) or 1
    return [(f, [(m.get(f), max(0.0, min(100.0, 100 * (m.get(f) or 0) / top))) for m in values_by_model.values()])
            for f in order]


def _shap_plot(summary, features):
    """One regression model's SHAP summary plot: a row per feature (largest mean |SHAP| first) with
    a dot per test athlete at their SHAP value, coloured by the feature's value."""
    order = sorted(features, key=lambda f: summary["features"][f]["mean_abs"], reverse=True)
    values = sorted(p[0] for f in order for p in summary["features"][f]["points"])
    # The x range covers the middle 99% of the points, so a few outliers don't squash the rest.
    lo, hi = values[int(0.005 * len(values))], values[int(0.995 * len(values)) - 1]
    span = max(abs(lo), abs(hi)) or 1
    width = PLOT_W - LABEL_W - 2 * PLOT_PAD

    def x(v):
        return LABEL_W + PLOT_PAD + (max(-span, min(span, v)) + span) / (2 * span) * width

    rows = []
    for i, f in enumerate(order):
        info = summary["features"][f]
        y0 = ROW_H * (i + 0.5)
        dots = []
        for k, (value, pct) in enumerate(info["points"]):
            # Spread the dots over the row's height; the same spread every time the page is drawn.
            jitter = ((k * 0.6180339887) % 1 - 0.5) * (ROW_H - 6)
            level = "qn" if pct is None else f"q{min(4, int(pct * 5))}"
            dots.append((round(x(value), 1), round(y0 + jitter, 1), level))
        direction = info["direction"]
        rows.append({"feature": f, "y": y0, "dots": dots, "mean_abs": info["mean_abs"],
                     "direction": None if direction is None or abs(direction) < 0.1 else
                     ("slower" if direction > 0 else "faster")})
    ticks = [(round(x(t), 1), t) for t in (-span, -span / 2, 0, span / 2, span)]
    return {"rows": rows, "height": ROW_H * len(order) + 34, "width": PLOT_W, "zero": round(x(0), 1),
            "ticks": ticks, "plot_left": LABEL_W + PLOT_PAD, "plot_right": PLOT_W - PLOT_PAD,
            "axis_y": ROW_H * len(order) + 4}


def view(results, feature_set):
    """Everything model_results.html shows for one feature set."""
    fs = results["feature_sets"][feature_set]
    features = results["features"]
    models = [{**m, "key": f"{m['algorithm']} {m['approach']}", "objective": OBJECTIVES.get((m["algorithm"], m["approach"])),
               "approach_label": APPROACH_LABELS[m["approach"]]}
              for m in sorted(fs["models"], key=lambda m: (m["approach"] != "ranking", ALGORITHMS.index(m["algorithm"])))]
    keys = [m["key"] for m in models]
    # Permutation importance in percentage points of placement accuracy lost.
    permutation = {k: {f: fs["permutation"][k][f][0] * 100 for f in features} for k in keys}
    permutation_std = {k: {f: fs["permutation"][k][f][1] * 100 for f in features} for k in keys}
    gain = {k: {f: fs["gain"][k][f] * 100 for f in features} for k in keys}
    shap_models = [a for a in ALGORITHMS if a in fs["shap"]]
    shap_mean = {a: {f: fs["shap"][a]["features"][f]["mean_abs"] for f in features} for a in shap_models}
    probabilities = fs.get("probabilities")
    return {
        # LightGBM v3's dart #68 fitted without the added features, beside it.
        "reference": fs.get("reference"),
        # LightGBM v3's win and podium probabilities (its scores as Plackett-Luce strengths) and championship
        # finals; runs before they were added have neither.
        "probabilities": probabilities,
        "calibration_plots": {kind: _calibration_plot(probabilities[kind]["calibration"],
                                                      probabilities.get("unscaled", {}).get(kind, {}).get("calibration"))
                              for kind in ("win", "podium")} if probabilities else None,
        "finals": _finals(fs.get("finals")),
        "models": models, "model_keys": keys, "field_sizes": FIELD_SIZES, "championships": CHAMPIONSHIPS,
        "winner_field_sizes": WINNER_FIELD_SIZES,
        "permutation": _table(features, permutation), "permutation_std": permutation_std,
        "gain": _table(features, gain),
        "shap_models": shap_models, "shap_table": _table(features, shap_mean),
        "shap_plots": {a: _shap_plot(fs["shap"][a], features) for a in shap_models},
        "shap_base": {a: fs["shap"][a]["base"] for a in shap_models},
        "shap_direction": {a: {f: fs["shap"][a]["features"][f]["direction"] for f in features} for a in shap_models},
    }


def linear_view(results, feature_set):
    """Everything model_results.html shows for the Bradley-Terry, Plackett-Luce or ridge model (one
    number per athlete, a weighted sum of their features) on one feature set: its scores, the
    penalties tried, its permutation importance, weights and SHAP values, the Plackett-Luce and
    ridge models' win and podium probabilities, and the ridge model's championship finals."""
    fs = results["feature_sets"][feature_set]
    features = results["features"]
    scores = fs["scores"]
    weights = fs["coefficients"]
    top_weight = max(abs(w["weight"]) for w in weights.values()) or 1
    probabilities = fs.get("probabilities")
    return {
        "field_sizes": FIELD_SIZES, "championships": CHAMPIONSHIPS, "scores": scores,
        # Bradley-Terry picks scikit-learn's C (smaller is a stronger penalty), the others a penalty.
        "chosen": scores["C"] if "C" in scores else scores["penalty"],
        "validation": sorted((float(c), loss) for c, loss in
                             (scores.get("validation_log_loss") or scores["validation_rmse"]).items()),
        "permutation": _table(features, {"lm": {f: fs["permutation"][f][0] * 100 for f in features}}),
        "permutation_std": {f: fs["permutation"][f][1] * 100 for f in features},
        # By the size of the weight, either sign first; the bar is as long as |weight|.
        "weights": [(f, w["weight"], math.exp(w["weight"]), w["missing"], 100 * abs(w["weight"]) / top_weight)
                    for f, w in sorted(weights.items(), key=lambda kv: -abs(kv[1]["weight"]))],
        "shap_table": _table(features, {"lm": {f: fs["shap"]["features"][f]["mean_abs"] for f in features}}),
        "shap_direction": {f: fs["shap"]["features"][f]["direction"] for f in features},
        "shap_plot": _shap_plot(fs["shap"], features),
        "probabilities": probabilities,
        "finals": _finals(fs.get("finals")),
        "calibration_plots": {kind: _calibration_plot(probabilities[kind]["calibration"],
                                                      probabilities.get("unscaled", {}).get(kind, {}).get("calibration"))
                              for kind in ("win", "podium")} if probabilities else None,
    }


# The calibration plots: the plot's square side and its margins, in px.
CAL_SIDE, CAL_LEFT, CAL_TOP, CAL_BOTTOM, CAL_RIGHT = 240, 44, 8, 40, 10


def _calibration_plot(calibration, unscaled=None):
    """A calibration (reliability) plot: a point per bin of predicted probability at (mean predicted,
    share who did it), against the diagonal where the two are equal; and the unscaled probabilities'
    line too, when the plotted ones were rescaled."""
    def x(p):
        return round(CAL_LEFT + p * CAL_SIDE, 1)

    def y(p):
        return round(CAL_TOP + (1 - p) * CAL_SIDE, 1)

    points = [{"x": x(predicted), "y": y(actual), "lo": lo, "hi": hi, "athletes": n, "predicted": predicted,
               "actual": actual} for lo, hi, n, predicted, actual in calibration]
    return {"points": points, "line": " ".join(f"{p['x']},{p['y']}" for p in points),
            "unscaled_line": " ".join(f"{x(predicted)},{y(actual)}" for _, _, _, predicted, actual in unscaled)
            if unscaled else None,
            "width": CAL_LEFT + CAL_SIDE + CAL_RIGHT, "height": CAL_TOP + CAL_SIDE + CAL_BOTTOM,
            "left": CAL_LEFT, "right": CAL_LEFT + CAL_SIDE, "top": CAL_TOP, "bottom": CAL_TOP + CAL_SIDE,
            "ticks": [(t, x(t), y(t)) for t in (0, 0.25, 0.5, 0.75, 1)]}


# ---- the small transformer ----------------------------------------------------------------------

# Its settings as the page labels them, in this order.
TRANSFORMER_SETTINGS = (("n_features", "Features used (top by information gain)"), ("d_model", "Embedding size"),
                        ("hidden_mult", "Encoder hidden layer (× embedding)"), ("layers", "Transformer layers"),
                        ("ff_mult", "Feed-forward size (× embedding)"), ("dropout", "Dropout"),
                        ("lr", "Learning rate (AdamW)"), ("weight_decay", "Weight decay"),
                        ("tokens", "Athletes per batch (about)"), ("rank_loss", "Ranking loss"),
                        ("reg_weight", "Relative-time loss weight"))


# lightgbm_v3.py's DART_68 order (JSONB doesn't keep it).
LIGHTGBM_ORDER = ("boosting", "drop_rate", "num_leaves", "min_data_in_leaf", "feature_fraction", "min_gain_to_split",
                  "path_smooth", "max_bin", "linear_tree", "extra_trees", "data_sample_strategy", "top_rate",
                  "other_rate", "monotone", "monotone_constraints_method", "monotone_penalty")


def _comparison_settings(info, model, lgb):
    """The settings table: the transformer's (chosen by Optuna) and LightGBM v3 w/ peaking's (dart #68's,
    fixed), grouped as (kind, title, [(setting, transformer value, LightGBM value)]); "" where a model has no such
    setting. lgb is the LightGBM run's params (lightgbm_v3.py's DART_68), or None if it can't be found."""
    p = info["params"]
    candidates = len(info["mi_ranking"])
    shared = [
        ("Features used", f"{setting_text(p.get('n_features'))} of {candidates} (top by information gain)",
         f"all {candidates}"),
        ("Ranking loss", "Plackett-Luce NLL" if p.get("rank_loss") == "plackett_luce" else setting_text(p.get("rank_loss")),
         "LambdaRank (NDCG@3)"),
        ("Learning rate", f"{setting_text(p.get('lr'))} (AdamW)", setting_text(lgb and lgb.get("learning_rate"))),
        ("Training length", f"{setting_text(model.get('epoch'))} epochs (early stopping on validation)"
         if model.get("epoch") is not None else "early stopping on validation",
         f"{setting_text(lgb and lgb.get('num_iterations'))} trees (no early stopping)"),
        ("Regularisation", f"weight decay {setting_text(p.get('weight_decay'))}, dropout {setting_text(p.get('dropout'))}",
         f"L1 {setting_text(lgb and lgb.get('lambda_l1'))}, L2 {setting_text(lgb and lgb.get('lambda_l2'))}"),
    ]
    transformer = [(label, setting_text(p.get(key)), "") for key, label in TRANSFORMER_SETTINGS
                   if key not in ("n_features", "rank_loss", "lr", "weight_decay", "dropout")]
    groups = [("both", "Both models", shared), ("transformer", "Small transformer only (chosen by Optuna)", transformer)]
    if lgb:
        skip = {"learning_rate", "num_iterations", "lambda_l1", "lambda_l2"}
        keys = sorted((k for k in lgb if k not in skip),
                      key=lambda k: (LIGHTGBM_ORDER.index(k) if k in LIGHTGBM_ORDER else len(LIGHTGBM_ORDER), k))
        groups.append(("lightgbm", "LightGBM v3 w/ peaking only (dart trial #68's, fixed from lightgbm_tuning.py)",
                       [(k, "", setting_text(lgb[k])) for k in keys]))
    return groups


def transformer_view(results):
    """Everything model_results.html shows for the small transformer: its test scores beside LightGBM v3
    w/ peaking's and the baselines', its settings, and the feature selection (each candidate's
    information gain, and the best validation accuracy for each number of features)."""
    fs = results["feature_sets"]["before"]
    info = results["transformer"]
    selected = set(results["features"])
    top = max((v for _, v in info["mi_ranking"]), default=0) or 1
    by_k = sorted((int(k), v) for k, v in info["best_by_n_features"].items())
    best_k = max((v for _, v in by_k), default=0) or 1
    # LightGBM v3 w/ peaking's settings: saved with the run, or else the latest peaking run's (the comparison
    # refits with lightgbm_v3.py's DART_68, which that run saves as its params).
    lgb = results.get("lightgbm_params")
    if lgb is None:
        peaking, _ = latest("lightgbm_v3_peaking")
        lgb = peaking.get("params") if peaking else None
    return {
        "comparison_settings": _comparison_settings(info, fs["models"][0], lgb),
        "field_sizes": FIELD_SIZES, "winner_field_sizes": WINNER_FIELD_SIZES, "championships": CHAMPIONSHIPS,
        "model": fs["models"][0], "lightgbm": fs.get("lightgbm_v3_peaking"), "info": info,
        "settings": [(label, setting_text(info["params"].get(key))) for key, label in TRANSFORMER_SETTINGS],
        "mi": [(rank, f, v, 100 * v / top, f in selected) for rank, (f, v) in enumerate(info["mi_ranking"], 1)],
        "by_k": [(k, v, 100 * v / best_k, v == best_k) for k, v in by_k],
        "search": results["search"],
        # Runs saved before these were added have neither.
        "finals": _finals(fs.get("finals")),
        "meets": _meets(fs.get("meets")),
    }


def _meets(meets):
    """The selected championships (small_transformer_test.py's MEETS), the transformer against LightGBM v3
    w/ peaking: places right, predicted winners who won and predicted top 3 in the top 3 (races of 4 or
    more), over the meet and by round, and its finals athlete by athlete."""
    if not meets:
        return None

    def tally(races):
        athletes = [a for r in races for a in r["athletes"]]
        contested = [r for r in races if len(r["athletes"]) > 3]
        out = {"races": len(races), "athletes": len(athletes), "contested": len(contested)}
        for key in ("transformer", "lightgbm"):
            out[key] = {
                "places": sum(a[key] == a["place"] for a in athletes),
                "winners": sum(any(a[key] == 1 and a["place"] == 1 for a in r["athletes"]) for r in races),
                "podium": sum(a[key] <= 3 and a["place"] <= 3 for r in contested for a in r["athletes"]),
            }
        return out

    out = []
    for m in meets:
        stages = {}
        for r in m["races"]:
            stages.setdefault(r["round"].rstrip("0123456789 "), []).append(r)
        order = ("Heat", "Quarterfinal", "Semifinal", "Final")
        out.append({**m, "total": tally(m["races"]),
                    "stages": [(s, tally(stages[s])) for s in sorted(stages, key=lambda s: order.index(s) if s in order else 9)],
                    "finals": [{**r, **{f"{key}_right": sum(a[key] == a["place"] for a in r["athletes"])
                                        for key in ("transformer", "lightgbm")}}
                               for r in m["races"] if r["round"].startswith("Final")]})
    return out


# ---- the LightGBM and CatBoost tuning -----------------------------------------------------------

# Per tuning tab: the algorithm, the choices compared as alternatives (in order, with their labels), the
# studies (the setting each is for, and their labels in order), and the studies' heading.
Tuning = namedtuple("Tuning", "algorithm options study_setting studies study_header")
TUNING_KINDS = {
    "lightgbm_tuning": Tuning("LightGBM", {"boosting": "Boosting", "data_sample_strategy": "Row sampling",
                                           "linear_tree": "Linear trees", "extra_trees": "Extra trees",
                                           "monotone": "Monotone constraints",
                                           "monotone_constraints_method": "Constraint method"},
                              "boosting", {"gbdt": "gbdt", "dart": "dart", "rf": "rf (random forest)"}, "Boosting"),
    "catboost_tuning": Tuning("CatBoost", {"grow_policy": "Grow policy", "boosting_type": "Boosting type",
                                           "bootstrap_type": "Bootstrap", "score_function": "Score function",
                                           "nan_mode": "Missing values", "monotone": "Monotone constraints"},
                              "grow_policy", {"SymmetricTree": "SymmetricTree", "Depthwise": "Depthwise",
                                              "Lossguide": "Lossguide"}, "Grow policy"),
}
# The CatBoost combinations' settings, in the table's order, and the ones compared only among
# SymmetricTree fits (the only policy that has Ordered boosting and monotone constraints).
GRID_SETTINGS = ("grow_policy", "boosting_type", "bootstrap_type", "score_function")
SYMMETRIC_ONLY = ("boosting_type", "monotone")
TOP_TRIALS = 10
# The validation-against-test plot: size and margins in px, and how far below the best a trial can be
# before it's drawn at the plot's edge.
TS_W, TS_H, TS_LEFT, TS_BOTTOM, TS_TOP, TS_RIGHT = 440, 300, 52, 40, 10, 12
TS_SPAN_X, TS_SPAN_Y = 0.03, 0.04


def setting_text(value):
    """A setting's value for the tables: on/off, 0, or a few significant figures."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return "0" if value == 0 else f"{value:.3g}"
    return str(value)


def tuning_view(results, model):
    """Everything model_results.html shows for a tuning tab (LightGBM's or CatBoost's): for each approach,
    the current and best settings' test scores, the best of each alternative, the studies, the top
    trials, the settings' importance and the validation-against-test plot; and for CatBoost, every
    combination of grow policy, boosting type, bootstrap type and score function."""
    kind = TUNING_KINDS[model]
    fs = results["feature_sets"]["before"]
    names = [kind.study_setting, *(s[0] for s in results["search"]["space"])]
    approaches = []
    for approach in ("ranking", "regression"):        # as the Gradient boosting tab: ranking first
        if approach not in fs["approaches"]:          # a run of one approach (lightgbm_tuning.py --approaches)
            continue
        r = fs["approaches"][approach]
        evaluated = r["evaluated"]
        trials = [t for s in r["studies"].values() for t in s["trials"] if t["state"] == "COMPLETE"]
        # By setting, in the kind's order, with the best test accuracy among its choices.
        alternatives = []
        for option, label in kind.options.items():
            rows = [{**a, "value_text": kind.studies.get(a["value"], setting_text(a["value"])),
                     "model": evaluated.get(a.get("best"))} for a in r["alternatives"] if a["option"] == option]
            tested = [a["model"]["placement_accuracy"] for a in rows if a["model"]]
            alternatives.append({"label": label, "rows": rows, "top": max(tested, default=None)})
        # jsonb keeps its keys shortest first, so the studies are put back in the kind's order.
        by_study = [(b, r["studies"][b]) for b in kind.studies if b in r["studies"]]
        studies = [{"study": b, "label": kind.studies[b], **{k: s[k] for k in ("n_complete", "n_failed", "seconds")},
                    "best": max((t["valid_accuracy"] for t in s["trials"] if t["state"] == "COMPLETE"), default=None),
                    "errors": sorted({t["error"] for t in s["trials"] if t.get("error")})}
                   for b, s in by_study]
        importance = {b: {p: v * 100 for p, v in s["importance"].items()} for b, s in by_study}
        params = [p for p in names if any(p in imp for imp in importance.values())]
        approaches.append({
            "key": approach, "label": APPROACH_LABELS[approach], "objective": OBJECTIVES[(kind.algorithm, approach)],
            "current": r["current"], "best": evaluated[r["best"]], "alternatives": alternatives, "studies": studies,
            "top": sorted(trials, key=lambda t: -t["valid_accuracy"])[:TOP_TRIALS],
            "importance": _table(params, importance, scale_max=100), "importance_studies": list(importance),
            "scatter": _tuning_scatter(trials, evaluated[r["best"]], r["current"]),
            "grid": _grid(r["grid"]) if "grid" in r else None,
        })
    # The settings table: model_results.py's and each approach's best, setting by setting. CatBoost's
    # current settings differ by approach (YetiRank's default l2_leaf_reg is all but 0).
    if model == "catboost_tuning":
        columns = [(f"Current {a['key']}", a["current"]["params"]) for a in approaches]
    else:
        columns = [("Current (model_results.py)", approaches[0]["current"]["params"])]
    columns += [(f"Best {a['key']}", a["best"]["params"]) for a in approaches]
    settings = [(p, [setting_text(c.get(p)) for _, c in columns]) for p in names
                if any(p in c for _, c in columns)]
    return {"field_sizes": FIELD_SIZES, "championships": CHAMPIONSHIPS, "approaches": approaches,
            "settings": settings, "setting_columns": [label for label, _ in columns],
            "search": results["search"], "study_labels": kind.studies, "study_header": kind.study_header,
            "algorithm": kind.algorithm, "setting_text": setting_text}


def _grid(grid):
    """The CatBoost combinations: each fit, best test accuracy first, and for each choice the mean
    validation and test accuracy of the fits that made it (Ordered against Plain among SymmetricTree only)."""
    best_valid = max(g["valid_accuracy"] for g in grid)
    best_test = max(g["placement_accuracy"] for g in grid)
    rows = [{**g, "best_valid": g["valid_accuracy"] == best_valid, "best_test": g["placement_accuracy"] == best_test}
            for g in sorted(grid, key=lambda g: -g["placement_accuracy"])]
    choices = []
    for setting in GRID_SETTINGS:
        among = [g for g in grid if setting not in SYMMETRIC_ONLY or g["params"]["grow_policy"] == "SymmetricTree"]
        values = list(dict.fromkeys(g["params"][setting] for g in among))
        cells = []
        for v in values:
            fits = [g for g in among if g["params"][setting] == v]
            cells.append({"value": v, "fits": len(fits),
                          "valid": sum(g["valid_accuracy"] for g in fits) / len(fits),
                          "test": sum(g["placement_accuracy"] for g in fits) / len(fits),
                          "seconds": sum(g["fit_seconds"] for g in fits) / len(fits)})
        top = max(c["test"] for c in cells)
        choices.append({"setting": setting, "symmetric_only": setting in SYMMETRIC_ONLY,
                        "cells": [{**c, "top": c["test"] == top} for c in cells]})
    return {"rows": rows, "choices": choices, "settings": GRID_SETTINGS}


def _tuning_scatter(trials, best, current):
    """Each finished trial at (validation accuracy, test accuracy), coloured by boosting type, with the
    best trial and the current settings marked. Trials far below the best are drawn at the edges."""
    xs = [t["valid_accuracy"] for t in trials] + [current["valid_accuracy"]]
    ys = [t["test_accuracy"] for t in trials] + [current["placement_accuracy"]]
    x_hi, y_hi = max(xs) + 0.002, max(ys) + 0.002
    x_lo, y_lo = max(min(xs), x_hi - TS_SPAN_X) - 0.001, max(min(ys), y_hi - TS_SPAN_Y) - 0.001
    width, height = TS_W - TS_LEFT - TS_RIGHT, TS_H - TS_TOP - TS_BOTTOM

    def x(v):
        return round(TS_LEFT + (max(x_lo, min(x_hi, v)) - x_lo) / (x_hi - x_lo) * width, 1)

    def y(v):
        return round(TS_TOP + (1 - (max(y_lo, min(y_hi, v)) - y_lo) / (y_hi - y_lo)) * height, 1)

    def ticks(lo, hi):
        step = 0.005 if hi - lo <= 0.025 else 0.01
        first = -(-lo // step) * step
        return [round(first + i * step, 4) for i in range(int((hi - first) / step) + 1)]

    points = [{"x": x(t["valid_accuracy"]), "y": y(t["test_accuracy"]), "study": t["study"], "number": t["number"],
               "valid": t["valid_accuracy"], "test": t["test_accuracy"],
               "edge": t["valid_accuracy"] < x_lo or t["test_accuracy"] < y_lo}
              for t in sorted(trials, key=lambda t: t["valid_accuracy"])]
    return {"points": points, "width": TS_W, "height": TS_H, "left": TS_LEFT, "right": TS_W - TS_RIGHT,
            "top": TS_TOP, "bottom": TS_H - TS_BOTTOM,
            "best": {"x": x(best["valid_accuracy"]), "y": y(best["placement_accuracy"])},
            "current": {"x": x(current["valid_accuracy"]), "y": y(current["placement_accuracy"])},
            "x_ticks": [(x(t), t) for t in ticks(x_lo, x_hi)], "y_ticks": [(y(t), t) for t in ticks(y_lo, y_hi)],
            "edges": sum(p["edge"] for p in points)}


# ---- the Bayesian model -------------------------------------------------------------------------

# Each parameter's part of the model and what it is; a vector's entries add their input's name.
PARAMETERS = {
    "alpha": ("Ability", "α: the average athlete's first-season ability, against the training mean time (s)"),
    "b_level": ("Ability", "s per SD of the season's average {}"),
    "b_ability": ("Ability", "s per SD of {}, against the season's average"),
    "tau_ability": ("Ability", "τ: SD of athletes' first seasons around their prior (s)"),
    "tau_walk": ("Ability", "τ_walk: SD of a year's step of the walk (s)"),
    "b_conditions": ("Race conditions", "s per {}"),
    "sigma_race": ("Race conditions", "σ_race: SD of the race effects (s)"),
    "home_mean": ("Home", "A home race against the athlete's usual (s; below 0 is faster at home)"),
    "home_sd": ("Home", "SD of the athletes' home advantage (s)"),
    "coast_mean": ("Coasting", "A heat against a final, against the athlete's usual round (s)"),
    "coast_history": ("Coasting", "Per SD of their coasting so far (s, in a heat)"),
    "b_covariates": ("Covariates", "s per SD of {}, against the season's average"),
    "nu_intercept": ("Degrees of freedom ν", "Intercept: log(ν − 1)"),
    "nu_b": ("Degrees of freedom ν", "log(ν − 1) per SD of {}"),
    "sigma_intercept": ("Spread σ", "Intercept: log σ"),
    "sigma_b": ("Spread σ", "log σ per SD of {}"),
}
# A "was missing" column is 0 or 1, not standardised: its coefficient is the change when it's missing.
MISSING_TEXT = {"b_ability": "s if {}", "b_covariates": "s if {}", "sigma_b": "log σ if {}",
                "b_level": "s from {} in none of the season's races to all"}
# The season's averages that aren't standardised inputs: shares of its races, 0 to 1.
LEVEL_TEXT = {"Home": "s from none of the season's races at home to all",
              "Round": "s from all of the season's races finals to all heats",
              "CoastHistory × round": "s per SD of the season's average coasting so far × round"}
# Shorter names for the interval plots' rows that aren't an input's.
FOREST_LABELS = {"home_mean": "Home (against their usual)", "coast_mean": "Heat (against a final)",
                 "coast_history": "Coasting so far, per SD (heat)", "Home": "Share of races at home",
                 "Round": "Share of early rounds", "CoastHistory × round": "Coasting so far × round"}
# The parameters in seconds on the expected time, drawn in the interval plots: the ability prior's
# (on the season's averages), and the rest (race to race).
LEVEL_EFFECTS = ("b_level",)
TIME_EFFECTS = ("b_ability", "b_conditions", "home_mean", "coast_mean", "coast_history", "b_covariates")
# The effects table's rows: the vectors of athlete and race effects (z_athlete in older runs).
EFFECT_LABELS = (("season_ability", "Athletes' ability, per season"), ("athlete_ability", "Athletes' ability"),
                 ("z_athlete", "Athletes' ability"),
                 ("z_home", "Athletes' home advantage"), ("z_race", "Races' conditions"))
# The championship finals' groups, in this order.
FINAL_GROUPS = (("major", "Olympic Games, World Championships and Olympic Trials", ("OG", "WC", "OT")),
                ("national", "National championships", ("NC",)))
CHAMPIONSHIP_NAMES = dict(CHAMPIONSHIPS)
CHECK_STATS = {
    "mean": "Mean time", "sd": "SD of the times", "q01": "1st percentile", "q05": "5th percentile",
    "q50": "Median", "q95": "95th percentile", "q99": "99th percentile", "race_sd": "SD within a race (mean)",
    "winning_time": "Winning time (mean)", "race_range": "First to last in a race (mean)",
    "above_cutoff": "Share slower than the slowest listed time",
}
# The interval plot and the histograms: sizes and margins in px.
FOREST_W, FOREST_LABEL, FOREST_ROW = 560, 250, 18
HIST_W, HIST_H, HIST_LEFT, HIST_BOTTOM, HIST_TOP, HIST_RIGHT = 440, 190, 40, 34, 8, 8
PIT_W, PIT_H = 300, 170


def bayesian_view(results, feature_set):
    """Everything model_results.html shows for the Bayesian model on one feature set."""
    fs = results["feature_sets"][feature_set]
    probabilities = fs["probabilities"]
    coefficients = [{**c, "part": PARAMETERS[c["name"]][0], "text": _parameter_text(c["name"], c["coord"])}
                    for c in fs["coefficients"]]
    features = results["features"]
    by_name = {c["name"]: c for c in coefficients if not c["coord"]}
    level = [c for c in coefficients if c["name"] in LEVEL_EFFECTS]
    return {
        "field_sizes": FIELD_SIZES, "championships": CHAMPIONSHIPS, "scores": fs["scores"], "sampler": fs["sampler"],
        "effects": [(label, fs["effects"][key]) for key, label in EFFECT_LABELS if key in fs["effects"]],
        "coefficients": coefficients,
        "forest": _forest_plot([c for c in coefficients if c["name"] in TIME_EFFECTS]),
        "level_forest": _forest_plot(level) if level else None,
        "finals": _finals(fs.get("finals")),
        "posterior_file": fs.get("posterior_file"),
        # ν and σ for an athlete at the mean of every input.
        "typical_nu": 1 + math.exp(by_name["nu_intercept"]["mean"]),
        "typical_sigma": math.exp(by_name["sigma_intercept"]["mean"]),
        "probabilities": probabilities,
        "calibration_plots": {kind: _calibration_plot(probabilities[kind]["calibration"],
                                                      probabilities.get("unscaled", {}).get(kind, {}).get("calibration"))
                              for kind in ("win", "podium")},
        "checks": _checks(fs["checks"]),
        "permutation": _table(features, {"bayes": {f: fs["permutation"][f][0] * 100 for f in features}}),
        "permutation_std": {f: fs["permutation"][f][1] * 100 for f in features},
        "covariates": [label for f, label in BAYES_COVARIATES if f in features],
        # Which inputs a run with only some of them kept (v2), by their importance in the run they came from.
        "selection": _selection(results.get("input_selection")),
    }


def _checks(checks):
    """The posterior predictive checks with their summaries labelled and their plots laid out."""
    return {key: {**c, "stats": [{**s, "label": CHECK_STATS.get(s["stat"], s["stat"])} for s in c["stats"]],
                  "plot": _histogram_plot(c["histogram"]), "pit_plot": _pit_plot(c["pit"])}
            for key, c in checks.items()}


def bart_view(results, feature_set):
    """Everything model_results.html shows for the BART model (bart_model.py) on one feature set."""
    fs = results["feature_sets"][feature_set]
    probabilities = fs["probabilities"]
    features = results["features"]
    return {
        "field_sizes": FIELD_SIZES, "championships": CHAMPIONSHIPS, "scores": fs["scores"], "sampler": fs["sampler"],
        "parameters": fs["parameters"], "effects": fs["effects"], "trees": fs["trees"], "reference": fs["reference"],
        "probabilities": probabilities,
        "calibration_plots": {kind: _calibration_plot(probabilities[kind]["calibration"],
                                                      probabilities.get("unscaled", {}).get(kind, {}).get("calibration"))
                              for kind in ("win", "podium")},
        "finals": _finals(fs.get("finals")),
        "checks": _checks(fs["checks"]),
        "permutation": _table(features, {"bart": {f: fs["permutation"][f][0] * 100 for f in features}}),
        "permutation_std": {f: fs["permutation"][f][1] * 100 for f in features},
    }


def _selection(selection):
    if not selection:
        return None
    importance = selection.get("importance", {})
    # A version built on another (v3 on v2) keeps that one's inputs, and adds some of its own.
    kept = selection.get("base_inputs", selection.get("kept", []))
    replaced = selection.get("replaced", [])
    rows = sorted(((f, importance.get(f), "Replaced" if f in replaced else "Kept" if f in kept else "Dropped")
                   for f in importance),
                  key=lambda r: -(r[1] if r[1] is not None else -math.inf))
    rows += [(f, None, "Added") for f in selection.get("added", [])]
    return {**selection, "rows": rows, "kept_count": sum(r[2] in ("Kept", "Replaced") for r in rows)}


def _parameter_text(name, coord):
    """What a parameter (or one entry of a vector of them) is, for the parameters table."""
    if coord is None:
        return PARAMETERS[name][1]
    if coord.startswith("missing: ") and name in MISSING_TEXT:
        return MISSING_TEXT[name].format(coord)
    if name == "b_level" and coord in LEVEL_TEXT:
        return LEVEL_TEXT[coord]
    return PARAMETERS[name][1].format(coord)


def _finals(finals):
    """The championship finals by group (FINAL_GROUPS), each with how often the predicted winner won,
    how many of the predicted top 3 made the top 3, and the mean chance given to the actual winner."""
    if not finals:
        return None
    out = []
    for key, heading, codes in FINAL_GROUPS:
        races = [{**f, "name": CHAMPIONSHIP_NAMES.get(f["championship"], f["championship"])}
                 for f in finals if f["championship"] in codes]
        if not races:
            continue
        for f in races:
            # Predicted top 3 that made the actual top 3, out of 3 (fewer in a final of 3 or fewer).
            f["podium_right"] = sum(1 for a in f["athletes"] if a["predicted"] <= 3 and a["place"] <= 3)
            f["winner_right"] = any(a["predicted"] == 1 and a["place"] == 1 for a in f["athletes"])
        winners = [a for f in races for a in f["athletes"] if a["place"] == 1]
        group = {"key": key, "heading": heading, "races": races, "count": len(races),
                 "winner_right": sum(f["winner_right"] for f in races) / len(races),
                 "podium_right": sum(f["podium_right"] for f in races) / (3 * len(races)),
                 "winner_chance": sum(a["win"] for a in winners) / len(winners) if winners else None}
        # The small transformer's finals carry LightGBM v3 w/ peaking's predicted places too.
        if all("lightgbm" in a for f in races for a in f["athletes"]):
            group["lightgbm_winner_right"] = sum(any(a["lightgbm"] == 1 and a["place"] == 1 for a in f["athletes"])
                                                 for f in races) / len(races)
            group["lightgbm_podium_right"] = sum(a["lightgbm"] <= 3 and a["place"] <= 3
                                                 for f in races for a in f["athletes"]) / (3 * len(races))
        out.append(group)
    return out


def _forest_plot(rows):
    """Each parameter's posterior mean (a dot) and 94% interval (a line), against 0."""
    span = max(max(abs(r["lo"]), abs(r["hi"])) for r in rows) or 1
    left, right = FOREST_LABEL + 10, FOREST_W - 14

    def x(v):
        return round(left + (v + span) / (2 * span) * (right - left), 1)

    plotted = [{"label": FOREST_LABELS.get(r["coord"], r["coord"]) or FOREST_LABELS.get(r["name"], r["text"]),
                "part": r["part"], "y": FOREST_ROW * (i + 0.5), "x": x(r["mean"]),
                "lo": x(r["lo"]), "hi": x(r["hi"]), "mean": r["mean"], "lo_value": r["lo"], "hi_value": r["hi"]}
               for i, r in enumerate(rows)]
    axis_y = FOREST_ROW * len(rows) + 4
    return {"rows": plotted, "zero": x(0), "left": left, "right": right, "width": FOREST_W, "axis_y": axis_y,
            "height": axis_y + 34, "label_x": FOREST_LABEL,
            "ticks": [(x(t), t) for t in (-span, -span / 2, 0, span / 2, span)]}


def _histogram_plot(h):
    """The actual times' histogram (bars) against the simulated ones (the line: their mean share per
    bin; the band: 5th to 95th percentile over the simulated data sets)."""
    edges = h["edges"]
    inner = {k: h[k][1:-1] for k in ("observed", "mean", "lo", "hi")}     # the first and last are the tails
    top = max(inner["observed"] + inner["hi"]) * 1.08 or 1
    width, height = HIST_W - HIST_LEFT - HIST_RIGHT, HIST_H - HIST_TOP - HIST_BOTTOM

    def x(t):
        return round(HIST_LEFT + (t - edges[0]) / (edges[-1] - edges[0]) * width, 1)

    def y(share):
        return round(HIST_TOP + (1 - share / top) * height, 1)

    centres = [x((a + b) / 2) for a, b in zip(edges, edges[1:])]
    bars = [{"x": x(a), "w": round(x(b) - x(a) - 1, 1), "y": y(o), "h": round(y(0) - y(o), 1), "lo": a, "hi": b,
             "observed": o, "mean": m} for a, b, o, m in zip(edges, edges[1:], inner["observed"], inner["mean"])]
    band = [f"{cx},{y(v)}" for cx, v in zip(centres, inner["hi"])] + \
           [f"{cx},{y(v)}" for cx, v in reversed(list(zip(centres, inner["lo"])))]
    step = max(0.01, round(top / 3, 2))
    return {"bars": bars, "band": " ".join(band), "line": " ".join(f"{cx},{y(v)}" for cx, v in zip(centres, inner["mean"])),
            "width": HIST_W, "height": HIST_H, "left": HIST_LEFT, "right": HIST_W - HIST_RIGHT, "base": y(0),
            "top": HIST_TOP, "x_ticks": [(x(t), t) for t in (9.5, 10.0, 10.5, 11.0, 11.5) if edges[0] <= t <= edges[-1]],
            "y_ticks": [(y(v), v) for v in (0, step, 2 * step, 3 * step) if v <= top],
            "below": h["observed"][0], "above": h["observed"][-1], "below_rep": h["mean"][0], "above_rep": h["mean"][-1],
            "first": edges[0], "last": edges[-1]}


def _pit_plot(counts):
    """The PIT histogram: the share of athletes whose actual time fell in each tenth of their simulated
    distribution, against the 10% each of a calibrated model."""
    total = sum(counts) or 1
    shares = [c / total for c in counts]
    top = max(shares + [0.1]) * 1.15
    left, right, top_px, base = 40, PIT_W - 10, 8, PIT_H - 30
    w = (right - left) / len(shares)

    def y(share):
        return round(top_px + (1 - share / top) * (base - top_px), 1)

    bars = [{"x": round(left + i * w + 1, 1), "w": round(w - 2, 1), "y": y(s), "h": round(base - y(s), 1),
             "lo": i / len(shares), "hi": (i + 1) / len(shares), "share": s} for i, s in enumerate(shares)]
    return {"bars": bars, "ideal": y(1 / len(shares)), "left": left, "right": right, "base": base, "top": top_px,
            "width": PIT_W, "height": PIT_H, "y_ticks": [(y(v), v) for v in (0, 0.05, 0.1, 0.15, 0.2, 0.25) if v <= top],
            "x_ticks": [(round(left + t * (right - left), 1), t) for t in (0, 0.5, 1)]}
