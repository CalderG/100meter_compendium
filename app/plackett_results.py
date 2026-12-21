"""A Plackett-Luce model of the finishing order of 100m races, trained on the races from 1980 on.

Each athlete gets a strength s = w . x, a weighted sum of their features (prepared as for the
Bradley-Terry model: missing values filled with the training median plus a "was missing" column,
every column standardised). The model builds a race's finishing order from the front: the winner is
athlete i with probability

    e^s_i / (e^s_1 + ... + e^s_n),

second place goes to one of the athletes left, in proportion to their e^s in the same way, and so
on to the last place. The probability of a race's whole finishing order is the product of those
picks, and w is fitted by maximising it over the training races: minimising the negative
log-likelihood (log-loss) per race, with an L2 penalty picked on the 2023 races. Athletes sharing a
place are each picked from everyone at that place or behind (Breslow's handling of ties).

The Bradley-Terry model is the two-athlete case: for any two athletes in a race, Plackett-Luce gives
P(i finishes ahead of j) = 1 / (1 + exp(-(s_i - s_j))) too. So the two are scored alike (placement
accuracy, pairs right, pair log-loss), but Plackett-Luce learns from each race's whole order rather
than from its pairs one at a time, and gives each athlete's probability of winning and of a podium
place (the top 3) directly:

    P(i wins) = e^s_i / sum of e^s,
    P(i in the top 3) = P(i 1st) + P(i 2nd) + P(i 3rd), summed exactly over who takes the places
                        in front of them.

The model's own probabilities come out underconfident: its favourites win more often than it says,
and its outsiders less. So each set is rescaled (Platt scaling) before scoring:

    q = 1 / (1 + exp(-(a * logit(p) + b))),

then scaled so each race's add up to 1 (win) or 3 (podium), and capped at 1. a and b, one pair for
the win and one for the podium, minimise the log-loss on the 2023 races, which the model wasn't
fitted to; the test scores of the unscaled probabilities are kept beside them.

Those probabilities are scored on the test races by the Brier score, log-loss and calibration (how
often the athletes given, say, a 20-30% chance actually won), and by the Brier skill score against
two references: every athlete in a race given the same chance, and every athlete given the base
rate (the share of all athletes who won, or made the top 3).

The races, features, split and scoring are bradley_results.py's: training races from 1980 to 2022,
2023 to pick the penalty, 2024-2025 to test, on both feature sets. Permutation importance, the
weights and SHAP values (shap.LinearExplainer) explain the strengths.

The results go to the _plackett_results table, which the site's Model Results page reads.
Run with:  docker compose run --rm models app.plackett_results
     or:   python -m app.plackett_results [--sample 0.1] [--no-save]
"""
import time

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, logit, logsumexp
from sklearn.impute import SimpleImputer
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .bradley_results import FEATURES, BradleyTerry, arrays, main, pair_brier_scores
from .model_results import permutation, placement_scores, predicted_places

# The L2 penalties tried, on the mean log-loss per race (with standardised features); the one with
# the lowest log-loss on the validation races is kept.
PL_PENALTY = (0.0, 1e-4, 1e-3, 1e-2, 1e-1, 1.0)
RESULTS_TABLE = "_plackett_results"
# The calibration tables' bins of predicted probability.
CALIBRATION_BINS = (0, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)
PODIUM = 3


# ---- races as blocks ----------------------------------------------------------------------------

