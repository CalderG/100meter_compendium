"""JSON REST API: /api/tables/<table>/rows[/<pk>], read-only /api/glicko/..., /api/h2h/..., /api/athletes and /api/leaderboards."""
import csv
import io

from flask import Blueprint, Response, abort, jsonify, request, url_for

from . import athletes, countries, glicko_db, h2h_network, leaderboards, repo
from .db import connection
from .loader import export_parquet
from .schema import ValidationError, get_dataset, list_datasets

bp = Blueprint("api", __name__, url_prefix="/api")

RESERVED = {"limit", "offset", "sort", "order", "search"}


def _dataset(conn, table):
    ds = get_dataset(conn, table)
    if ds is None:
        abort(404)
    return ds


def _describe(conn, ds):
    return {
        "table": ds.table,
        "source_file": ds.source_file,
        "primary_key": ds.pk,
        "synthetic_primary_key": ds.synthetic_pk,
        "row_count": repo.count_rows(conn, ds),
        "columns": [{"name": c.name, "type": c.data_type, "computed": c.computed} for c in ds.columns],
    }


def _int_arg(name, default):
    try:
        return int(request.args.get(name, default))
    except ValueError:
        raise ValidationError(f"{name} must be an integer") from None


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValidationError("Request body must be a JSON object of column values")
    return data


@bp.get("/tables")
def tables():
    with connection() as conn:
        return jsonify([_describe(conn, ds) for ds in list_datasets(conn)])


@bp.get("/tables/<table>")
def table_info(table):
    with connection() as conn:
        return jsonify(_describe(conn, _dataset(conn, table)))


def _list_rows(conn, ds):
    """Rows for ?col=value / col__op=value filters, search, sort, order, limit, offset."""
    filters = []
    for key, value in request.args.items(multi=True):
        if key in RESERVED:
            continue
        column, _, op = key.partition("__")
        filters.append((column, op or "eq", value))
    order = request.args.get("order", "asc").lower()
    if order not in ("asc", "desc"):
        raise ValidationError("order must be asc or desc")
    limit, offset = _int_arg("limit", 50), _int_arg("offset", 0)
    rows, total = repo.list_rows(
        conn, ds, filters, request.args.get("search"), request.args.get("sort"), order == "desc", limit, offset
    )
    return jsonify(total=total, limit=min(max(limit, 1), repo.MAX_LIMIT), offset=max(offset, 0), rows=rows)


@bp.get("/tables/<table>/rows")
def list_rows(table):
    with connection() as conn:
        return _list_rows(conn, _dataset(conn, table))


@bp.post("/tables/<table>/rows")
def create_row(table):
    with connection() as conn:
        ds = _dataset(conn, table)
        row = repo.insert_row(conn, ds, _body())
    location = url_for("api.get_row", table=table, pk=row[ds.pk])
    return jsonify(row), 201, {"Location": location}


@bp.get("/tables/<table>/rows/<pk>")
def get_row(table, pk):
    with connection() as conn:
        row = repo.get_row(conn, _dataset(conn, table), pk)
    if row is None:
        abort(404)
    return jsonify(row)


@bp.route("/tables/<table>/rows/<pk>", methods=["PUT", "PATCH"])
def update_row(table, pk):
    with connection() as conn:
        ds = _dataset(conn, table)
        data = _body()
        if request.method == "PUT":
            # PUT replaces the whole row: columns left out become NULL.
            data = {c.name: data.get(c.name) for c in ds.editable_columns} | {
                k: v for k, v in data.items() if k not in {c.name for c in ds.columns}
            }
        row = repo.update_row(conn, ds, pk, data)
    if row is None:
        abort(404)
    return jsonify(row)


@bp.delete("/tables/<table>/rows/<pk>")
def delete_row(table, pk):
    with connection() as conn:
        deleted = repo.delete_row(conn, _dataset(conn, table), pk)
    if not deleted:
        abort(404)
    return "", 204


@bp.get("/tables/<table>/export")
def export(table):
    with connection() as conn:
        ds = _dataset(conn, table)
        data = export_parquet(conn, ds)
    return Response(
        data,
        mimetype="application/vnd.apache.parquet",
        headers={"Content-Disposition": f'attachment; filename="{ds.source_file}"'},
    )


# --- glicko_rankings (read-only) ------------------------------------------------

def _glicko_table(conn, table):
    ds = glicko_db.get_table(conn, table)
    if ds is None:
        abort(404)
    return ds


@bp.get("/glicko/tables")
def glicko_tables():
    with glicko_db.connection() as conn:
        return jsonify([
            {"table": ds.table, "database": glicko_db.GLICKO_DB, "primary_key": ds.pk,
             "row_count": repo.count_rows(conn, ds),
             "columns": [{"name": c.name, "type": c.data_type} for c in ds.columns]}
            for ds in glicko_db.list_tables(conn)
        ])


@bp.get("/glicko/tables/<table>/rows")
def glicko_rows(table):
    with glicko_db.connection() as conn:
        return _list_rows(conn, _glicko_table(conn, table))


@bp.get("/glicko/tables/<table>/rows/<pk>")
def glicko_row(table, pk):
    with glicko_db.connection() as conn:
        row = repo.get_row(conn, _glicko_table(conn, table), pk)
    if row is None:
        abort(404)
    return jsonify(row)


