"""Accuracy check: SQL-derived columns in rankingdata_static_reranked vs the stored columns in a reference table.

Rows are paired by their original position. For rankingData_v14 that is simply the
import order (_row_id). A reference saved with its pandas index (e.g. rankingData_v15,
re-sorted by athlete and date) carries the original position in __index_level_0__,
so row i of that index pairs with static row i + 1. A reference saved without that
index but in the same row order as one that has it (e.g. rankingData_v17, which is
v16 with the index reset) is paired through that table with pair_via. The pairing
is verified on the base columns before any derived column is scored.
"""
import csv

from psycopg.rows import dict_row

from . import features

STATIC = "rankingdata_static_reranked"
PANDAS_INDEX = "__index_level_0__"
BASE_COLUMNS = ["athleteId", "date", "result", "wind", "altitude", "pos", "Round", "dateOfBirth"]
CONTEXT_COLUMNS = ["athleteId", "name", "country", "date", "venue", "competition", "Round", "pos",
                   "result", "wind", "altitude", "time-corrected"]
REL_TOLERANCE = 1e-9


def _q(name):
    return '"' + name.replace('"', '""') + '"'


def _close(c):
    return (f"(s.{c} IS NOT DISTINCT FROM v.{c} OR "
            f"coalesce(abs(s.{c} - v.{c}) <= {REL_TOLERANCE} * greatest(1, abs(v.{c})), false))")


def _columns(cur, table):
    cols = {r["column_name"] for r in cur.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s",
        (table,)).fetchall()}
    if not cols:
        raise ValueError(f"Table {table!r} does not exist; is its parquet file loaded?")
    return cols


def _pairing(cur, reference, pair_via=None):
    cols = _columns(cur, reference)
    if pair_via:
        if PANDAS_INDEX not in _columns(cur, pair_via):
            raise ValueError(f"{pair_via!r} has no {PANDAS_INDEX} column to pair through")
        # Same row order as pair_via: row n of the reference is row n of pair_via.
        return (f"{STATIC} s JOIN {_q(pair_via)} p ON p.{_q(PANDAS_INDEX)} + 1 = s._row_id "
                f"JOIN {_q(reference)} v ON v._row_id = p._row_id", "p._row_id", "v._row_id")
    if PANDAS_INDEX in cols:
        return (f"{STATIC} s JOIN {_q(reference)} v ON v.{_q(PANDAS_INDEX)} + 1 = s._row_id",
                f"v.{_q(PANDAS_INDEX)} + 1", "v._row_id")
    return f"{STATIC} s JOIN {_q(reference)} v ON v._row_id = s._row_id", "s._row_id", "v._row_id"


def run(conn, reference="rankingdata_v14", samples=5, pair_via=None):
    cur = conn.cursor(row_factory=dict_row)
    join, _, ref_row = _pairing(cur, reference, pair_via)
    counts = cur.execute(
        f"SELECT (SELECT count(*) FROM {STATIC}) AS static_rows, (SELECT count(*) FROM {_q(reference)}) AS reference_rows"
    ).fetchone()
    base_diff = " OR ".join(f"s.{_q(c)} IS DISTINCT FROM v.{_q(c)}" for c in BASE_COLUMNS)
    pairing = cur.execute(
        f"SELECT count(*) AS paired, count(*) FILTER (WHERE {base_diff}) AS base_mismatches FROM {join}"
    ).fetchone()

    results = []
    # Columns added since the reference was built (e.g. the home/away medians) have nothing to check against.
    in_reference = _columns(cur, reference)
    for name in [c for c in features.COMPUTED_COLUMNS if c in in_reference]:
        c = _q(name)
        close = _close(c)
        stats = cur.execute(
            f"""SELECT count(*) FILTER (WHERE {close}) AS matched,
                       count(*) FILTER (WHERE s.{c} IS NULL AND v.{c} IS NOT NULL) AS sql_null_only,
                       count(*) FILTER (WHERE s.{c} IS NOT NULL AND v.{c} IS NULL) AS parquet_null_only,
                       max(abs(s.{c} - v.{c})) AS max_abs_diff
                FROM {join}"""
        ).fetchone()
        stats["examples"] = cur.execute(
            f"""SELECT s._row_id, {ref_row} AS ref_row, s."athleteId", s.date, s."Round",
                       s.{c} AS sql_value, v.{c} AS parquet_value
                FROM {join} WHERE NOT {close} ORDER BY s._row_id LIMIT %s""",
            (samples,),
        ).fetchall() if samples else []
        stats["column"] = name
        stats["kind"] = "generated" if name in features.GENERATED else "trigger"
        stats["mismatched"] = pairing["paired"] - stats["matched"]
        stats["match_pct"] = 100.0 * stats["matched"] / pairing["paired"] if pairing["paired"] else 0.0
        results.append(stats)
    return reference, counts, pairing, results