class RaceLayout:
    """Where each race's rows are, for sums within races. The rows must be grouped by race, in
    finishing order within each (as races() sorts them)."""

    def __init__(self, race, true_place):
        n = len(race)
        self.starts = np.flatnonzero(np.r_[True, race[1:] != race[:-1]])
        self.sizes = np.diff(np.r_[self.starts, n])
        self.race_of_row = np.repeat(np.arange(len(self.starts)), self.sizes)
        # The races of each size as a matrix of row positions: one race per row, in finishing
        # order, so sums along a race are cumsums along a row.
        self.blocks = [self.starts[self.sizes == k][:, None] + np.arange(k) for k in np.unique(self.sizes)]
        # The first and last row of each row's place (more than one row when athletes share a place).
        new_place = np.r_[True, (race[1:] != race[:-1]) | (true_place[1:] != true_place[:-1])]
        place = np.cumsum(new_place) - 1
        first = np.flatnonzero(new_place)
        self.place_first, self.place_last = first[place], np.r_[first[1:] - 1, n - 1][place]

    @property
    def races(self):
        return len(self.starts)

    # Sums of e^v kept as their logs (log-sum-exp), so strengths far apart neither overflow nor
    # vanish: an athlete hundreds of log-units behind still counts.

    def log_sum_from_here_on(self, v):
        """log(sum of e^v over each row and every row behind it in its race)."""
        out = np.empty_like(v)
        for rows in self.blocks:
            out[rows] = np.logaddexp.accumulate(v[rows][:, ::-1], axis=1)[:, ::-1]
        return out

    def log_sum_up_to_here(self, v):
        """log(sum of e^v over each row and every row ahead of it in its race)."""
        out = np.empty_like(v)
        for rows in self.blocks:
            out[rows] = np.logaddexp.accumulate(v[rows], axis=1)
        return out

    def centred(self, s):
        """Strengths less their race's highest, so e^s can't overflow; the probabilities are the same."""
        return s - np.maximum.reduceat(s, self.starts)[self.race_of_row]


def log_loss_terms(s, layout):
    """Each row's share of its race's negative log-likelihood, -log P(this athlete is picked next)
    = log(sum of e^s over everyone at their place or behind) - s; and that log-sum."""
    log_left = layout.log_sum_from_here_on(s)[layout.place_first]
    return log_left - s, log_left


# ---- the model ----------------------------------------------------------------------------------

class PlackettLuce(BradleyTerry):
    """Plackett-Luce model with athlete features. Its strengths are the Bradley-Terry model's,
    s_i = w . x_i on the same prepared features, so it shares their prediction, pair scores, weights
    and SHAP values; only the fit differs: w minimises the mean negative log-likelihood of the
    training races' finishing orders plus penalty / 2 * |w|^2, by L-BFGS."""

    def __init__(self, penalty=0.0):
        self.penalty = penalty

    def fit(self, X, race, true_place):
        self.prepare = make_pipeline(SimpleImputer(strategy="median", add_indicator=True), StandardScaler()).fit(X)
        Z = self.prepare.transform(X)
        layout = RaceLayout(race, true_place)
        races = layout.races

        def objective(w):
            s = Z @ w
            terms, log_left = log_loss_terms(s, layout)
            # The gradient of sum(log left - s): athlete j's e^s is in the "left" of every pick
            # from their place forward, i.e. of every row up to the last at their place, so it
            # adds up e^s_j / left over those picks (each at most 1).
            in_picks = np.exp(s + layout.log_sum_up_to_here(-log_left)[layout.place_last])
            loss = terms.sum() / races + self.penalty / 2 * w @ w
            gradient = Z.T @ (in_picks - 1) / races + self.penalty * w
            return loss, gradient

        result = minimize(objective, np.zeros(Z.shape[1]), jac=True, method="L-BFGS-B",
                          options={"maxiter": 5000, "gtol": 1e-7})
        self.weights = result.x
        self.iterations = int(result.nit)
        self.races = races
        return self

    def race_log_loss(self, X, race, true_place):
        """The mean negative log-likelihood per race of the actual finishing orders."""
        layout = RaceLayout(race, true_place)
        return float(log_loss_terms(self.predict(X), layout)[0].sum() / layout.races)


def uniform_log_loss(race, true_place):
    """The same for every athlete at equal strength: log(n!) for a race of n with no shared places."""
    layout = RaceLayout(race, true_place)
    return float(log_loss_terms(np.zeros(len(race)), layout)[0].sum() / layout.races)


# ---- win and podium probabilities ---------------------------------------------------------------

