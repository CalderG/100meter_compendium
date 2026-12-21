"""Browser UI for listing, filtering, creating, editing and deleting rows."""
import math
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_from_directory, url_for
from werkzeug.datastructures import MultiDict
from werkzeug.security import safe_join

from . import athletes, glicko_db, leaderboards, model_page, report, repo
from .db import connection
from .schema import ValidationError, get_dataset, list_datasets

bp = Blueprint("views", __name__)

PAGE_SIZES = (25, 50, 100, 250)
OPERATOR_LABELS = {
    "eq": "=", "ne": "≠", "lt": "<", "lte": "≤", "gt": ">", "gte": "≥",
    "contains": "contains", "isnull": "is empty", "notnull": "is not empty",
}


def _dataset(conn, table):
    ds = get_dataset(conn, table)
    if ds is None:
        abort(404)
    return ds


@bp.app_template_global()
def url_with(**changes):
    """Current URL with some query parameters replaced (None removes them)."""
    args = MultiDict(request.args)
    for key, value in changes.items():
        args.poplist(key)
        if value is not None:
            args[key] = value
    return url_for(request.endpoint, **request.view_args, **args.to_dict(flat=False))


def _filters_from_args():
    filters = []
    for col, op, val in zip(request.args.getlist("fcol"), request.args.getlist("fop"), request.args.getlist("fval")):
        if not col or op not in OPERATOR_LABELS:
            continue
        if op in ("isnull", "notnull"):
            filters.append((col, op, "true"))
        elif val != "":
            filters.append((col, op, val))
    return filters


@bp.get("/")
def index():
    """Landing page: the athlete search. The datasets and Glicko ratings are reached only from their top bar links."""
    return render_template("home.html")


@bp.get("/athlete/<int:athlete_id>")
def athlete(athlete_id):
    """One athlete's country, date of birth, personal and season bests and Glicko rating, their
    Olympic, World Championships and National Championships medals and rosettes beside those
    ("Championships"), their best ranks on the PB, FFTA and STF% leaderboards ("Peaks",
    leaderboards.peaks()) beside their results by year, or (?view=progression) their Glicko rating over
    time and best marks by year. Every year is in the page; ?year= picks the one shown first (the
    most recent by default)."""
    info = athletes.profile(athlete_id)
    if info is None:
        abort(404)
    results = athletes.results_by_year(athlete_id)
    years = [y for y, _ in results]
    year = request.args.get("year")
    year = year if year in years else (years[0] if years else None)
    view = "progression" if request.args.get("view") == "progression" else "results"
    return render_template("athlete.html", **info, results=results, year=year, view=view,
                           bests=athletes.best_progression(results), medals=athletes.medals(athlete_id),
                           peaks=leaderboards.peaks(athlete_id) if results else None)


@bp.get("/leaderboards")
def leaderboards_page():
    """Every athlete's season best in one year, fastest first. ?year= picks the year (the most recent
    by default), or ?from= and ?to= (YYYY-MM-DD) a date range instead, when the Season menu shows XXXX.
    ?wind=all includes wind-aided marks and ?wind=corrected shows time-corrected season bests;
    ?board=glicko shows Glicko ratings at the end of the period instead, ?board=fta finishing time
    averages (?fta=corrected, time-corrected), ?board=ffta finishing time averages of finals
    (?ffta=corrected), ?board=st percentages of sub-10 runs (?st=corrected)
    and ?board=stf percentages of sub-10 final runs (?stf=corrected).
    leaderboards.js fetches the list and swaps it when any of these is changed, without reloading."""
    years = leaderboards.years()
    year = request.args.get("year")
    year = year if year in years else (years[0] if years else None)
    period = leaderboards.season_period(year) if year else None
    if request.args.get("from") and request.args.get("to"):
        try:
            period = leaderboards.date_range(request.args["from"], request.args["to"])
        except ValidationError:
            pass
    wind = request.args.get("wind") if request.args.get("wind") in leaderboards.WINDS else "legal"
    board = request.args.get("board") if request.args.get("board") in ("glicko", "fta", "ffta", "st", "stf") else "bests"
    fta = request.args.get("fta") if request.args.get("fta") in leaderboards.FTA_MODES else "raw"
    ffta = request.args.get("ffta") if request.args.get("ffta") in leaderboards.FTA_MODES else "raw"
    st = request.args.get("st") if request.args.get("st") in leaderboards.FTA_MODES else "raw"
    stf = request.args.get("stf") if request.args.get("stf") in leaderboards.FTA_MODES else "raw"
    return render_template(
        "leaderboards.html", years=years, period=period,
        # The season the date range's Reset goes back to: the one picked last.
        reset_year=year, first_day=f"{years[-1]}-01-01" if years else None,
        last_day=f"{years[0]}-12-31" if years else None,
        wind=wind, board=board, fta=fta, ffta=ffta, st=st, stf=stf)


