import json
import re
from pathlib import Path

import pytest
from skifer.core.capability_matrix import capability
from skifer.core.connector import (
    CatalogContract,
    ColumnInfo,
    ExecutionContract,
    ExecutionResult,
    PublicationContract,
    RowsContract,
)
from skifer.core.ir import parse_to_ir
from skifer.core.pipeline import PublicationRefused
from skifer.core.schema_loader import parse_schema
from skifer.core.sql_compiler import SqlCompilationError

from skifer_snowflake import SnowflakeConnector
from skifer_snowflake import connector as connector_module
from skifer_snowflake.connector import _select
from tests.fakes import Connection, Reply

PARAMS = ("Db", "Sales", "Orders")
PREDICATE = 'WHERE "TABLE_CATALOG" = %s AND "TABLE_SCHEMA" = %s AND "TABLE_NAME" = %s'
EXISTS = 'SELECT "TABLE_NAME" FROM "Db"."INFORMATION_SCHEMA"."TABLES" ' + PREDICATE
TABLE = 'SELECT "TABLE_TYPE" FROM "Db"."INFORMATION_SCHEMA"."TABLES" ' + PREDICATE
COLUMNS = ('SELECT "COLUMN_NAME", "DATA_TYPE", "IS_NULLABLE" '
           'FROM "Db"."INFORMATION_SCHEMA"."COLUMNS" ' + PREDICATE
           + ' ORDER BY "ORDINAL_POSITION"')
SELECT = 'SELECT 20 AS "b", 10 AS "a"'
INSERT = ('INSERT INTO "Db"."Sales"."Orders" ("a", "b") '
          'SELECT "a", "b" FROM (' + SELECT + ')')
ACTIVE = "SELECT CURRENT_TRANSACTION()"


def reply(sql, **kwargs):
    return Reply(re.escape(sql), **kwargs)


def execute(sql, params=None):
    return ("execute", sql, params)


def connector(connection):
    return SnowflakeConnector(connection, database="Db", schema="Sales")


def preflight(select=SELECT, names=("b", "a"), columns=None):
    if columns is None:
        columns = [("a", "NUMBER", "NO"), ("b", "NUMBER", "YES")]
    return [reply(ACTIVE, rows=[(None,)]), reply(TABLE, rows=[("BASE TABLE",)]),
            reply(select, method="describe", names=names), reply(COLUMNS, rows=columns)]


def preflight_calls(select=SELECT):
    return [execute(ACTIVE), execute(TABLE, PARAMS),
            ("describe", select, None), execute(COLUMNS, PARAMS)]


def test_contracts_metadata_and_native_cursor():
    connection = Connection(reply("SELECT 42", rows=[(42,)]))
    c = connector(connection)
    for contract in (ExecutionContract, RowsContract, CatalogContract, PublicationContract):
        assert isinstance(c, contract)
    assert c.capabilities.dialect == "snowflake"
    assert c.capabilities.writes == {"overwrite", "append"}
    result = c.execute_sql_with_metadata("SELECT 42")
    assert result.dataframe is connection.cursors[0]
    assert result.dataframe.fetchall() == [(42,)]
    assert result.statement_id == "query-123"
    assert result.metadata == {"dialect": "snowflake"}
    assert not result.dataframe.closed
    result.dataframe.close()
    connection.assert_done([execute("SELECT 42")])


def test_missing_sfqid_stays_none():
    connection = Connection(reply("SELECT 1", sfqid=None))
    result = connector(connection).execute_sql_with_metadata("SELECT 1")
    assert result.statement_id is None
    result.dataframe.close()
    connection.assert_done([execute("SELECT 1")])


def test_fetch_rows_is_bounded_returns_dicts_and_closes_cursor():
    connection = Connection(reply("SELECT rows", rows=[(1, "a"), (2, "b"), (3, "c")],
                                  names=("id", "label")))
    c = connector(connection)
    cursor = c.execute_sql("SELECT rows")
    assert c.fetch_rows(cursor, 2) == [{"id": 1, "label": "a"}, {"id": 2, "label": "b"}]
    assert cursor.closed
    connection.assert_done([execute("SELECT rows")])