def win_and_podium(s, layout):
    """Each athlete's probability of winning their race and of finishing in the top 3, from the
    strengths s. In a race of 3 or fewer everyone makes the top 3.

    Worked out in logs: "what's left" after each pick is the log-sum-exp of the strengths of the
    athletes left, so a pick from far behind a near-certain favourite still comes out right."""
    win, podium = np.empty_like(s), np.ones_like(s)
    for rows in layout.blocks:
        sr = s[rows]                                          # one race per row
        p = np.exp(sr - logsumexp(sr, axis=1, keepdims=True))  # P(win)
        win[rows] = p
        n = p.shape[1]
        if n <= PODIUM:
            continue
        other = ~np.eye(n, dtype=bool)                        # [a, k]: k isn't a
        neither = other[:, :, None] & other[:, None, :] & other[None, :, :]   # [a, b, k]: all different
        log_left_one = logsumexp(np.where(other, sr[:, None, :], -np.inf), axis=2)               # all but a
        with np.errstate(divide="ignore"):                    # a = b leaves the sum empty: log 0
            log_left_two = logsumexp(np.where(neither, sr[:, None, None, :], -np.inf), axis=3)  # all but a, b
        # P(a 1st, b 2nd) = p_a * e^s_b / (e^s of all but a).
        first_two = p[:, :, None] * np.exp(np.where(other, sr[:, None, :] - log_left_one[:, :, None], -np.inf))
        second = first_two.sum(axis=1)                        # P(b 2nd)
        # P(k 3rd) = sum over a, b of P(a 1st, b 2nd) * e^s_k / (e^s of all but a and b).
        then_third = np.exp(np.where(neither, sr[:, None, None, :] - log_left_two[..., None], -np.inf))
        third = np.einsum("mab,mabk->mk", first_two, then_third)
        podium[rows] = np.clip(p + second + third, 0, 1)
    return win, podium


class Races:
    """Where each race's rows are; the rows must be grouped by race (as races() sorts them)."""

    def __init__(self, race):
        self.race = race
        self.starts = np.flatnonzero(np.r_[True, race[1:] != race[:-1]])
        self.sizes = np.diff(np.r_[self.starts, len(race)])
        self.position = np.repeat(np.arange(len(self.starts)), self.sizes)
        self.first_row = np.repeat(self.starts, self.sizes)

    def places(self, times):
        """Each row's place in its race, per column of times (1 = fastest)."""
        # Sort by race, then time: the race number far outweighs any time (clipped to 0-999 s; a
        # Student-t with few degrees of freedom draws the odd extreme time).
        key = self.position[:, None] * 1000.0 + np.clip(times, 0, 999)
        order = np.argsort(key, axis=0, kind="stable")
        rank = np.empty_like(order)
        np.put_along_axis(rank, order, np.arange(len(times))[:, None], axis=0)
        return rank - self.first_row[:, None] + 1


def chances(wins, podiums, draws, field):
    """Win and podium probabilities from the simulation: one uniform draw is added (1/n to win, 3/n
    for the top 3), so no probability is exactly 0 or 1 and each race's still add up."""
    return (wins + 1 / field) / (draws + 1), (podiums + np.minimum(PODIUM, field) / field) / (draws + 1)