@bp.get("/records")
def records_page():
    """The world record's progression: a graph of it on the left, the records newest first on the
    right, and a slider for the date the list ends on (?date=, YYYY-MM-DD; today by default).
    records.js fetches the list from /api/records."""
    return render_template("records.html")


@bp.get("/models")
def model_results():
    """The Placement Prediction Model page: the report (report.py), without the model tabs, which are at
    /models/tabs. An older link to a model's tab (?model=...) goes on to it there."""
    model = request.args.get("model")
    if model in model_page.MODELS and model not in model_page.REPORTS:
        return redirect(url_for("views.model_tabs", **request.args))
    return render_template("model_results.html", report=report.report_view(), model=model_page.REPORTS[0],
                           models=model_page.MODELS, sections=[], feature_set="before",
                           reports=model_page.REPORTS)


@bp.get("/models/tabs")
def model_tabs():
    """The model tabs (model_page.SECTIONS): the latest results of a model (?model= a key of
    model_page.MODELS; LightGBM v3 w/ peaking by default) for one feature set (?set=before or stored),
    and its script."""
    model = request.args.get("model", model_page.DEFAULT_MODEL)
    if model not in model_page.MODELS or model in model_page.REPORTS:
        model = model_page.DEFAULT_MODEL
    feature_set = request.args.get("set", "before")
    # The LightGBM and CatBoost tuning and the small transformer are run on "before the race" only.
    if feature_set not in model_page.FEATURE_SETS or model in model_page.ONE_SET:
        feature_set = "before"
    common = dict(model=model, models=model_page.MODELS, sections=model_page.SECTIONS, feature_set=feature_set,
                  reports=model_page.REPORTS)
    results, saved = model_page.latest(model)
    page = None
    if results and feature_set in results["feature_sets"]:
        if model in model_page.TUNINGS:
            page = model_page.tuning_view(results, model)
        elif model in model_page.TRANSFORMERS:
            page = model_page.transformer_view(results)
        elif model == "bart":
            page = model_page.bart_view(results, feature_set)
        else:
            page = (model_page.view if model in model_page.BOOSTED else
                    model_page.bayesian_view if model in model_page.BAYESIAN else model_page.linear_view)(results, feature_set)
    return render_template("model_results.html", results=results, saved=saved, page=page, **common,
                           feature_sets=model_page.FEATURE_SETS,
                           boosted=model_page.BOOSTED, bayesian=model_page.BAYESIAN, tunings=model_page.TUNINGS,
                           transformers=model_page.TRANSFORMERS, one_set=model_page.ONE_SET,
                           code=model_page.highlighted_source(model))


@bp.get("/models/report/<path:filename>")
def report_file(filename):
    """The report's images (updated_report/..., e.g. report_images/x.png), for the report tab."""
    folder = report.report_folder()
    path = safe_join(str(folder), filename)
    if path is None or Path(path).suffix.lower() not in report.IMAGE_TYPES or not Path(path).is_file():
        abort(404)
    return send_from_directory(folder, filename, max_age=300)


@bp.get("/models/<script>.py")
def model_results_source(script):
    """A model script as plain text: a script of model_page.MODELS (lightgbm_v3.py); 404 for any other."""
    model = model_page.model_of_script(f"{script}.py")
    if model is None:
        abort(404)
    return model_page.source_text(model), 200, {"Content-Type": "text/plain; charset=utf-8"}


@bp.get("/datasets")
def datasets():
    with connection() as conn:
        datasets = [(ds, repo.count_rows(conn, ds)) for ds in list_datasets(conn)]
    return render_template("index.html", datasets=datasets)


def _grid(conn, ds, **extra):
    """Render one page of a table with the current search/filter/sort arguments."""
    try:
        page = max(1, int(request.args.get("page", 1)))
        per_page = int(request.args.get("per_page", 50))
    except ValueError:
        page, per_page = 1, 50
    per_page = per_page if per_page in PAGE_SIZES else 50
    sort = request.args.get("sort") or None
    descending = request.args.get("order") == "desc"
    search = request.args.get("search", "").strip()
    filters = _filters_from_args()
    error = None
    try:
        rows, total = repo.list_rows(conn, ds, filters, search, sort, descending, per_page, (page - 1) * per_page)
    except ValidationError as e:
        error, rows, total = str(e), [], 0
    pages = max(1, math.ceil(total / per_page))
    return render_template(
        "table.html", ds=ds, rows=rows, total=total, page=page, pages=pages, per_page=per_page,
        page_sizes=PAGE_SIZES, sort=sort, descending=descending, search=search, filters=filters,
        operators=OPERATOR_LABELS, error=error, **extra,
    )


@bp.get("/t/<table>")
def table(table):
    with connection() as conn:
        return _grid(conn, _dataset(conn, table))


# --- glicko_rankings (read-only) ------------------------------------------------