def test_fetch_rows_refuses_duplicate_column_names_before_reading_and_closes_cursor():
    connection = Connection(reply("SELECT rows", rows=[(1, 2)], names=("id", "id")))
    c = connector(connection)
    cursor = c.execute_sql("SELECT rows")
    cursor.fetchmany_error = AssertionError("fetchmany must not be called")
    with pytest.raises(ValueError, match=r"Duplicate result columns: \['id'\]"):
        c.fetch_rows(cursor, 1)
    assert cursor.fetchmany_calls == []
    assert cursor.rows == [(1, 2)]
    assert cursor.closed
    connection.assert_done([execute("SELECT rows")])


def test_fetch_rows_refuses_negative_limit_before_reading_and_closes_cursor():
    connection = Connection(reply("SELECT rows", rows=[(1,)], names=("id",)))
    c = connector(connection)
    cursor = c.execute_sql("SELECT rows")
    with pytest.raises(ValueError, match="non-negative"):
        c.fetch_rows(cursor, -1)
    assert cursor.rows == [(1,)]
    assert cursor.closed
    connection.assert_done([execute("SELECT rows")])


def test_fetch_rows_without_result_set_skips_fetchmany_and_closes_cursor():
    connection = Connection(reply("UPDATE rows"))
    c = connector(connection)
    cursor = c.execute_sql("UPDATE rows")
    cursor.fetchmany_error = AssertionError("fetchmany must not be called")
    assert c.fetch_rows(cursor, 10) == []
    assert cursor.fetchmany_calls == []
    assert cursor.closed
    connection.assert_done([execute("UPDATE rows")])


def test_fetch_rows_with_zero_limit_skips_fetchmany_and_closes_cursor():
    connection = Connection(reply("SELECT rows", rows=[(1,)], names=("id",)))
    c = connector(connection)
    cursor = c.execute_sql("SELECT rows")
    cursor.fetchmany_error = AssertionError("fetchmany must not be called")
    assert c.fetch_rows(cursor, 0) == []
    assert cursor.fetchmany_calls == []
    assert cursor.rows == [(1,)]
    assert cursor.closed
    connection.assert_done([execute("SELECT rows")])


def test_fetch_rows_propagates_fetchmany_error_and_closes_cursor():
    connection = Connection(reply("SELECT rows", names=("id",)))
    c = connector(connection)
    cursor = c.execute_sql("SELECT rows")
    read_error = RuntimeError("read failed")
    cursor.fetchmany_error = read_error
    with pytest.raises(RuntimeError) as raised:
        c.fetch_rows(cursor, 1)
    assert raised.value is read_error
    assert cursor.closed
    connection.assert_done([execute("SELECT rows")])


def test_fetch_rows_propagates_close_error_without_read_error():
    connection = Connection(reply("SELECT rows", names=("id",)))
    c = connector(connection)
    cursor = c.execute_sql("SELECT rows")
    close_error = RuntimeError("close failed")
    cursor.close_error = close_error
    with pytest.raises(RuntimeError) as raised:
        c.fetch_rows(cursor, 1)
    assert raised.value is close_error
    assert cursor.closed
    connection.assert_done([execute("SELECT rows")])


def test_fetch_rows_preserves_read_error_when_close_also_fails():
    connection = Connection(reply("SELECT rows", names=("id",)))
    c = connector(connection)
    cursor = c.execute_sql("SELECT rows")
    read_error = RuntimeError("read failed")
    cursor.fetchmany_error = read_error
    cursor.close_error = RuntimeError("close failed")
    with pytest.raises(RuntimeError) as raised:
        c.fetch_rows(cursor, 1)
    assert raised.value is read_error
    assert cursor.closed
    connection.assert_done([execute("SELECT rows")])


