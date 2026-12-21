"""Dataset metadata: which tables came from which parquet files, and their columns."""
from dataclasses import dataclass
import math
import re
from pathlib import Path

from psycopg.rows import tuple_row

INT_TYPES = {"smallint", "integer", "bigint"}
FLOAT_TYPES = {"real", "double precision", "numeric"}
TEXT_TYPES = {"text", "character varying", "character"}

REGISTRY_DDL = """
CREATE TABLE IF NOT EXISTS _datasets (
    table_name   TEXT PRIMARY KEY,
    source_file  TEXT NOT NULL,
    pk_column    TEXT NOT NULL,
    synthetic_pk BOOLEAN NOT NULL,
    loaded_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE _datasets ADD COLUMN IF NOT EXISTS computed_columns TEXT[] NOT NULL DEFAULT '{}'
"""


class ValidationError(ValueError):
    pass


@dataclass(frozen=True)
class Column:
    name: str
    data_type: str
    computed: bool = False  # derived by the database; never written by the app

    @property
    def kind(self):
        if self.data_type in INT_TYPES:
            return "int"
        if self.data_type in FLOAT_TYPES:
            return "float"
        if self.data_type == "boolean":
            return "bool"
        if self.data_type in TEXT_TYPES:
            return "text"
        return "other"


@dataclass(frozen=True)
class Dataset:
    table: str
    source_file: str
    pk: str
    synthetic_pk: bool
    columns: tuple
    read_only: bool = False  # browse-only (e.g. the glicko_rankings tables)

    def column(self, name):
        for c in self.columns:
            if c.name == name:
                return c
        return None

    @property
    def pk_column(self):
        return self.column(self.pk)

    @property
    def editable_columns(self):
        return [c for c in self.columns if c.name != self.pk and not c.computed]

    @property
    def input_columns(self):
        """Columns a new row can be given: the key plus every non-computed column."""
        return [c for c in self.columns if not c.computed]

    @property
    def text_columns(self):
        return [c for c in self.columns if c.kind == "text"]


# The tables of the parquet files that aren't named after their file.
TABLE_NAMES = {"rankingData_static_reranked_wikiRounds.parquet": "rankingdata"}


def table_name_for(path):
    if Path(path).name in TABLE_NAMES:
        return TABLE_NAMES[Path(path).name]
    name = re.sub(r"[^a-z0-9_]+", "_", Path(path).stem.lower()).strip("_")
    return name if name and not name[0].isdigit() else f"t_{name}"


def fetch_tuples(conn, query, params=()):
    with conn.cursor(row_factory=tuple_row) as cur:
        return cur.execute(query, params).fetchall()


def ensure_registry(conn):
    # The demo serves a restored snapshot that already has _datasets, through a read-only
    # login that may not run DDL, so the demo skips this.
    from .demo import enabled as demo_mode
    if demo_mode():
        return
    conn.execute(REGISTRY_DDL)


def list_datasets(conn):
    ensure_registry(conn)
    rows = fetch_tuples(conn, "SELECT table_name, source_file, pk_column, synthetic_pk, computed_columns FROM _datasets ORDER BY table_name")
    return [_build(conn, *r) for r in rows]


def get_dataset(conn, table):
    ensure_registry(conn)
    rows = fetch_tuples(
        conn,
        "SELECT table_name, source_file, pk_column, synthetic_pk, computed_columns FROM _datasets WHERE table_name = %s",
        (table,),
    )
    return _build(conn, *rows[0]) if rows else None


def _build(conn, table, source_file, pk, synthetic_pk, computed):
    cols = fetch_tuples(
        conn,
        """SELECT column_name, data_type FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position""",
        (table,),
    )
    return Dataset(table, source_file, pk, synthetic_pk, tuple(Column(n, t, n in computed) for n, t in cols))


def coerce(column, value, blank_is_null=False):
    """Convert an incoming value (JSON or form string) to the column's Python type."""
    if value is None:
        return None
    if isinstance(value, str) and value.strip() == "" and (blank_is_null or column.kind != "text"):
        return None
    kind = column.kind
    try:
        if kind == "int":
            if isinstance(value, bool):
                raise ValueError
            if isinstance(value, float):
                if not value.is_integer():
                    raise ValueError
                return int(value)
            return int(str(value).strip())
        if kind == "float":
            if isinstance(value, bool):
                raise ValueError
            result = float(str(value).strip()) if isinstance(value, str) else float(value)
            if math.isnan(result) or math.isinf(result):
                raise ValueError
            return result
        if kind == "bool":
            if isinstance(value, bool):
                return value
            text = str(value).strip().lower()
            if text in ("true", "t", "1", "yes"):
                return True
            if text in ("false", "f", "0", "no"):
                return False
            raise ValueError
    except (TypeError, ValueError):
        raise ValidationError(f"{column.name}: {value!r} is not a valid {column.data_type}") from None
    if isinstance(value, (dict, list)):
        raise ValidationError(f"{column.name}: expected a scalar value")
    # Text, dates and timestamps are passed through; PostgreSQL validates the latter.
    return str(value)