@bp.get("/glicko")
def glicko_index():
    try:
        with glicko_db.connection() as conn:
            tables = [(ds, repo.count_rows(conn, ds)) for ds in glicko_db.list_tables(conn)]
    except glicko_db.GlickoUnavailable:
        return render_template("glicko_index.html", tables=None, db=glicko_db.GLICKO_DB)
    return render_template("glicko_index.html", tables=tables, db=glicko_db.GLICKO_DB, examples=glicko_db.EXAMPLES)


@bp.get("/glicko/t/<table>")
def glicko_table(table):
    try:
        with glicko_db.connection() as conn:
            ds = glicko_db.get_table(conn, table)
            if ds is None:
                abort(404)
            return _grid(conn, ds, section="glicko")
    except glicko_db.GlickoUnavailable:
        return redirect(url_for("views.glicko_index"))


@bp.get("/glicko/query")
def glicko_query():
    text = request.args.get("sql", "")
    try:
        limit = int(request.args.get("limit", 500))
    except ValueError:
        limit = 500
    result = error = None
    if text.strip():
        try:
            result = glicko_db.run_query(text, limit)
        except ValidationError as e:
            error = str(e)
        except glicko_db.GlickoUnavailable:
            return redirect(url_for("views.glicko_index"))
    return render_template("glicko_query.html", sql_text=text or glicko_db.EXAMPLES["Current leaderboard"],
                           limit=limit, result=result, error=error, examples=glicko_db.EXAMPLES,
                           limits=(100, 500, 1000, glicko_db.QUERY_MAX_ROWS))


# --- Head-to-Head Network ------------------------------------------------------------------

@bp.get("/head-to-head")
def h2h_network_revamp():
    """Head to head networks over a field of stars, one per athlete."""
    return render_template("h2h_network.html", page_name="Head-to-Head Network",
                           page_endpoint="views.h2h_network_revamp")


@bp.get("/h2h-network/background-revamp")
def h2h_network_revamp_old():
    """The page's old address: links to it, ?athlete= and &vs= included, go to /head-to-head."""
    return redirect(url_for("views.h2h_network_revamp", **request.args.to_dict(flat=False)))


def _image_type(path):
    """Media type from the file's first bytes, so a mis-named file (stars.png is AVIF) still displays."""
    with open(path, "rb") as f:
        head = f.read(16)
    if head[4:8] == b"ftyp" and head[8:12] in (b"avif", b"avis"):
        return "image/avif"
    if head.startswith(bytes.fromhex("89504e47")):
        return "image/png"
    if head.startswith(bytes.fromhex("ffd8ff")):
        return "image/jpeg"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    return None


@bp.get("/images/<path:filename>")
def data_image(filename):
    """Files from the images folder next to the parquet files (mounted read-only at DATA_DIR)."""
    folder = Path(current_app.config["DATA_DIR"]) / "images"
    path = safe_join(str(folder), filename)
    if path is None or not Path(path).is_file():
        abort(404)
    return send_from_directory(folder, filename, mimetype=_image_type(path), max_age=86400)


@bp.route("/t/<table>/new", methods=["GET", "POST"])
def new_row(table):
    with connection() as conn:
        ds = _dataset(conn, table)
        values = request.form.to_dict() if request.method == "POST" else {}
        if request.method == "POST":
            try:
                row = repo.insert_row(conn, ds, values, blank_is_null=True)
            except ValidationError as e:
                flash(str(e), "error")
            else:
                flash(f"Created row {row[ds.pk]}.", "ok")
                return redirect(url_for("views.edit_row", table=table, pk=row[ds.pk]))
    return render_template("row_form.html", ds=ds, row=values, pk=None)


@bp.route("/t/<table>/<pk>", methods=["GET", "POST"])
def edit_row(table, pk):
    with connection() as conn:
        ds = _dataset(conn, table)
        if request.method == "POST":
            values = {c.name: request.form.get(c.name, "") for c in ds.editable_columns}
            try:
                row = repo.update_row(conn, ds, pk, values, blank_is_null=True)
            except ValidationError as e:
                flash(str(e), "error")
                return render_template("row_form.html", ds=ds, row=values, pk=pk), 400
            if row is None:
                abort(404)
            flash("Saved.", "ok")
            return redirect(url_for("views.edit_row", table=table, pk=pk))
        row = repo.get_row(conn, ds, pk)
    if row is None:
        abort(404)
    return render_template("row_form.html", ds=ds, row=row, pk=pk)


@bp.post("/t/<table>/<pk>/delete")
def delete_row(table, pk):
    with connection() as conn:
        ds = _dataset(conn, table)
        deleted = repo.delete_row(conn, ds, pk)
    flash(f"Deleted row {pk}." if deleted else f"Row {pk} no longer exists.", "ok" if deleted else "error")
    target = request.form.get("next", "")
    # Only follow same-site paths.
    if not target.startswith("/") or target.startswith("//"):
        target = url_for("views.table", table=table)
    return redirect(target)
