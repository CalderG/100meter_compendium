"""Data for the Head-to-Head Network page: athlete search and one athlete's head-to-head records.

Search runs over an in-memory index of every athlete in cumulative_h2h_records, with
their personal best and active years (from the race table) and peak Glicko rating
(from glicko_rankings.rating_history). Each worker builds the index on first use and
rebuilds it when the head-to-head or race tables are reloaded, when the Glicko
ratings are rebuilt, or after CACHE_SECONDS.

Matching ignores case, accents and punctuation. Exact names come first, then names
starting with the query, names whose words start with the query's words, and names
containing it; ties go to the higher peak rating. When few names match, names with
similar letter trigrams are suggested as "did you mean" corrections.
"""
import re
import threading
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass

import psycopg
from psycopg import sql

from . import fix_mojibake, glicko_db
from .db import connection
from .sprinter_h2h import CUMULATIVE_TABLE, DEFAULT_SOURCE_TABLE, FINAL_ROUND, RAW_TABLE

CACHE_SECONDS = 600
SUGGESTION_LIMIT = 12
FUZZY_MIN_SIMILARITY = 0.3
LEGAL_WIND = 2.0          # same rule as the PersonalBest column in features.py
# Star colours by peak rating, as BIG_PEAK and BLUE_PEAK in static/h2h_network.js.
GOLD_PEAK = 2000
BLUE_PEAK = 1600


class H2HUnavailable(RuntimeError):
    """cumulative_h2h_records has not been built (run `python -m app.sprinter_h2h`)."""


@dataclass
class Athlete:
    id: int
    name: str
    norm: str
    tokens: tuple
    opponents: int
    pb: float | None             # best wind-legal result
    pb_year: str | None
    best: float | None           # best result at any wind, shown when there is no legal one
    best_year: str | None
    first_year: str | None
    last_year: str | None
    peak: float | None           # highest rating_after in rating_history

    def summary(self, same_name=1):
        return {
            "id": self.id, "name": self.name, "opponents": self.opponents,
            "pb": self.pb, "pb_year": self.pb_year,
            "best": self.best if self.pb is None else None, "best_year": self.best_year if self.pb is None else None,
            "first_year": self.first_year, "last_year": self.last_year,
            "peak": self.peak, "same_name": same_name,
        }


class Index:
    def __init__(self, athletes):
        self.athletes = athletes
        self.by_id = {a.id: a for a in athletes}
        self.by_norm = {}
        for a in athletes:
            self.by_norm.setdefault(a.norm, []).append(a)
        self.trigram_counts = []
        self.postings = {}
        for i, a in enumerate(athletes):
            grams = trigrams(a.norm)
            self.trigram_counts.append(len(grams))
            for g in grams:
                self.postings.setdefault(g, []).append(i)

    def same_name(self, a):
        return len(self.by_norm.get(a.norm, ()))