@pytest.mark.parametrize("name,expected", [
    ("Orders", "Db.Sales.Orders"), ("Other.Orders", "Db.Other.Orders"),
    ("OtherDb.Other.Orders", "OtherDb.Other.Orders"),
])
def test_resolve(name, expected):
    connection = Connection()
    assert connector(connection).resolve_fqn(name) == expected
    connection.assert_done([])


@pytest.mark.parametrize(
    "name", ["", "a..b", "a.b.c.d", "a. ", "a\x00b", "`a`", '"a"', "'a'", "[a]", None]
)
def test_invalid_names(name):
    connection = Connection()
    c = connector(connection)
    for operation in (c.resolve_fqn, c.table_exists, c.columns):
        with pytest.raises(TypeError if name is None else ValueError):
            operation(name)
    for operation in (lambda: c.write_table(name, "SELECT 1", "overwrite"),
                      lambda: c.create_or_replace_view(name, "SELECT 1")):
        with pytest.raises(TypeError if name is None else ValueError):
            operation()
    connection.assert_done([])


@pytest.mark.parametrize("kwargs", [{"database": "", "schema": "Sales"},
                                  {"database": "Db", "schema": "a.b"}])
def test_constructor_requires_literal_database_schema(kwargs):
    connection = Connection()
    with pytest.raises(ValueError):
        SnowflakeConnector(connection, **kwargs)
    connection.assert_done([])


def test_catalog_exact_case_columns_and_missing():
    connection = Connection(
        reply(EXISTS, rows=[("Orders",)]), reply(EXISTS),
        reply(COLUMNS, rows=[("Id", "NUMBER", "NO"), ("label", "TEXT", "YES")]),
        reply(COLUMNS),
    )
    c = connector(connection)
    assert c.table_exists("Orders")
    assert not c.table_exists("orders")
    assert c.columns("Orders") == [ColumnInfo("Id", "NUMBER", False),
                                    ColumnInfo("label", "TEXT", True)]
    with pytest.raises(LookupError, match="Db.Sales.missing"):
        c.columns("missing")
    connection.assert_done([execute(EXISTS, PARAMS), execute(EXISTS, ("Db", "Sales", "orders")),
                            execute(COLUMNS, PARAMS),
                            execute(COLUMNS, ("Db", "Sales", "missing"))])
    assert all(cursor.closed for cursor in connection.cursors)


def test_r2_quote_payload_is_refused_before_any_sql():
    payload = "Orders`\"'; DROP TABLE Important"
    connection = Connection()
    c = connector(connection)
    for operation in (
        lambda: c.resolve_fqn(payload),
        lambda: c.table_exists(payload),
        lambda: c.columns(payload),
        lambda: c.write_table(payload, "SELECT 1", "overwrite"),
        lambda: c.create_or_replace_view(payload, "SELECT 1"),
    ):
        with pytest.raises(ValueError, match="unquoted relation name"):
            operation()
    connection.assert_done([])


@pytest.mark.parametrize("kind", ["TABLE", "VIEW"])
def test_overwrite_and_view_guard_before_single_ddl(kind):
    ddl = f'CREATE OR REPLACE {kind} "Db"."Sales"."Orders" AS SELECT 1 AS "Id"'
    connection = Connection(reply(ACTIVE, rows=[(None,)]), reply(ddl))
    c = connector(connection)
    if kind == "TABLE":
        c.write_table("Orders", 'SELECT 1 AS "Id"; -- end', "overwrite")
    else:
        c.create_or_replace_view("Orders", 'SELECT 1 AS "Id"; -- end')
    connection.assert_done([execute(ACTIVE), execute(ddl)])


def test_append_orders_by_exact_name_and_owns_transaction():
    connection = Connection(*preflight(),
                            reply("BEGIN"), reply(INSERT), reply("COMMIT"))
    connector(connection).write_table("Orders", SELECT, "append")
    connection.assert_done(preflight_calls() + [execute("BEGIN"),
                                               execute(INSERT), execute("COMMIT")])
    assert all(cursor.closed for cursor in connection.cursors)


