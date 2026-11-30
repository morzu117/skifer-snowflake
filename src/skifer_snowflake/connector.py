"""An injected DB-API connection implementing Skifer's narrow SQL contracts."""

from contextlib import closing, suppress

import sqlglot
from skifer.core import pipeline
from skifer.core.capability_matrix import capability
from skifer.core.connector import ColumnInfo, ConnectorCapabilities, ExecutionResult, WriteMode
from sqlglot import exp
from sqlglot.errors import ErrorLevel, SqlglotError


def _parts(name):
    if not isinstance(name, str):
        raise TypeError("Expected a relation name")
    if any(char in name for char in "`\"'[]"):
        raise ValueError(f"Expected an unquoted relation name: {name!r}")
    parts = name.split(".")
    if not 1 <= len(parts) <= 3 or any(not p.strip() or "\x00" in p for p in parts):
        raise ValueError(f"Expected one to three non-empty name parts: {name!r}")
    return parts


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _quote_fqn(name):
    return ".".join(_quote(part) for part in _parts(name))


def _select(sql):
    try:
        statements = [
            statement for statement in sqlglot.parse(sql, read="snowflake")
            if not isinstance(statement, exp.Semicolon)  # trailing comment after delimiter
        ]
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise ValueError("Provide exactly one SELECT statement; no additional statements")
        # SELECT INTO and data-changing CTEs are not read-only SELECTs.
        if any(statements[0].find_all(exp.Into, exp.DDL, exp.DML)):
            raise ValueError("Provide exactly one read-only SELECT statement")
        return statements[0].sql(
            dialect="snowflake", identify=False, comments=False, unsupported_level=ErrorLevel.RAISE,
        )
    except SqlglotError as exc:
        raise ValueError("Provide exactly one valid SELECT statement") from exc


def _refuse_open_transaction(cursor):
    cursor.execute("SELECT CURRENT_TRANSACTION()")
    if cursor.fetchone()[0] is not None:
        raise ValueError("Active caller transaction: commit or roll back before writing")