def normalize(text):
    """Lower case, accents removed, punctuation turned into spaces."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def trigrams(norm):
    padded = f"  {norm} "
    return {padded[i:i + 3] for i in range(len(padded) - 2)}


_cache = {"key": None, "built": 0.0, "index": None}
_lock = threading.Lock()


def _versions():
    """Values that change when the sprint tables are reloaded or the Glicko ratings rebuilt."""
    with connection() as conn:
        sprint = conn.execute("SELECT max(loaded_at) AS v FROM _datasets WHERE table_name = ANY(%s)",
                              ([CUMULATIVE_TABLE, DEFAULT_SOURCE_TABLE],)).fetchone()["v"]
    try:
        with glicko_db.connection() as conn:
            # rating_history is truncated and re-copied on every rebuild, so its insert count moves.
            row = conn.execute("SELECT n_tup_ins AS v FROM pg_stat_user_tables WHERE relname = 'rating_history'").fetchone()
    except glicko_db.GlickoUnavailable:
        row = None
    return sprint, row and row["v"]


def _glicko_peaks():
    """athlete_id (text) -> highest rating_after; empty when the ratings are not built."""
    try:
        with glicko_db.connection() as conn:
            rows = conn.execute(
                "SELECT athlete_id, max(rating_after) AS peak FROM rating_history GROUP BY athlete_id").fetchall()
    except (glicko_db.GlickoUnavailable, psycopg.errors.UndefinedTable):
        return {}
    return {r["athlete_id"]: r["peak"] for r in rows}


def _build(conn, peaks):
    try:
        names = conn.execute(sql.SQL("""
            SELECT "athleteId" AS id, mode() WITHIN GROUP (ORDER BY name) AS name, count(*) AS opponents
            FROM {} GROUP BY "athleteId" """).format(sql.Identifier(CUMULATIVE_TABLE))).fetchall()
    except psycopg.errors.UndefinedTable:
        raise H2HUnavailable(CUMULATIVE_TABLE) from None
    marks = {r["id"]: r for r in conn.execute(sql.SQL("""
        SELECT "athleteId" AS id,
               min(result) FILTER (WHERE wind <= %s) AS pb,
               (array_agg(left(date, 4) ORDER BY result, date) FILTER (WHERE wind <= %s))[1] AS pb_year,
               min(result) AS best,
               (array_agg(left(date, 4) ORDER BY result, date))[1] AS best_year,
               left(min(date), 4) AS first_year, left(max(date), 4) AS last_year
        FROM {} GROUP BY "athleteId" """).format(sql.Identifier(DEFAULT_SOURCE_TABLE)),
        (LEGAL_WIND, LEGAL_WIND)).fetchall()}
    athletes = []
    for r in names:
        m = marks.get(r["id"], {})
        norm = normalize(r["name"])
        peak = peaks.get(str(r["id"]))
        athletes.append(Athlete(
            id=r["id"], name=r["name"], norm=norm, tokens=tuple(norm.split()), opponents=r["opponents"],
            pb=_mark(m.get("pb")), pb_year=m.get("pb_year"), best=_mark(m.get("best")), best_year=m.get("best_year"),
            first_year=m.get("first_year"), last_year=m.get("last_year"),
            peak=round(peak, 1) if peak is not None else None,
        ))
    return Index(athletes)


def _mark(value):
    return round(value, 2) if value is not None else None


def index():
    """This worker's search index, rebuilt when the data behind it changes."""
    with _lock:
        key, now = _versions(), time.monotonic()
        if _cache["index"] is not None and _cache["key"] == key and now - _cache["built"] < CACHE_SECONDS:
            return _cache["index"]
        peaks = _glicko_peaks()
        with connection() as conn:
            built = _build(conn, peaks)
        _cache.update(key=key, built=now, index=built, peaks=peaks, field=None)
        return built


def field():
    """The star field behind the Head-to-Head Network page: every athleteId in the race
    table, ascending, each sent as its gap from the one before, and each star's colour from the
    peak rating, one letter per athlete: g(old) from GOLD_PEAK, b(lue) from BLUE_PEAK, else w(hite).
    Cached with the search index."""
    idx = index()
    cached = _cache.get("field")
    if cached is not None and cached[0] is idx:
        return cached[1]
    peaks = _cache.get("peaks") or {}
    with connection() as conn:
        ids = [r["id"] for r in conn.execute(sql.SQL(
            'SELECT DISTINCT "athleteId" AS id FROM {} WHERE "athleteId" IS NOT NULL ORDER BY 1').format(
            sql.Identifier(DEFAULT_SOURCE_TABLE))).fetchall()]
    gaps, tiers, last = [], [], 0
    for i in ids:
        gaps.append(i - last)
        last = i
        peak = peaks.get(str(i))
        tiers.append("w" if peak is None or peak < BLUE_PEAK else "b" if peak < GOLD_PEAK else "g")
    out = {"ids": gaps, "tiers": "".join(tiers)}
    _cache["field"] = (idx, out)
    return out


def search(query, limit=SUGGESTION_LIMIT):
    return rank(index(), query, limit, tiebreak=lambda a: -a.opponents)


