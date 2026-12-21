import datetime
import decimal
import logging
import mimetypes
import os

import click
import psycopg
from flask import Flask, jsonify, request
from flask.json.provider import DefaultJSONProvider

from .db import database_url
from .schema import ValidationError


class JSONProvider(DefaultJSONProvider):
    @staticmethod
    def default(o):
        if isinstance(o, (datetime.date, datetime.datetime)):
            return o.isoformat()
        if isinstance(o, decimal.Decimal):
            return float(o)
        return DefaultJSONProvider.default(o)


# The slim image's mimetypes has no entry for .ttf (the home page's font, static/font).
mimetypes.add_type("font/ttf", ".ttf")


def create_app():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = Flask(__name__)
    app.json = JSONProvider(app)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-only-change-me")
    app.config["DATA_DIR"] = os.environ.get("DATA_DIR", "/data")

    from . import demo
    demo.install(app)

    from .api import bp as api_bp
    from .views import bp as views_bp

    app.register_blueprint(api_bp)
    app.register_blueprint(views_bp)

    def wants_json():
        return request.path.startswith("/api/")

    @app.errorhandler(ValidationError)
    def validation_error(e):
        if wants_json():
            return jsonify(error=str(e)), 400
        return str(e), 400

    @app.errorhandler(psycopg.errors.UniqueViolation)
    def conflict(e):
        msg = "A row with that key already exists"
        return (jsonify(error=msg), 409) if wants_json() else (msg, 409)

    from .glicko_db import GlickoUnavailable

    @app.errorhandler(GlickoUnavailable)
    def glicko_unavailable(e):
        msg = f"The {e} database has not been built; run `flask build-glicko`"
        return (jsonify(error=msg), 503) if wants_json() else (msg, 503)

    from .h2h_network import H2HUnavailable

    @app.errorhandler(H2HUnavailable)
    def h2h_unavailable(e):
        msg = f"The {e} table has not been built; run `python -m app.sprinter_h2h`"
        return (jsonify(error=msg), 503) if wants_json() else (msg, 503)

    @app.errorhandler(psycopg.DataError)
    def data_error(e):
        msg = f"Invalid value: {e.diag.message_primary or e}"
        return (jsonify(error=msg), 400) if wants_json() else (msg, 400)

    for code, name in ((404, "Not found"), (405, "Method not allowed")):
        app.register_error_handler(
            code, lambda e, code=code, name=name: (jsonify(error=name), code) if wants_json() else e
        )

    @app.cli.command("load-data")
    @click.option("--force", is_flag=True, help="Drop and reload tables that were already imported.")
    def load_data(force):
        """Import every parquet file in DATA_DIR into PostgreSQL."""
        from .loader import load_all

        with psycopg.connect(database_url()) as conn:
            for table, rows in load_all(conn, app.config["DATA_DIR"], force=force):
                click.echo(f"{table}: " + ("already loaded" if rows is None else f"loaded {rows} rows"))

    @app.cli.command("build-glicko")
    @click.option("--option", default="corrected", show_default=True, help="rankingSystem.OPTIONS preset.")
    @click.option("--target-db", default="glicko_rankings", show_default=True, help="Database to write ratings to.")
    @click.option("--limit", type=int, help="Only read the first N rows (testing).")
    @click.option("--source-table", default=None, help="Table in the sprint database to read (default: dbBuilder.DEFAULT_SOURCE_TABLE).")
    def build_glicko(option, target_db, limit, source_table):
        """Rebuild Glicko ratings from rankingdata into the glicko_rankings database."""
        from . import dbBuilder, glicko_db

        dbBuilder.build(option, target_db=target_db, source_table=source_table or dbBuilder.DEFAULT_SOURCE_TABLE, limit=limit)
        if target_db == glicko_db.GLICKO_DB and glicko_db.ensure_reader():
            click.echo(f"read-only login {glicko_db.READER_ROLE} granted SELECT on {target_db}")

    @app.cli.command("glicko-reader")
    def glicko_reader():
        """Create/refresh the read-only login used by the Glicko SQL query page."""
        from . import glicko_db

        if glicko_db.ensure_reader():
            click.echo(f"{glicko_db.READER_ROLE}: SELECT-only access to {glicko_db.GLICKO_DB}")
        else:
            click.echo(f"{glicko_db.GLICKO_DB} not built yet; skipping (run flask build-glicko)")

    @app.cli.command("compare-features")
    @click.option("--reference", default="rankingdata_v14", show_default=True, help="Table holding the stored values.")
    @click.option("--samples", default=5, show_default=True, help="Mismatching rows to show per column.")
    @click.option("--csv", "csv_path", type=click.Path(dir_okay=False), help="Also write every mismatching row here.")
    @click.option("--exclude", multiple=True, help="Column to leave out of the CSV (repeatable).")
    @click.option("--pair-via", help="Table in the same row order as --reference that has the original-position index.")
    def compare_features(reference, samples, csv_path, exclude, pair_via):
        """Compare SQL-derived columns in rankingdata_static_reranked against a reference table."""
        from . import compare

        with psycopg.connect(database_url()) as conn:
            click.echo(compare.format_report(*compare.run(conn, reference, samples, pair_via), show_examples=samples > 0))
            if csv_path:
                n, flagged = compare.write_mismatch_csv(conn, csv_path, reference, exclude, pair_via)
                click.echo(f"\nWrote {n:,} mismatching rows to {csv_path} (columns: {', '.join(flagged) or 'none'})")

    return app
