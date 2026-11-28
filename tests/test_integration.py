"""Optional real-account checks; NEVER EXECUTED during Plan 46.6 implementation.

Enable only with SKIFER_SNOWFLAKE_INTEGRATION=1 and the documented variables.
The module owns a UUID-named schema, dropped in finally even after a test failure.
"""

import hashlib
import json
import os
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import sqlglot
import yaml
from skifer.core.ir import parse_to_ir
from skifer.core.schema_loader import parse_schema
from skifer.testing import ConnectorConformance
from skifer.testing.normalize import _rows

from skifer_snowflake import SnowflakeConnector

GOLDEN = json.loads((Path(__file__).parent / "fixtures/snowflake_sql.json").read_text())
REQUIRED = ("ACCOUNT", "USER", "WAREHOUSE", "DATABASE", "SCHEMA", "REFERENCE")
MISSING = [name for name in REQUIRED if not os.environ.get("SKIFER_SNOWFLAKE_" + name)]
AUTH = ("SKIFER_SNOWFLAKE_PASSWORD", "SNOWFLAKE_AUTHENTICATOR", "SNOWFLAKE_PRIVATE_KEY_FILE")
pytestmark = pytest.mark.skipif(
    os.environ.get("SKIFER_SNOWFLAKE_INTEGRATION") != "1" or bool(MISSING)
    or not any(os.environ.get(name) for name in AUTH),
    reason="Real Snowflake integration is opt-in; requires connection/auth variables and reference",
)


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _fqn(connector, name):
    return ".".join(_quote(part) for part in (connector.database, connector.schema, name))


def _execute(connector, sql):
    with closing(connector.execute_sql(sql)):
        pass


def _fetch(connector, sql):
    with closing(connector.execute_sql(sql)) as cursor:
        return cursor.fetchall()


@pytest.fixture(scope="module")
def sandbox():
    # The driver is deliberately absent from the normal test environment.
    import snowflake.connector

    options = {key.lower(): os.environ["SKIFER_SNOWFLAKE_" + key]
               for key in REQUIRED if key != "REFERENCE"}
    for variable, parameter in (
        ("SKIFER_SNOWFLAKE_PASSWORD", "password"),
        ("SKIFER_SNOWFLAKE_ROLE", "role"),
        ("SNOWFLAKE_AUTHENTICATOR", "authenticator"),
        ("SNOWFLAKE_PRIVATE_KEY_FILE", "private_key_file"),
    ):
        if os.environ.get(variable):
            options[parameter] = os.environ[variable]
    options["session_parameters"] = {"QUOTED_IDENTIFIERS_IGNORE_CASE": False}
    options["autocommit"] = True
    with closing(snowflake.connector.connect(**options)) as connection:
        schema = f"skifer_integration_{uuid4().hex}"
        connector = SnowflakeConnector(connection, database=options["database"], schema=schema)
        quoted_schema = f"{_quote(connector.database)}.{_quote(schema)}"
        created = False
        try:
            _execute(connector, f"CREATE SCHEMA {quoted_schema}")
            created = True
            yield connector
        finally:
            if created:
                # Roll back any test transaction before the cleanup DDL can commit it.
                try:
                    _execute(connector, "ROLLBACK")
                finally:
                    _execute(connector, f"DROP SCHEMA {quoted_schema} CASCADE")