def rank(idx, query, limit=SUGGESTION_LIMIT, tiebreak=lambda a: 0):
    """Suggestions from any Index of athletes with id, name, norm, tokens, peak and summary().
    Within a tier, ties go to the higher peak rating, then to tiebreak(athlete), lowest first."""
    nq = normalize(query)
    if not nq:
        return []
    words = nq.split()
    hits = []
    for a in idx.athletes:
        if a.norm == nq:
            tier = 0
        elif a.norm.startswith(nq):
            tier = 1
        elif all(any(t.startswith(w) for t in a.tokens) for w in words):
            tier = 2
        elif nq in a.norm:
            tier = 3
        else:
            continue
        hits.append((tier, -(a.peak or 0), tiebreak(a), a.name, a.id, a))
    hits.sort(key=lambda h: h[:5])
    out = [dict(h[5].summary(idx.same_name(h[5])), exact=h[0] == 0, fuzzy=False)
           for h in hits[:limit]]
    if len(out) < limit and len(nq) >= 3:
        seen = {h[5].id for h in hits}
        grams = trigrams(nq)
        shared = Counter()
        for g in grams:
            shared.update(idx.postings.get(g, ()))
        scored = []
        for i, n in shared.items():
            similarity = n / (len(grams) + idx.trigram_counts[i] - n)
            a = idx.athletes[i]
            if similarity >= FUZZY_MIN_SIMILARITY and a.id not in seen:
                scored.append((-similarity, -(a.peak or 0), a.name, a.id, a))
        scored.sort(key=lambda s: s[:4])
        out += [dict(s[4].summary(idx.same_name(s[4])), exact=False, fuzzy=True)
                for s in scored[:limit - len(out)]]
    return out


def network(athlete_id):
    """The athlete's summary and their record against every opponent, or None if unknown."""
    idx = index()
    athlete = idx.by_id.get(athlete_id)
    if athlete is None:
        return None
    with connection() as conn:
        rows = conn.execute(sql.SQL("""
            SELECT "opponent_athleteId" AS id, opponent_name, wins, losses, draws, rate,
                   win_loss_difference AS diff
            FROM {} WHERE "athleteId" = %s""").format(sql.Identifier(CUMULATIVE_TABLE)), (athlete_id,)).fetchall()
    opponents = []
    for r in rows:
        o = idx.by_id.get(r["id"])
        opponents.append({
            "id": r["id"],
            # opponent_name carries "(athleteId)" when both share a name; keep that so the two
            # stars can be told apart, otherwise use the opponent's own current name.
            "name": o.name if o and o.norm != athlete.norm else r["opponent_name"],
            "peak": o.peak if o else None,
            "wins": r["wins"], "losses": r["losses"], "draws": r["draws"],
            "rate": r["rate"], "diff": r["diff"],
        })
    return {"athlete": athlete.summary(idx.same_name(athlete)), "opponents": opponents}


# Races on the same day run heats, then quarterfinals, semifinals and finals.
ROUND_ORDER = {"heat": 1, "quarterfinal": 2, "semifinal": 3, "final": 4}


def _round_key(name):
    m = re.match(r"\s*([A-Za-z]+)\s*(\d*)", name or "")
    if not m:
        return (0, 0)
    return (ROUND_ORDER.get(m.group(1).lower(), 0), int(m.group(2) or 0))


def _place(pos):
    """The finishing place from a pos such as "1f1" or "3h2"."""
    m = re.match(r"\s*(\d+)", pos or "")
    return int(m.group(1)) if m else None