def probability_scores(prob, happened, uniform):
    """How good a set of probabilities is: the Brier score (mean squared difference between the
    probability and what happened, 1 or 0), log-loss, and the same for two references: the uniform
    probabilities (every athlete in a race given the same chance) and the base rate (every athlete
    given the share of all athletes who did it, the usual "climatology" reference). The Brier skill
    score against a reference is 1 - Brier / the reference's Brier: 1 is perfect, 0 no better than
    the reference, below 0 worse. Also a calibration table: for each bin of predicted probability,
    the athletes in it, their mean predicted probability and the share who did it. The calibration
    error is the athletes-weighted mean gap between those two."""
    happened = happened.astype(float)

    def log_loss(q):
        q = np.clip(q, 1e-12, 1 - 1e-12)
        return float(-(happened * np.log(q) + (1 - happened) * np.log(1 - q)).mean())

    def brier_of(q):
        return float(((q - happened) ** 2).mean())

    base_rate = float(happened.mean())
    brier, brier_uniform, brier_base_rate = brier_of(prob), brier_of(uniform), brier_of(np.full(len(prob), base_rate))
    edges = np.asarray(CALIBRATION_BINS)
    bins = np.clip(np.searchsorted(edges, prob, side="right") - 1, 0, len(edges) - 2)
    calibration, error = [], 0.0
    for b in range(len(edges) - 1):
        inside = bins == b
        if inside.any():
            predicted, actual = float(prob[inside].mean()), float(happened[inside].mean())
            calibration.append([float(edges[b]), float(edges[b + 1]), int(inside.sum()), predicted, actual])
            error += inside.sum() * abs(predicted - actual)
    return {
        "athletes": int(len(prob)), "happened": int(happened.sum()), "expected": float(prob.sum()),
        "brier": brier, "brier_uniform": brier_uniform, "base_rate": base_rate, "brier_base_rate": brier_base_rate,
        # Brier skill scores: the share of the reference's Brier score removed.
        "brier_skill": 1 - brier / brier_uniform,
        "brier_skill_base_rate": 1 - brier / brier_base_rate,
        "log_loss": log_loss(prob), "log_loss_uniform": log_loss(uniform),
        "calibration_error": float(error / len(prob)),
        "calibration": calibration,
    }


# ---- rescaling --------------------------------------------------------------------------------

def rescaled(prob, race, total, ab):
    """The probabilities rescaled: a * logit(p) + b back through the logistic function, then scaled so
    each race's add up to total again (1 winner, 3 podium places), and capped at 1."""
    a, b = ab
    q = expit(a * logit(np.clip(prob, 1e-12, 1 - 1e-12)) + b)
    _, of_race = np.unique(race, return_inverse=True)
    return np.minimum(q * total / np.bincount(of_race, weights=q)[of_race], 1.0)


def fit_rescaling(prob, race, happened, total, scored):
    """The (a, b) of rescaled() with the lowest log-loss on the rows `scored`."""
    happened = happened[scored].astype(float)

    def loss(ab):
        q = np.clip(rescaled(prob, race, total, ab)[scored], 1e-12, 1 - 1e-12)
        return -float((happened * np.log(q) + (1 - happened) * np.log(1 - q)).mean())

    return [float(v) for v in minimize(loss, [1.0, 0.0], method="Nelder-Mead").x]


def rescaling_of(win, podium, race, true_place, field):
    """The win and podium rescalings that fit these probabilities (of the validation races) best."""
    return {"win": fit_rescaling(win, race, true_place == 1, 1, np.ones(len(race), bool)),
            "podium": fit_rescaling(podium, race, true_place <= PODIUM, PODIUM, field > PODIUM)}


def rescaling(model, X, rows):
    """The win and podium rescalings, fitted on the races `rows` (the validation races)."""
    race, true_place = arrays(rows)
    win, podium = win_and_podium(model.predict(X), RaceLayout(race, true_place))
    return rescaling_of(win, podium, race, true_place, rows["field"].to_numpy())


def rescaled_pair(win, podium, race, field, scale):
    """The win and podium probabilities rescaled by `scale` (from rescaling_of())."""
    win = rescaled(win, race, 1, scale["win"])
    # Never less likely to make the top 3 than to win it.
    return win, np.where(field > PODIUM, np.maximum(rescaled(podium, race, PODIUM, scale["podium"]), win), 1.0)


def probabilities(model, X, test, scale=None):
    """The win and podium probabilities on the test races, scored: see scored_probabilities()."""
    race, true_place = arrays(test)
    win, podium = win_and_podium(model.predict(X), RaceLayout(race, true_place))
    return scored_probabilities(win, podium, race, true_place, test["field"].to_numpy(), scale)