@pytest.mark.parametrize("names,missing,extra", [
    (("a",), "['b']", "[]"), (("a", "b", "c"), "[]", "['c']"),
    (("A", "b"), "['a']", "['A']"),
])
def test_append_schema_mismatch(names, missing, extra):
    connection = Connection(*preflight(names=names))
    with pytest.raises(ValueError) as error:
        connector(connection).write_table("Orders", SELECT, "append")
    assert f"missing {missing}, extra {extra}" in str(error.value)
    connection.assert_done(preflight_calls())


def test_append_duplicate_columns():
    connection = Connection(*preflight(names=("a", "a"))[:3])
    with pytest.raises(ValueError, match="Duplicate SELECT columns"):
        connector(connection).write_table("Orders", SELECT, "append")
    connection.assert_done(preflight_calls()[:3])


@pytest.mark.parametrize("rows,message", [
    ([], "absent or invisible to the current role"),
    ([("VIEW",)], "TABLE_TYPE is 'VIEW'"),
    ([("EXTERNAL TABLE",)], "TABLE_TYPE is 'EXTERNAL TABLE'"),
])
def test_append_missing_or_view(rows, message):
    connection = Connection(reply(ACTIVE, rows=[(None,)]), reply(TABLE, rows=rows))
    with pytest.raises(ValueError, match=message):
        connector(connection).write_table("Orders", SELECT, "append")
    connection.assert_done([execute(ACTIVE), execute(TABLE, PARAMS)])


@pytest.mark.parametrize("mode", ["append", "overwrite", "view"])
def test_every_write_refuses_active_transaction_before_preflight(mode):
    connection = Connection(reply(ACTIVE, rows=[(123,)]))
    c = connector(connection)
    with pytest.raises(ValueError, match="commit or roll back before writing"):
        if mode == "view":
            c.create_or_replace_view("Orders", SELECT)
        else:
            c.write_table("Orders", SELECT, mode)
    connection.assert_done([execute(ACTIVE)])


@pytest.mark.parametrize("fail_on", ["begin", "insert", "commit"])
@pytest.mark.parametrize("rollback_fails", [False, True])
def test_append_rollback_preserves_original_exception(fail_on, rollback_fails):
    original = RuntimeError("original failure")
    replies = preflight() + [reply("BEGIN", error=original if fail_on == "begin" else None)]
    calls = preflight_calls() + [execute("BEGIN")]
    if fail_on != "begin":
        replies.append(reply(INSERT, error=original if fail_on == "insert" else None))
        calls.append(execute(INSERT))
    if fail_on == "commit":
        replies.append(reply("COMMIT", error=original))
        calls.append(execute("COMMIT"))
    replies.append(reply("ROLLBACK", error=RuntimeError("rollback") if rollback_fails else None))
    connection = Connection(*replies)
    with pytest.raises(RuntimeError) as error:
        connector(connection).write_table("Orders", SELECT, "append")
    assert error.value is original
    connection.assert_done(calls + [execute("ROLLBACK")])


@pytest.mark.parametrize("mode", ["overwrite", "append", "view"])
@pytest.mark.parametrize("sql", ["", "SELECT 1; DROP TABLE x", "DROP TABLE x", "SELECT FROM WHERE",
                                 "SELECT 1; COMMIT", "SELECT 1 INTO x",
                                 "WITH x AS (DELETE FROM y) SELECT * FROM x"])
def test_exactly_one_readonly_select_before_emission(mode, sql):
    connection = Connection()
    c = connector(connection)
    with pytest.raises(ValueError, match="exactly one"):
        if mode == "view":
            c.create_or_replace_view("Orders", sql)
        else:
            c.write_table("Orders", sql, mode)
    connection.assert_done([])


def test_unknown_mode_before_emission():
    connection = Connection()
    with pytest.raises(ValueError, match="Unsupported write mode"):
        connector(connection).write_table("Orders", SELECT, "upsert")
    connection.assert_done([])