def write_mismatch_csv(conn, path, reference="rankingdata_v14", exclude=(), pair_via=None):
    """One CSV row per paired row where any derived column (except `exclude`) disagrees."""
    cur = conn.cursor(row_factory=dict_row)
    join, _, ref_row = _pairing(cur, reference, pair_via)
    in_reference = _columns(cur, reference)
    columns = [c for c in features.COMPUTED_COLUMNS if c not in set(exclude) and c in in_reference]
    # Only columns that actually disagree somewhere get value columns in the file.
    flagged = [c for c in columns
               if cur.execute(f"SELECT EXISTS (SELECT 1 FROM {join} WHERE NOT {_close(_q(c))})").fetchone()["exists"]]
    label = reference.removeprefix("rankingdata_")
    mismatch_list = "concat_ws('; ', " + ", ".join(
        f"CASE WHEN NOT {_close(_q(c))} THEN '{c}' END" for c in flagged) + ")" if flagged else "''"
    values = ", ".join(f"s.{_q(c)} AS {_q(c + '_sql')}, v.{_q(c)} AS {_q(c + '_' + label)}" for c in flagged)
    rows = cur.execute(
        f"""SELECT * FROM (
                SELECT s._row_id AS "static row (1-based)", {ref_row} AS {_q(label + ' row (1-based)')},
                       {", ".join(f"s.{_q(c)}" for c in CONTEXT_COLUMNS)},
                       {mismatch_list} AS mismatched_columns{", " + values if values else ""}
                FROM {join}) x
            WHERE mismatched_columns <> ''
            ORDER BY "athleteId", date, "static row (1-based)" """
    ).fetchall()
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        header = (["static row (1-based)", f"{label} row (1-based)", *CONTEXT_COLUMNS, "mismatched_columns"]
                  + [h for c in flagged for h in (f"{c}_sql", f"{c}_{label}")])
        writer.writerow(header)
        for r in rows:
            writer.writerow(["" if r[h] is None else r[h] for h in header])
    return len(rows), flagged


def format_report(reference, counts, pairing, results, show_examples=True):
    lines = [
        f"{STATIC}: {counts['static_rows']:,} rows   {reference}: {counts['reference_rows']:,} rows",
        f"Paired rows: {pairing['paired']:,}   base-column mismatches in pairing: {pairing['base_mismatches']:,}",
        f"Match = equal, both NULL, or |diff| <= {REL_TOLERANCE:g} x max(1, |value|)",
        "",
        f"{'column':42} {'kind':9} {'match %':>9} {'mismatched':>10} {'SQL-only NULL':>13} {'parquet-only NULL':>17} {'max |diff|':>12}",
    ]
    for r in results:
        diff = "" if r["max_abs_diff"] is None else f"{r['max_abs_diff']:.3g}"
        lines.append(
            f"{r['column']:42} {r['kind']:9} {r['match_pct']:9.4f} {r['mismatched']:10,} "
            f"{r['sql_null_only']:13,} {r['parquet_null_only']:17,} {diff:>12}"
        )
    exact = sum(r["mismatched"] == 0 for r in results)
    lines += ["", f"{exact} of {len(results)} columns match on every row."]
    if show_examples:
        for r in results:
            if r["examples"]:
                lines.append(f"\n{r['column']} — first mismatches (static row, {reference} row, athleteId, date, Round, SQL, parquet):")
                for e in r["examples"]:
                    lines.append(
                        f"  {e['_row_id']:>7} {e['ref_row']:>7} {e['athleteId']:>9} {e['date']} {e['Round']:<15} "
                        f"{e['sql_value']!s:>22} {e['parquet_value']!s:>22}"
                    )
    return "\n".join(lines)
