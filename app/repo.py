"""CRUD queries shared by the JSON API and the HTML views."""
from psycopg import sql

from .schema import ValidationError, fetch_tuples, coerce

COMPARISONS = {"eq": "=", "ne": "<>", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}
OPERATORS = (*COMPARISONS, "contains", "isnull", "notnull")
MAX_LIMIT = 1000


def _like(text):
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def build_where(dataset, filters, search):
    """filters: iterable of (column, operator, raw value)."""
    clauses, params = [], []
    for name, op, raw in filters:
        col = dataset.column(name)
        if col is None:
            raise ValidationError(f"Unknown column: {name}")
        ident = sql.Identifier(name)
        if op == "contains":
            clauses.append(sql.SQL("{}::text ILIKE %s").format(ident))
            params.append(_like(str(raw)))
        elif op in ("isnull", "notnull"):
            want_null = (op == "isnull") == (str(raw).strip().lower() not in ("false", "0", "no"))
            clauses.append(sql.SQL("{} IS NULL" if want_null else "{} IS NOT NULL").format(ident))
        elif op in COMPARISONS:
            value = coerce(col, raw)
            if value is None:
                raise ValidationError(f"{name}: use the isnull/notnull operators to match empty values")
            clauses.append(sql.SQL("{} " + COMPARISONS[op] + " %s").format(ident))
            params.append(value)
        else:
            raise ValidationError(f"Unknown operator {op!r}; use one of {', '.join(OPERATORS)}")
    if search:
        text_cols = dataset.text_columns
        if text_cols:
            ors = sql.SQL(" OR ").join(sql.SQL("{} ILIKE %s").format(sql.Identifier(c.name)) for c in text_cols)
            clauses.append(sql.SQL("({})").format(ors))
            params.extend([_like(search)] * len(text_cols))
    where = sql.SQL(" WHERE ") + sql.SQL(" AND ").join(clauses) if clauses else sql.SQL("")
    return where, params


def list_rows(conn, dataset, filters=(), search=None, sort=None, descending=False, limit=50, offset=0):
    if sort and dataset.column(sort) is None:
        raise ValidationError(f"Unknown sort column: {sort}")
    limit = max(1, min(int(limit), MAX_LIMIT))
    offset = max(0, int(offset))
    where, params = build_where(dataset, filters, search)
    table = sql.Identifier(dataset.table)
    direction = sql.SQL("DESC" if descending else "ASC")
    order = [sql.SQL("{} {} NULLS LAST").format(sql.Identifier(sort), direction)] if sort else []
    order.append(sql.SQL("{} {}").format(sql.Identifier(dataset.pk), direction if sort == dataset.pk or not sort else sql.SQL("ASC")))
    total = fetch_tuples(conn, sql.SQL("SELECT COUNT(*) FROM {}{}").format(table, where), params)[0][0]
    rows = conn.execute(
        sql.SQL("SELECT * FROM {}{} ORDER BY {} LIMIT %s OFFSET %s").format(table, where, sql.SQL(", ").join(order)),
        [*params, limit, offset],
    ).fetchall()
    return rows, total


def count_rows(conn, dataset):
    return fetch_tuples(conn, sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(dataset.table)))[0][0]


def parse_pk(dataset, raw):
    value = coerce(dataset.pk_column, raw)
    if value is None:
        raise ValidationError("Missing key")
    return value


def get_row(conn, dataset, pk):
    return conn.execute(
        sql.SQL("SELECT * FROM {} WHERE {} = %s").format(sql.Identifier(dataset.table), sql.Identifier(dataset.pk)),
        (parse_pk(dataset, pk),),
    ).fetchone()


def _clean(dataset, data, blank_is_null, allow_pk):
    if not isinstance(data, dict):
        raise ValidationError("Expected an object of column values")
    values = {}
    for name, raw in data.items():
        col = dataset.column(name)
        if col is None:
            raise ValidationError(f"Unknown column: {name}")
        if name == dataset.pk and not allow_pk:
            raise ValidationError(f"{name} is the primary key and cannot be changed")
        if col.computed:
            raise ValidationError(f"{name} is computed by the database and cannot be set")
        values[name] = coerce(col, raw, blank_is_null)
    if dataset.pk in values and values[dataset.pk] is None:
        del values[dataset.pk]  # let the identity column assign it
    return values


def insert_row(conn, dataset, data, blank_is_null=False):
    values = _clean(dataset, data, blank_is_null, allow_pk=True)
    table = sql.Identifier(dataset.table)
    if not values:
        row = conn.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES RETURNING *").format(table)).fetchone()
    else:
        row = conn.execute(
            sql.SQL("INSERT INTO {} ({}) VALUES ({}) RETURNING *").format(
                table,
                sql.SQL(", ").join(sql.Identifier(k) for k in values),
                sql.SQL(", ").join(sql.Placeholder() for _ in values),
            ),
            list(values.values()),
        ).fetchone()
    return _refetch(conn, dataset, row)


def update_row(conn, dataset, pk, data, blank_is_null=False):
    data = {k: v for k, v in data.items() if k != dataset.pk} if isinstance(data, dict) else data
    values = _clean(dataset, data, blank_is_null, allow_pk=False)
    if not values:
        raise ValidationError("No columns to update")
    row = conn.execute(
        sql.SQL("UPDATE {} SET {} WHERE {} = %s RETURNING *").format(
            sql.Identifier(dataset.table),
            sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(k)) for k in values),
            sql.Identifier(dataset.pk),
        ),
        [*values.values(), parse_pk(dataset, pk)],
    ).fetchone()
    return _refetch(conn, dataset, row)


def _refetch(conn, dataset, row):
    """RETURNING runs before AFTER triggers, so re-read rows whose computed columns they update."""
    if row is None or not any(c.computed for c in dataset.columns):
        return row
    return get_row(conn, dataset, row[dataset.pk])


def delete_row(conn, dataset, pk):
    cur = conn.execute(
        sql.SQL("DELETE FROM {} WHERE {} = %s").format(sql.Identifier(dataset.table), sql.Identifier(dataset.pk)),
        (parse_pk(dataset, pk),),
    )
    return cur.rowcount > 0