def test_execution_failure_closes_cursor_and_preserves_exception():
    original = RuntimeError("execute failure")
    connection = Connection(reply("SELECT 1", error=original))
    with pytest.raises(RuntimeError) as error:
        connector(connection).execute_sql("SELECT 1")
    assert error.value is original
    assert connection.cursors[0].closed
    connection.assert_done([execute("SELECT 1")])


def test_compile_execute_publish_and_report():
    sql = ('WITH "Ord" AS (SELECT * FROM "Db"."Sales"."Orders") '
           'SELECT UPPER("country") AS "Country" FROM "Ord"')
    ddl = 'CREATE OR REPLACE TABLE "Db"."Sales"."Result" AS ' + sql
    connection = Connection(reply(sql, rows=[("FR",)]),
                            reply(ACTIVE, rows=[(None,)]), reply(ddl))
    c = connector(connection)
    parsed = parse_to_ir(parse_schema('''
        tables: [{name: Orders, alias: Ord}]
        select_final: [[country, Country, [upper]]]
    '''))
    assert c.compile(parsed) == sql
    assert c.report(parsed) == {"op:upper": capability("snowflake", "op:upper")}
    assert c.capability("op:upper") is capability("snowflake", "op:upper")
    result = c.execute_schema(parsed)
    assert result.dataframe.fetchall() == [("FR",)]
    result.dataframe.close()
    c.publish_schema(parsed, "Result", "overwrite")
    with pytest.raises(KeyError):
        c.capability("op:unknown")
    connection.assert_done([execute(sql), execute(ACTIVE), execute(ddl)])


def test_pipeline_methods_delegate_to_shared_orchestration(monkeypatch):
    connection = Connection()
    c = connector(connection)
    parsed = object()
    result = ExecutionResult(dataframe=object())
    calls = []

    monkeypatch.setattr(
        connector_module.pipeline,
        "report",
        lambda value, backend: calls.append(("report", value, backend)) or {"shared": True},
    )
    monkeypatch.setattr(
        connector_module.pipeline,
        "compile",
        lambda value, backend: calls.append(("compile", value, backend)) or "SELECT shared",
    )
    monkeypatch.setattr(
        connector_module.pipeline,
        "execute",
        lambda value, backend: calls.append(("execute", value, backend)) or result,
    )
    monkeypatch.setattr(
        connector_module.pipeline,
        "publish",
        lambda value, backend, fqn, mode: calls.append(
            ("publish", value, backend, fqn, mode)
        ),
    )

    assert c.report(parsed) == {"shared": True}
    assert c.compile(parsed) == "SELECT shared"
    assert c.execute_schema(parsed) is result
    assert c.publish_schema(parsed, "result", "overwrite") is None
    assert calls == [
        ("report", parsed, c),
        ("compile", parsed, c),
        ("execute", parsed, c),
        ("publish", parsed, c, "result", "overwrite"),
    ]
    connection.assert_done([])


@pytest.mark.parametrize(
    ("declaration", "message"),
    [
        (
            "data_product: {id: finance.orders, version: 1.0.0, owner: finance}",
            "SkiferEngine",
        ),
        ("sink: {type: postgres}", "sink type 'postgres'"),
        ("materialization: materialized_view", "materialization type 'table'"),
    ],
)
def test_publish_schema_enforces_shared_publication_scope(declaration, message):
    parsed = parse_to_ir(parse_schema(f"""
        tables: [{{name: Orders, alias: Ord}}]
        select_final: [[id, id]]
        {declaration}
    """))
    connection = Connection()
    with pytest.raises(PublicationRefused, match=message):
        connector(connection).publish_schema(parsed, "Result", "overwrite")
    connection.assert_done([])