@bp.route("/glicko/query", methods=["GET", "POST"])
def glicko_query():
    """Run one read-only query. GET ?sql=...&limit=...&format=json|csv, or POST {"sql", "limit"}."""
    body = request.get_json(silent=True) if request.method == "POST" else None
    args = body if isinstance(body, dict) else request.values
    try:
        limit = int(args.get("limit", 500))
    except (TypeError, ValueError):
        raise ValidationError("limit must be an integer") from None
    result = glicko_db.run_query(args.get("sql", ""), limit)
    if (args.get("format") or request.args.get("format")) == "csv":
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(result["columns"])
        writer.writerows(["" if v is None else v for v in row] for row in result["rows"])
        return Response(out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="glicko_query.csv"'})
    return jsonify(result)


# --- H2H Network ------------------------------------------------------------------

@bp.get("/athletes")
def athlete_search():
    """Name suggestions for the home page: ?q=<text>. Each has athleteId, country, personal best, active years and peak rating."""
    return jsonify(athletes.search(request.args.get("q", "")))


@bp.get("/athletes/<int:athlete_id>/ratings")
def athlete_ratings(athlete_id):
    """The athlete's Glicko rating after each race, oldest first, with each race's date, venue, country,
    round, result and place. 404 for an unknown athleteId; 503 until `flask build-glicko` has been run."""
    if athletes.index().by_id.get(athlete_id) is None:
        abort(404)
    return jsonify(athletes.ratings(athlete_id))


def _leaderboard_period(year):
    """A season by its year, or with "range" in its place, the dates in ?from= and ?to= (YYYY-MM-DD)."""
    if year == "range":
        return leaderboards.date_range(request.args.get("from"), request.args.get("to"))
    if year not in leaderboards.years():
        abort(404)
    return leaderboards.season_period(year)


def _leaderboard_mode(name, allowed, default):
    value = request.args.get(name, default)
    if value not in allowed:
        raise ValidationError(f"{name} must be one of: {', '.join(allowed)}")
    return value


@bp.get("/leaderboards/<year>")
def leaderboard(year):
    """Best marks in the season (or /range?from=&to=), fastest first; ?wind=all includes wind-aided
    marks, ?wind=corrected is time-corrected."""
    return jsonify(leaderboards.bests(_leaderboard_period(year), _leaderboard_mode("wind", leaderboards.WINDS, "legal")))


@bp.get("/leaderboards/<year>/ratings")
def leaderboard_ratings(year):
    """Glicko ratings at the end of the season (or /range?from=&to=), highest first."""
    return jsonify(leaderboards.ratings(_leaderboard_period(year)))


@bp.get("/leaderboards/<year>/averages")
def leaderboard_averages(year):
    """Finishing time averages in the season (or /range?from=&to=), fastest first; ?mode=corrected
    averages time-corrected results."""
    return jsonify(leaderboards.averages(_leaderboard_period(year),
                                         _leaderboard_mode("mode", leaderboards.FTA_MODES, "raw")))


@bp.get("/leaderboards/<year>/averages-finals")
def leaderboard_averages_finals(year):
    """As /averages, counting finals only: the mean of each athlete's finals."""
    return jsonify(leaderboards.averages(_leaderboard_period(year),
                                         _leaderboard_mode("mode", leaderboards.FTA_MODES, "raw"), finals=True))


@bp.get("/leaderboards/<year>/sub10")
def leaderboard_sub10(year):
    """Percentages of sub-10 runs in the season (or /range?from=&to=), highest first; ?mode=corrected
    uses time-corrected results."""
    return jsonify(leaderboards.sub10(_leaderboard_period(year),
                                      _leaderboard_mode("mode", leaderboards.FTA_MODES, "raw")))


@bp.get("/leaderboards/<year>/sub10-finals")
def leaderboard_sub10_finals(year):
    """As /sub10, counting finals only: the percentage of each athlete's finals that are sub-10."""
    return jsonify(leaderboards.sub10(_leaderboard_period(year),
                                      _leaderboard_mode("mode", leaderboards.FTA_MODES, "raw"), finals=True))


@bp.get("/records")
def records():
    """The world record's progression (fastest wind-legal mark), oldest first; ?age=u20, u18 or u16
    for the age group's (senior, the default, is the world record), and ?area=africa, asia,
    australia, europe, north_america or south_america for the continent's (world by default)."""
    return jsonify(leaderboards.records(_leaderboard_mode("age", tuple(leaderboards.AGE_GROUPS), "senior"),
                                        _leaderboard_mode("area", leaderboards.AREAS, "world")))


@bp.get("/h2h/athletes")
def h2h_athletes():
    """Name suggestions: ?q=<text>. Each has athleteId, personal best, active years and peak rating."""
    return jsonify(h2h_network.search(request.args.get("q", "")))


@bp.get("/h2h/network/<int:athlete_id>")
def h2h_athlete_network(athlete_id):
    """The athlete and their wins, losses, draws, rate and win_loss_difference against each opponent.
    The athlete also has the country of their most recent race, as on their page (the athlete
    index's): its code ("country"), name ("country_name") and whether it has a flag ("flag"),
    all None or false when unknown."""
    data = h2h_network.network(athlete_id)
    if data is None:
        abort(404)
    a = athletes.index().by_id.get(athlete_id)
    country = a.country if a else None
    data["athlete"].update(country=country, country_name=countries.name(country) if country else None,
                           flag=bool(country) and countries.has_flag(country))
    return jsonify(data)


@bp.get("/h2h/field")
def h2h_field():
    """Every athleteId in the race table (each as the gap from the one before) and its star colour (g, b or w)."""
    resp = jsonify(h2h_network.field())
    resp.cache_control.max_age = 600
    return resp


@bp.get("/h2h/races/<int:athlete_id>/<int:opponent_id>")
def h2h_races(athlete_id, opponent_id):
    """Every race the two ran together, newest first: results, places, winner, whether it was a final, and
    the win rate after each over all races and over finals only; plus both records from cumulative_h2h_records."""
    data = h2h_network.races(athlete_id, opponent_id)
    if data is None:
        abort(404)
    return jsonify(data)