class SnowflakeConnector:
    """Borrow an open connection; never configure or close it.

    Results are native cursors owned by the caller. Internal cursors are closed.
    Use default pyformat parameters, exact-case identifiers and one connection per
    thread. Every write requires no active caller transaction; DDL auto-commits.
    """

    capabilities = ConnectorCapabilities("snowflake", {"overwrite", "append"})

    def __init__(self, connection, *, database, schema):
        for label, value in (("database", database), ("schema", schema)):
            if len(_parts(value)) != 1:
                raise ValueError(f"{label} must be one literal identifier")
        if not callable(getattr(connection, "cursor", None)):
            raise TypeError("An open DB-API connection with cursor() is required")
        self.connection = connection
        self.database = database
        self.schema = schema

    def execute_sql(self, sql):
        """Execute caller SQL unchanged and return a fresh native cursor; caller closes it."""
        cursor = self.connection.cursor()
        try:
            cursor.execute(sql)
        except Exception:
            with suppress(Exception):
                cursor.close()
            raise
        return cursor

    def execute_sql_with_metadata(self, sql) -> ExecutionResult:
        cursor = self.execute_sql(sql)
        return ExecutionResult(
            dataframe=cursor,
            statement_id=getattr(cursor, "sfqid", None),
            metadata={"dialect": "snowflake"},
        )

    def fetch_rows(self, result, limit: int) -> list[dict]:
        read_error = None
        try:
            if limit < 0:
                raise ValueError("limit must be non-negative")
            if result.description is None:
                return []
            columns = [
                column.name if hasattr(column, "name") else column[0]
                for column in result.description
            ]
            duplicates = sorted({name for name in columns if columns.count(name) > 1})
            if duplicates:
                raise ValueError(f"Duplicate result columns: {duplicates}; use unique aliases")
            if limit == 0:
                return []
            return [
                dict(zip(columns, row, strict=True))
                for row in result.fetchmany(limit)
            ]
        except BaseException as exc:
            read_error = exc
            raise
        finally:
            try:
                result.close()
            except BaseException:
                if read_error is None:
                    raise

    def resolve_fqn(self, name: str) -> str:
        parts = _parts(name)
        if len(parts) == 1:
            parts = [self.database, self.schema, *parts]
        elif len(parts) == 2:
            parts = [self.database, *parts]
        return ".".join(parts)

    def _catalog(self, cursor, fqn, view, projection, suffix=""):
        parts = _parts(self.resolve_fqn(fqn))
        sql = (
            f"SELECT {projection} FROM {_quote(parts[0])}.\"INFORMATION_SCHEMA\".{_quote(view)} "
            'WHERE "TABLE_CATALOG" = %s AND "TABLE_SCHEMA" = %s AND "TABLE_NAME" = %s'
            + suffix
        )
        cursor.execute(sql, tuple(parts))
        return cursor.fetchall()

    def table_exists(self, fqn: str) -> bool:
        with closing(self.connection.cursor()) as cursor:
            return bool(self._catalog(cursor, fqn, "TABLES", '"TABLE_NAME"'))

    def columns(self, fqn: str) -> list[ColumnInfo]:
        with closing(self.connection.cursor()) as cursor:
            rows = self._catalog(
                cursor, fqn, "COLUMNS", '"COLUMN_NAME", "DATA_TYPE", "IS_NULLABLE"',
                ' ORDER BY "ORDINAL_POSITION"',
            )
        if not rows:
            raise LookupError(f"Relation {self.resolve_fqn(fqn)!r} does not exist")
        return [ColumnInfo(name, dtype, nullable == "YES") for name, dtype, nullable in rows]

    def create_or_replace_view(self, fqn: str, select_sql: str) -> None:
        select = _select(select_sql)
        target = _quote_fqn(self.resolve_fqn(fqn))
        with closing(self.connection.cursor()) as cursor:
            _refuse_open_transaction(cursor)
            cursor.execute(f"CREATE OR REPLACE VIEW {target} AS {select}")

    def write_table(self, fqn: str, select_sql: str, mode: WriteMode) -> None:
        if mode not in self.capabilities.writes:
            raise ValueError(f"Unsupported write mode {mode!r}; expected {self.capabilities.writes}")
        select = _select(select_sql)
        target = _quote_fqn(self.resolve_fqn(fqn))
        with closing(self.connection.cursor()) as cursor:
            _refuse_open_transaction(cursor)
            if mode == "overwrite":
                cursor.execute(f"CREATE OR REPLACE TABLE {target} AS {select}")
                return
            table = self._catalog(cursor, fqn, "TABLES", '"TABLE_TYPE"')
            if not table:
                raise ValueError(
                    f"Cannot append: table {fqn!r} is absent or invisible to the current role"
                )
            if table[0][0] != "BASE TABLE":
                raise ValueError(
                    f"Cannot append to {fqn!r}: TABLE_TYPE is {table[0][0]!r}; "
                    "expected BASE TABLE"
                )
            names = [column.name for column in cursor.describe(select)]
            duplicates = sorted({name for name in names if names.count(name) > 1})
            if duplicates:
                raise ValueError(f"Duplicate SELECT columns: {duplicates}; use unique aliases")
            columns = self.columns(fqn)
            target_names = {column.name for column in columns}
            missing, extra = sorted(target_names - set(names)), sorted(set(names) - target_names)
            if missing or extra:
                raise ValueError(
                    f"Append columns must match table {fqn!r}: missing {missing}, extra {extra}"
                )
            # Type-code / INFORMATION_SCHEMA equivalence has not been verified.
            # Compare names only; this limitation is explicit in the README.
            ordered = ", ".join(_quote(column.name) for column in columns)
            statement = f"INSERT INTO {target} ({ordered}) SELECT {ordered} FROM ({select})"
            try:
                cursor.execute("BEGIN")
                cursor.execute(statement)
                cursor.execute("COMMIT")
            except Exception:
                with suppress(Exception):
                    cursor.execute("ROLLBACK")
                raise

    def capability(self, key):
        return capability("snowflake", key)

    def report(self, parsed):
        return pipeline.report(parsed, self)

    def compile(self, parsed) -> str:
        return pipeline.compile(parsed, self)

    def execute_schema(self, parsed) -> ExecutionResult:
        return pipeline.execute(parsed, self)

    def publish_schema(self, parsed, fqn, mode) -> None:
        pipeline.publish(parsed, self, fqn, mode)