def scored_probabilities(win, podium, race, true_place, field, scale=None):
    """Win and podium probabilities scored (the podium on races of 4 or more): rescaled by `scale`
    (from rescaling_of()) when given, with the unscaled ones' scores kept beside."""
    contested = field > PODIUM
    winners = race[true_place == 1]

    def scored(win, podium):
        return {"win": probability_scores(win, true_place == 1, 1 / field),
                "podium": probability_scores(podium[contested], true_place[contested] <= PODIUM,
                                             PODIUM / field[contested]),
                # The mean probability given to the actual winner (athletes sharing 1st count each).
                "winner_probability": float(win[true_place == 1].mean())}

    out = {"winner_probability_uniform": float((1 / field[true_place == 1]).mean()),
           "podium_races": int(np.unique(race[contested]).size), "races": int(np.unique(winners).size)}
    if scale is None:
        return {**scored(win, podium), **out}
    return {**scored(*rescaled_pair(win, podium, race, field, scale)), **out,
            "rescaling": scale, "unscaled": scored(win, podium)}


# ---- fit and score ------------------------------------------------------------------------------

def plackett_luce(split, X, log):
    """Fit the Plackett-Luce model for each penalty in PL_PENALTY, keep the one with the lowest
    validation log-loss per race, and score and explain it on the test races."""
    train_set, valid_set, test = split["train"], split["valid"], split["test"]
    started = time.perf_counter()
    validation, best = {}, None
    for penalty in PL_PENALTY:
        model = PlackettLuce(penalty).fit(X["train"], *arrays(train_set))
        validation[str(penalty)] = model.race_log_loss(X["valid"], *arrays(valid_set))
        if best is None or validation[str(penalty)] < validation[str(best.penalty)]:
            best = model
    seconds = time.perf_counter() - started
    strength = best.predict(X["test"])
    loss = best.race_log_loss(X["test"], *arrays(test))
    uniform = uniform_log_loss(*arrays(test))
    pair_loss, pair_accuracy, pair_brier, pairs = best.pair_scores(X["test"], *arrays(test))
    scores = {"penalty": best.penalty, "validation_log_loss": validation, "iterations": best.iterations,
              "log_loss": loss, "log_loss_uniform": uniform,
              # McFadden's pseudo-R²: the share of the uniform model's log-loss the features remove.
              "pseudo_r2": 1 - loss / uniform,
              "train_log_loss": best.race_log_loss(X["train"], *arrays(train_set)),
              "train_races": best.races, "test_races": int(test["race"].nunique()),
              "pair_log_loss": pair_loss, "pair_accuracy": pair_accuracy, "test_pairs": pairs,
              **pair_brier_scores(pair_brier),
              "fit_seconds": round(seconds, 1),
              **placement_scores(test, predicted_places(test["race"].to_numpy(), strength))}
    probs = probabilities(best, X["test"], test, rescaling(best, X["valid"], valid_set))
    log(f"  {'Plackett-Luce':16} accuracy {scores['placement_accuracy']:.4f}  winner {scores['winner_accuracy']:.4f}"
        f"  log-loss/race {loss:.4f} (uniform {uniform:.4f})  pairs right {pair_accuracy:.4f}  pair Brier {pair_brier:.4f}"
        f"  win Brier {probs['win']['brier']:.4f} (skill {probs['win']['brier_skill']:.3f})"
        f"  podium Brier {probs['podium']['brier']:.4f} (skill {probs['podium']['brier_skill']:.3f})"
        f"  calibration error win {probs['win']['calibration_error']:.4f} (unscaled {probs['unscaled']['win']['calibration_error']:.4f})"
        f" podium {probs['podium']['calibration_error']:.4f} (unscaled {probs['unscaled']['podium']['calibration_error']:.4f})"
        f"  (penalty {best.penalty}, {seconds:.0f} s)")
    return {
        "scores": scores,
        "probabilities": probs,
        "coefficients": best.coefficients(FEATURES),
        "permutation": permutation(best, "ranking", test, X["test"], FEATURES),
        "shap": best.shap_summary(X["train"], X["test"], FEATURES),
    }


if __name__ == "__main__":
    main(plackett_luce, RESULTS_TABLE, __doc__)