@pytest.mark.parametrize("body,key", [
    ('tables: [{name: Orders, alias: Ord, filter: ["amount:sql:amount > 0"]}]', "filter:sql"),
    ('select_final: [[amount, out, ["expr:amount * 2"]]]', "op:expr"),
    ('aggregate: {group_by: [country], measures: [[amount, out, first]]}', "agg:first"),
    ('aggregate: {group_by: [country], measures: [[amount, out, last]]}', "agg:last"),
    *[(f'''tables: [{{name: Orders, alias: Ord}}, {{name: Customers, alias: Cust}}]
join: [{{table_from: [Ord, id], table_to: [Cust, id], type: {kind}}}]''', f"join:{kind}")
      for kind in ("left_semi", "left_anti")],
])
def test_core_refusals_raise_before_any_emission(body, key):
    if not body.startswith("tables:"):
        body = 'tables: [{name: Orders, alias: Ord}]\n' + body
    parsed = parse_to_ir(parse_schema(body))
    connection = Connection()
    c = connector(connection)
    assert c.report(parsed)[key].kind == "refused"
    with pytest.raises(SqlCompilationError, match=key):
        c.execute_schema(parsed)
    with pytest.raises(SqlCompilationError, match=key):
        c.publish_schema(parsed, "Result", "overwrite")
    connection.assert_done([])


@pytest.mark.parametrize("sql", [
    "SELECT country FROM orders",
    'SELECT country, "Country" AS "Exact", amount AS total FROM "Db".Sales."Orders"',
])
def test_select_preserves_authored_quotation(sql):
    assert _select(sql) == sql


GOLDEN = json.loads((Path(__file__).parent / "fixtures/snowflake_sql.json").read_text())


@pytest.mark.parametrize("case", [c for c in GOLDEN["cases"] if "sql" in c], ids=lambda c: c["id"])
def test_select_keeps_compiled_golden_sql_byte_for_byte(case):
    assert _select(case["sql"]) == case["sql"]


@pytest.mark.parametrize("name,quoted", [
    ("My Table", '"Db"."Sales"."My Table"'),
    ("orders; DROP TABLE x", '"Db"."Sales"."orders; DROP TABLE x"'),
    ("orders -- x", '"Db"."Sales"."orders -- x"'),
])
def test_compile_quotes_literal_table_names(name, quoted):
    connection = Connection()
    parsed = parse_to_ir(parse_schema(json.dumps(
        {"tables": [{"name": name, "alias": "src"}], "select_final": [["id", "id"]]}
    )))
    assert connector(connection).compile(parsed) == (
        f'WITH "src" AS (SELECT * FROM {quoted}) SELECT "id" AS "id" FROM "src"'
    )
    connection.assert_done([])


@pytest.mark.parametrize("api", ["execute_sql", "execute_sql_with_metadata", "execute_schema"])
def test_successful_execution_transfers_cursor_ownership(api):
    connection = Connection(reply("SELECT 1"))
    c = connector(connection)
    if api == "execute_schema":
        parsed = parse_to_ir(parse_schema('tables: [{name: Orders, alias: ord}]'))
        sql = c.compile(parsed)
        connection.replies = [reply(sql)]
        cursor = c.execute_schema(parsed).dataframe
    else:
        sql = "SELECT 1"
        result = getattr(c, api)(sql)
        cursor = result if api == "execute_sql" else result.dataframe
    assert not cursor.closed
    connection.assert_done([execute(sql)], returned=(cursor,))
    cursor.close()
    connection.assert_done([execute(sql)])


@pytest.mark.parametrize("mode", ["overwrite", "view"])
def test_ddl_failure_closes_internal_cursor(mode):
    kind = "TABLE" if mode == "overwrite" else "VIEW"
    ddl = f'CREATE OR REPLACE {kind} "Db"."Sales"."Orders" AS {SELECT}'
    original = RuntimeError("DDL failure")
    connection = Connection(reply(ACTIVE, rows=[(None,)]), reply(ddl, error=original))
    c = connector(connection)
    with pytest.raises(RuntimeError) as error:
        if mode == "view":
            c.create_or_replace_view("Orders", SELECT)
        else:
            c.write_table("Orders", SELECT, mode)
    assert error.value is original
    connection.assert_done([execute(ACTIVE), execute(ddl)])
