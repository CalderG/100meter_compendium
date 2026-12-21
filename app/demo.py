"""Read-only demo mode, switched on by DEMO_MODE=1 (docker-compose.demo.yml only).

In demo mode the server refuses, before any view or database code runs:
  - every request that is not GET, HEAD or OPTIONS (all row creates, edits and deletes,
    from the HTML forms and the JSON API alike), and
  - the GET routes that edit rows, run free-form SQL or download whole tables.
Templates also get `demo_mode`, to hide the links to these. Hiding is only tidiness;
the refusal here is what protects the data, together with the demo's read-only
database login (demo/demo_web_role.sql).

With DEMO_MODE unset nothing here changes the research site's behaviour.
"""
import os

from flask import jsonify, request

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Endpoints refused in demo mode whatever the method.
BLOCKED_ENDPOINTS = frozenset({
    "views.new_row", "views.edit_row", "views.delete_row",
    "views.glicko_query",
    "api.create_row", "api.update_row", "api.delete_row",
    "api.export",
    "api.glicko_query",
})

MESSAGE = "This is a read-only demo: this action is not available."


def enabled():
    return os.environ.get("DEMO_MODE", "").strip().lower() in ("1", "true", "yes", "on")


def install(app):
    app.config["DEMO_MODE"] = enabled()

    @app.context_processor
    def demo_flag():
        return {"demo_mode": app.config["DEMO_MODE"]}

    if not app.config["DEMO_MODE"]:
        return

    @app.before_request
    def refuse_changes():
        if request.method in SAFE_METHODS and request.endpoint not in BLOCKED_ENDPOINTS:
            return None
        if request.path.startswith("/api/"):
            return jsonify(error=MESSAGE), 403
        return MESSAGE, 403, {"Content-Type": "text/plain; charset=utf-8"}