@pytest.fixture(scope="module")
def runtime(sandbox):
    raw = Path(os.environ["SKIFER_SNOWFLAKE_REFERENCE"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == GOLDEN["reference_sha256"], (
        "Use the exact Spark reference recorded in snowflake_sql.json"
    )
    reference = json.loads(raw)
    physical = {name: f"skifer_parity_{uuid4().hex}_{name}" for name in reference["dataset"]}
    with closing(sandbox.connection.cursor()) as cursor:
        for name, dataset in reference["dataset"].items():
            fqn = _fqn(sandbox, physical[name])
            columns = dataset["columns"]
            # Dataset types are fixture metadata, not a second operation compiler.
            types = [sqlglot.exp.DataType.build(c["duckdb_type"], dialect="duckdb").sql(
                dialect="snowflake") for c in columns]
            declaration = ", ".join(f"{_quote(c['name'])} {dtype}"
                                    for c, dtype in zip(columns, types, strict=True))
            cursor.execute(f"CREATE TEMPORARY TABLE {fqn} ({declaration})")
            names = ", ".join(_quote(c["name"]) for c in columns)
            placeholders = ", ".join(f"CAST(%s AS {dtype})" for dtype in types)
            for row in dataset["rows"]:
                cursor.execute(f"INSERT INTO {fqn} ({names}) VALUES ({placeholders})", tuple(row))
    return sandbox, reference, physical


@pytest.mark.parametrize("case", [c for c in GOLDEN["cases"] if "sql" in c], ids=lambda c: c["id"])
def test_real_snowflake_against_spark_reference(runtime, case):
    """README hypothesis: compiled SQL acceptance, fixture conversions and Spark row parity."""
    connector, reference, physical = runtime
    source = next(c for c in reference["cases"] if c["id"] == case["id"])
    assert source["yaml"] == case["yaml"]
    schema = yaml.safe_load(case["yaml"])
    for table in schema["tables"]:
        table["name"] = physical[table["name"]]
    parsed = parse_to_ir(parse_schema(yaml.safe_dump(schema)))
    decoded = [tuple(Decimal(v["decimal"]) if isinstance(v, dict) else v for v in row)
               for row in source["rows_dataframe"]]
    # The fixture's rows follow its declared columns. Normalize both sides into
    # that order; neither sorted columns nor a non-empty result is a precondition.
    expected = _rows(decoded, source["columns"], source["columns"])
    sql = connector.compile(parsed)
    with closing(connector.execute_schema(parsed).dataframe) as cursor:
        names = [column.name for column in cursor.description]
        assert sorted(names) == sorted(source["columns"])
        actual = _rows(cursor.fetchall(), names, source["columns"])
    assert actual == expected, (
        f"{case['id']}\nSQL: {sql}\nExpected Spark rows: {expected!r}\nActual: {actual!r}"
    )


def test_catalog_exact_case_and_absent_object(sandbox):
    """README hypothesis: bound INFORMATION_SCHEMA lookup, exact case and absent objects."""
    table = _fqn(sandbox, "CaseTable")
    _execute(sandbox, f'CREATE TABLE {table} ("Id" NUMBER NOT NULL, "label" VARCHAR)')
    assert sandbox.table_exists("CaseTable")
    columns = sandbox.columns("CaseTable")
    assert [(c.name, c.nullable) for c in columns] == [("Id", False), ("label", True)]
    assert all(c.type for c in columns)  # No driver type-code equivalence is claimed.
    for missing in ("casetable", "DefinitelyAbsent"):
        assert not sandbox.table_exists(missing)
        with pytest.raises(LookupError):
            sandbox.columns(missing)


def test_create_or_replace_view(sandbox):
    """README hypothesis: view DDL creates/replaces a queryable exact-case relation."""
    sandbox.create_or_replace_view("PublishedView", 'SELECT 1 AS "Id"')
    view = _fqn(sandbox, "PublishedView")
    assert _fetch(sandbox, f'SELECT "Id" FROM {view}') == [(1,)]
    sandbox.create_or_replace_view("PublishedView", 'SELECT 2 AS "Id"')
    assert _fetch(sandbox, f'SELECT "Id" FROM {view}') == [(2,)]
    assert [c.name for c in sandbox.columns("PublishedView")] == ["Id"]


@pytest.mark.parametrize("autocommit", [True, False])
def test_overwrite_then_append_by_name(sandbox, autocommit):
    """README hypothesis: CTAS replacement, reordered append and BEGIN/COMMIT persistence."""
    sandbox.connection.autocommit(autocommit)
    try:
        sandbox.write_table("PublishedTable", 'SELECT 99 AS "a", 98 AS "b"', "overwrite")
        sandbox.write_table("PublishedTable", 'SELECT 1 AS "a", 2 AS "b"', "overwrite")
        sandbox.write_table("PublishedTable", 'SELECT 20 AS "b", 10 AS "a"', "append")
        # A rollback must not undo the connector's committed append, even with
        # autocommit=False. It also makes an omitted COMMIT observable.
        assert _fetch(sandbox, "SELECT CURRENT_TRANSACTION()") == [(None,)]
        _execute(sandbox, "ROLLBACK")
        table = _fqn(sandbox, "PublishedTable")
        assert _fetch(sandbox, f'SELECT "a", "b" FROM {table} ORDER BY "a"') == [
            (1, 2), (10, 20),
        ]
    finally:
        _execute(sandbox, "ROLLBACK")
        sandbox.connection.autocommit(True)


def test_append_refuses_view(sandbox):
    """README hypothesis: catalog TABLE_TYPE distinguishes a view and append refuses it."""
    sandbox.create_or_replace_view("AppendView", 'SELECT 1 AS "a"')
    with pytest.raises(ValueError, match="TABLE_TYPE is 'VIEW'"):
        sandbox.write_table("AppendView", 'SELECT 2 AS "a"', "append")
    assert _fetch(sandbox, f'SELECT "a" FROM {_fqn(sandbox, "AppendView")}') == [(1,)]


@pytest.mark.parametrize("mode", ["view", "overwrite", "append"])
def test_writes_refuse_caller_transaction(sandbox, mode):
    """README hypothesis: CURRENT_TRANSACTION guard preserves caller work on every write."""
    table_name = f"CallerTransaction_{mode}"
    table = _fqn(sandbox, table_name)
    sandbox.write_table(table_name, 'SELECT 1 AS "a"', "overwrite")
    try:
        _execute(sandbox, "BEGIN")
        _execute(sandbox, f'INSERT INTO {table} ("a") VALUES (2)')
        transaction = _fetch(sandbox, "SELECT CURRENT_TRANSACTION()")
        assert transaction[0][0] is not None
        with pytest.raises(ValueError, match="commit or roll back before writing"):
            if mode == "view":
                sandbox.create_or_replace_view("MustNotExist", 'SELECT 3 AS "a"')
            else:
                sandbox.write_table(table_name, 'SELECT 3 AS "a"', mode)
        assert _fetch(sandbox, "SELECT CURRENT_TRANSACTION()") == transaction
        assert _fetch(sandbox, f'SELECT "a" FROM {table} ORDER BY "a"') == [(1,), (2,)]
    finally:
        _execute(sandbox, "ROLLBACK")
    assert _fetch(sandbox, f'SELECT "a" FROM {table}') == [(1,)]
    assert not sandbox.table_exists("MustNotExist")


def test_append_failure_rolls_back(sandbox):
    """README hypothesis: server conversion failure rolls append back and leaves target intact."""
    from snowflake.connector.errors import DatabaseError

    sandbox.write_table("RollbackTarget", 'SELECT 1 AS "a"', "overwrite")
    source = _fqn(sandbox, "InvalidNumber")
    _execute(sandbox, f'CREATE TABLE {source} ("value" VARCHAR)')
    _execute(sandbox, f"INSERT INTO {source} VALUES ('not-a-number')")
    sql = f'SELECT CAST("value" AS NUMBER) AS "a" FROM {source}'
    # Establish that describing the SELECT succeeds: the error must come from
    # execution, after the connector has begun its transaction.
    with closing(sandbox.connection.cursor()) as cursor:
        assert [c.name for c in cursor.describe(sql)] == ["a"]
    with pytest.raises(DatabaseError):
        sandbox.write_table("RollbackTarget", sql, "append")
    assert _fetch(sandbox, "SELECT CURRENT_TRANSACTION()") == [(None,)]
    assert _fetch(sandbox, f'SELECT "a" FROM {_fqn(sandbox, "RollbackTarget")}') == [(1,)]


def test_statement_id_and_cursor_lifetime(sandbox):
    """README hypothesis: real sfqid, native fetch and caller-owned result cursor lifetime."""
    from snowflake.connector.errors import Error

    result = sandbox.execute_sql_with_metadata('SELECT 42 AS "Answer"')
    with closing(result.dataframe) as cursor:
        assert result.statement_id and result.statement_id == cursor.sfqid
        assert cursor.fetchall() == [(42,)]
    with pytest.raises(Error):
        cursor.execute("SELECT 1")
    assert _fetch(sandbox, "SELECT 1") == [(1,)]


def test_describe_without_execution(sandbox):
    """README hypothesis: describe returns exact names/metadata without executing the SELECT."""
    sequence = _fqn(sandbox, "DescribeProbe")
    _execute(sandbox, f"CREATE SEQUENCE {sequence} START = 1 INCREMENT = 1 ORDER")
    sql = f'SELECT {sequence}.NEXTVAL AS "NextId", 2 AS UNQUOTED'
    with closing(sandbox.connection.cursor()) as cursor:
        described = cursor.describe(sql)
        assert [c.name for c in described] == ["NextId", "UNQUOTED"]
        # A describe that executes would consume the first sequence value.
        cursor.execute(sql)
        assert cursor.fetchall() == [(1, 2)]
        assert described == cursor.description


def test_temporary_table_lifecycle(sandbox):
    """README hypothesis: temporary fixture table creation, bound values and explicit cleanup."""
    name = f"Temporary_{uuid4().hex}"
    table = _fqn(sandbox, name)
    try:
        _execute(sandbox, f'CREATE TEMPORARY TABLE {table} ("Id" NUMBER)')
        with closing(sandbox.connection.cursor()) as cursor:
            cursor.execute(f'INSERT INTO {table} ("Id") VALUES (%s)', (7,))
        assert sandbox.table_exists(name)
        assert _fetch(sandbox, f'SELECT "Id" FROM {table}') == [(7,)]
    finally:
        _execute(sandbox, f"DROP TABLE IF EXISTS {table}")
    assert not sandbox.table_exists(name)


@pytest.fixture(scope="module")
def conformance_sandbox():
    # The shared suite emits backend-neutral unquoted SQL, so its isolated schema is uppercase.
    import snowflake.connector

    options = {key.lower(): os.environ["SKIFER_SNOWFLAKE_" + key]
               for key in REQUIRED if key != "REFERENCE"}
    for variable, parameter in (
        ("SKIFER_SNOWFLAKE_PASSWORD", "password"),
        ("SKIFER_SNOWFLAKE_ROLE", "role"),
        ("SNOWFLAKE_AUTHENTICATOR", "authenticator"),
        ("SNOWFLAKE_PRIVATE_KEY_FILE", "private_key_file"),
    ):
        if os.environ.get(variable):
            options[parameter] = os.environ[variable]
    options["session_parameters"] = {"QUOTED_IDENTIFIERS_IGNORE_CASE": False}
    options["autocommit"] = True
    with closing(snowflake.connector.connect(**options)) as connection:
        schema = f"SKIFER_INTEGRATION_{uuid4().hex.upper()}"
        connector = SnowflakeConnector(connection, database=options["database"], schema=schema)
        quoted_schema = f"{_quote(connector.database)}.{_quote(schema)}"
        created = False
        try:
            _execute(connector, f"CREATE SCHEMA {quoted_schema}")
            created = True
            yield connector
        finally:
            if created:
                try:
                    _execute(connector, "ROLLBACK")
                finally:
                    _execute(connector, f"DROP SCHEMA {quoted_schema} CASCADE")


class TestSnowflakeConnectorConformance(ConnectorConformance):
    append_checks_types = False
    joins_caller_transaction = False

    @pytest.fixture(autouse=True)
    def _use_sandbox(self, conformance_sandbox):
        self._sandbox = conformance_sandbox

    def make_connector(self):
        return SnowflakeConnector(
            self._sandbox.connection,
            database=self._sandbox.database,
            schema=self._sandbox.schema,
        )

    def _relation_name(self, role):
        return super()._relation_name(role).upper()

    def _read_rows(self, connector, sql, limit=10):
        rows = super()._read_rows(connector, sql, limit)
        return [{key.lower(): value for key, value in row.items()} for row in rows]
