"""Demo mode (app/demo.py) refuses every change, SQL and export request before any view runs,
and with DEMO_MODE unset leaves those routes exactly as they were.

Each view is swapped for a stub, so no database is needed: a request that reaches the stub
got past the demo gate. Run: python -m pytest tests (from the repository root)."""
import pytest

from app import create_app

# (method, path, endpoint) for every route that changes data, runs SQL or downloads a table.
BLOCKED = [
    ("GET", "/t/rankingdata/new", "views.new_row"),
    ("POST", "/t/rankingdata/new", "views.new_row"),
    ("GET", "/t/rankingdata/1", "views.edit_row"),
    ("POST", "/t/rankingdata/1", "views.edit_row"),
    ("POST", "/t/rankingdata/1/delete", "views.delete_row"),
    ("GET", "/glicko/query?sql=select+1", "views.glicko_query"),
    ("POST", "/api/tables/rankingdata/rows", "api.create_row"),
    ("PUT", "/api/tables/rankingdata/rows/1", "api.update_row"),
    ("PATCH", "/api/tables/rankingdata/rows/1", "api.update_row"),
    ("DELETE", "/api/tables/rankingdata/rows/1", "api.delete_row"),
    ("GET", "/api/tables/rankingdata/export", "api.export"),
    ("GET", "/api/glicko/query?sql=select+1", "api.glicko_query"),
    ("POST", "/api/glicko/query", "api.glicko_query"),
]

# Read-only routes that must still work in demo mode.
ALLOWED = [
    ("GET", "/", "views.index"),
    ("GET", "/datasets", "views.datasets"),
    ("GET", "/t/rankingdata", "views.table"),
    ("GET", "/glicko", "views.glicko_index"),
    ("GET", "/api/tables/rankingdata/rows", "api.list_rows"),
    ("GET", "/api/records", "api.records"),
]


def make_app(monkeypatch, demo):
    if demo:
        monkeypatch.setenv("DEMO_MODE", "1")
    else:
        monkeypatch.delenv("DEMO_MODE", raising=False)
    app = create_app()
    app.config["TESTING"] = True
    for endpoint in app.view_functions:
        if endpoint != "static":
            app.view_functions[endpoint] = lambda **kwargs: ("reached view", 200)
    return app


@pytest.mark.parametrize("method,path,endpoint", BLOCKED)
def test_demo_refuses(monkeypatch, method, path, endpoint):
    client = make_app(monkeypatch, demo=True).test_client()
    resp = client.open(path, method=method, json={"x": 1} if method != "GET" else None)
    assert resp.status_code == 403
    assert b"reached view" not in resp.data
    if path.startswith("/api/"):
        assert "read-only demo" in resp.get_json()["error"]


@pytest.mark.parametrize("method,path,endpoint", BLOCKED)
def test_research_site_unchanged(monkeypatch, method, path, endpoint):
    app = make_app(monkeypatch, demo=False)
    with app.test_request_context(path.split("?")[0], method=method):
        from flask import request
        assert request.url_rule.endpoint == endpoint
    resp = app.test_client().open(path, method=method, json={"x": 1} if method != "GET" else None)
    assert resp.status_code == 200 and resp.data == b"reached view"


@pytest.mark.parametrize("method,path,endpoint", ALLOWED)
def test_demo_still_serves_reads(monkeypatch, method, path, endpoint):
    resp = make_app(monkeypatch, demo=True).test_client().open(path, method=method)
    assert resp.status_code == 200 and resp.data == b"reached view"


def test_unknown_write_refused(monkeypatch):
    """A write to any path, even one that is not a route, is refused in demo mode."""
    resp = make_app(monkeypatch, demo=True).test_client().post("/records")
    assert resp.status_code == 403


def test_registry_ddl_skipped_in_demo(monkeypatch):
    from app import schema

    class NoDDL:
        def execute(self, *a, **k):
            raise AssertionError("ran DDL in demo mode")

    monkeypatch.setenv("DEMO_MODE", "1")
    schema.ensure_registry(NoDDL())

    ran = []

    class Recorder:
        def execute(self, q, *a, **k):
            ran.append(q)

    monkeypatch.delenv("DEMO_MODE")
    schema.ensure_registry(Recorder())
    assert ran == [schema.REGISTRY_DDL]