def races(athlete_id, opponent_id):
    """Every race the two ran together, newest first, with each one's result and place, who won
    and whether it was a final. Each race also carries the athlete's win rate against the
    opponent after it, over all races and (for finals) over finals only, with the change from
    the race before. Their totals come from cumulative_h2h_records. None if either athlete is
    unknown or they never met."""
    idx = index()
    athlete, opponent = idx.by_id.get(athlete_id), idx.by_id.get(opponent_id)
    if athlete is None or opponent is None:
        return None
    with connection() as conn:
        # Each athlete's own row in each race is picked as sprinter_h2h picks it: best place, then result.
        rows = conn.execute(sql.SQL("""
            WITH met AS (
                SELECT venue, date, "Round", "competitionId", name, winner
                FROM {raw} WHERE "athleteId" = %(a)s AND "opponent_athleteId" = %(b)s
            ), entries AS (
                SELECT DISTINCT ON (s.venue, s.date, s."Round", s."competitionId", s."athleteId")
                       s.venue, s.date, s."Round", s."competitionId"::bigint AS "competitionId",
                       s."athleteId", s.result, s.pos, s.wind, s.competition
                FROM {source} s
                WHERE s."athleteId" IN (%(a)s, %(b)s)
                ORDER BY s.venue, s.date, s."Round", s."competitionId", s."athleteId",
                         substring(s.pos from '^\\s*(\\d+)')::int, round(s.result::numeric, 2), s._row_id
            )
            SELECT m.venue, m.date, m."Round" AS round, m."competitionId" AS competition_id,
                   m."Round" ILIKE %(final)s AS final,
                   CASE WHEN m.winner = 'Draw' THEN 'draw' WHEN m.winner = m.name THEN 'athlete' ELSE 'opponent' END AS winner,
                   ea.result, ea.pos, ea.wind, eb.result AS opponent_result, eb.pos AS opponent_pos,
                   NULLIF(btrim(COALESCE(ea.competition, eb.competition)), '') AS competition
            FROM met m
            LEFT JOIN entries ea ON ea."athleteId" = %(a)s AND ea.venue = m.venue AND ea.date = m.date
                 AND ea."Round" = m."Round" AND ea."competitionId" IS NOT DISTINCT FROM m."competitionId"
            LEFT JOIN entries eb ON eb."athleteId" = %(b)s AND eb.venue = m.venue AND eb.date = m.date
                 AND eb."Round" = m."Round" AND eb."competitionId" IS NOT DISTINCT FROM m."competitionId"
        """).format(raw=sql.Identifier(RAW_TABLE), source=sql.Identifier(DEFAULT_SOURCE_TABLE)),
            {"a": athlete_id, "b": opponent_id, "final": FINAL_ROUND}).fetchall()
        record = conn.execute(sql.SQL("""
            SELECT wins, losses, draws, rate, win_loss_difference AS diff,
                   final_wins, final_losses, final_draws, final_rate, final_win_loss_difference AS final_diff
            FROM {} WHERE "athleteId" = %s AND "opponent_athleteId" = %s""").format(
            sql.Identifier(CUMULATIVE_TABLE)), (athlete_id, opponent_id)).fetchone()
    if not rows or record is None:
        return None
    # The running rates are worked out oldest first, then the list is turned newest first.
    rows.sort(key=lambda r: (r["date"] or "", _round_key(r["round"]), r["competition_id"] or 0, r["venue"] or ""))
    out = []
    tally = {"all": [0, 0, None], "final": [0, 0, None]}   # wins, races, rate after the last one
    for r in rows:
        race = {
            "date": r["date"], "venue": fix_mojibake.repair(r["venue"]), "competition": r["competition"],
            "round": r["round"], "final": r["final"],
            "result": _mark(r["result"]), "place": _place(r["pos"]), "wind": r["wind"],
            "opponent_result": _mark(r["opponent_result"]), "opponent_place": _place(r["opponent_pos"]),
            "winner": r["winner"], "final_rate": None, "final_change": None,
        }
        for kind, prefix in (("all", ""), ("final", "final_")):
            if kind == "final" and not r["final"]:
                continue
            t = tally[kind]
            t[0] += r["winner"] == "athlete"
            t[1] += 1
            rate = t[0] / t[1]
            race[prefix + "rate"] = rate
            race[prefix + "change"] = None if t[2] is None else rate - t[2]
            t[2] = rate
        out.append(race)
    out.reverse()
    same = athlete.norm == opponent.norm
    return {
        "athlete": {"id": athlete.id, "name": athlete.name},
        "opponent": {"id": opponent.id, "name": f"{opponent.name} ({opponent.id})" if same else opponent.name},
        "record": {k: record[k] for k in ("wins", "losses", "draws", "rate", "diff")},
        "final_record": {k[6:]: record[k] for k in ("final_wins", "final_losses", "final_draws", "final_rate", "final_diff")},
        "races": out,
    }
