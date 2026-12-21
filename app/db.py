import os
from contextlib import contextmanager

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_pool = None


def database_url():
    return os.environ.get("DATABASE_URL", "postgresql://sprint:sprint@localhost:5432/sprint")


def get_pool():
    # Created lazily so each gunicorn worker opens its own pool after forking.
    global _pool
    if _pool is None:
        _pool = ConnectionPool(database_url(), min_size=1, max_size=10, kwargs={"row_factory": dict_row}, open=True)
    return _pool


@contextmanager
def connection():
    """A pooled connection; commits on success, rolls back on error."""
    with get_pool().connection() as conn:
        yield conn
