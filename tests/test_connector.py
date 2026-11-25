import re
from uuid import UUID

import pytest
from skifer.core.capability_matrix import capability
from skifer.core.connector import (
    CatalogContract,
    ColumnInfo,
    ExecutionContract,
    PublicationContract,
)
from skifer.core.ir import parse_to_ir
from skifer.core.schema_loader import parse_schema
from skifer.core.sql_compiler import SqlCompilationError

from skifer_snowflake import SnowflakeConnector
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
    return [reply(TABLE, rows=[("BASE TABLE",)]),
            reply(select, method="describe", names=names), reply(COLUMNS, rows=columns)]


def preflight_calls(select=SELECT):
    return [execute(TABLE, PARAMS), ("describe", select, None), execute(COLUMNS, PARAMS)]


def test_contracts_metadata_and_native_cursor():
    connection = Connection(reply("SELECT 42", rows=[(42,)]))
    c = connector(connection)
    for contract in (ExecutionContract, CatalogContract, PublicationContract):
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


def test_missing_sfqid_falls_back_to_uuid():
    connection = Connection(reply("SELECT 1", sfqid=None))
    result = connector(connection).execute_sql_with_metadata("SELECT 1")
    assert UUID(result.statement_id).version == 4
    connection.assert_done([execute("SELECT 1")])


@pytest.mark.parametrize("name,expected", [
    ("Orders", "Db.Sales.Orders"), ("Other.Orders", "Db.Other.Orders"),
    ("OtherDb.Other.Orders", "OtherDb.Other.Orders"),
    ('odd"name', 'Db.Sales.odd"name'),
])
def test_resolve(name, expected):
    connection = Connection()
    assert connector(connection).resolve_fqn(name) == expected
    connection.assert_done([])


@pytest.mark.parametrize("name", ["", "a..b", "a.b.c.d", "a. ", "a\x00b", None])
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


def test_quotes_are_escaped_and_values_bound():
    sql = EXISTS.replace('"Db"', '"D""b"')
    ddl = 'CREATE OR REPLACE TABLE "D""b"."S""s"."O""r" AS SELECT 1 AS "I""d"'
    connection = Connection(reply(sql, rows=[('O"r',)]), reply(ddl))
    c = SnowflakeConnector(connection, database='D"b', schema='S"s')
    assert c.table_exists('O"r')
    c.write_table('O"r', 'SELECT 1 AS "I""d"', "overwrite")
    connection.assert_done([execute(sql, ('D"b', 'S"s', 'O"r')), execute(ddl)])


@pytest.mark.parametrize("kind", ["TABLE", "VIEW"])
def test_overwrite_and_view_are_single_ddl(kind):
    ddl = f'CREATE OR REPLACE {kind} "Db"."Sales"."Orders" AS SELECT 1 AS "Id"'
    connection = Connection(reply(ddl))
    c = connector(connection)
    if kind == "TABLE":
        c.write_table("Orders", 'SELECT 1 AS "Id"; -- end', "overwrite")
    else:
        c.create_or_replace_view("Orders", 'SELECT 1 AS "Id"; -- end')
    connection.assert_done([execute(ddl)])


def test_append_orders_by_exact_name_and_owns_transaction():
    connection = Connection(*preflight(), reply(ACTIVE, rows=[(None,)]),
                            reply("BEGIN"), reply(INSERT), reply("COMMIT"))
    connector(connection).write_table("Orders", SELECT, "append")
    connection.assert_done(preflight_calls() + [execute(ACTIVE), execute("BEGIN"),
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
    connection = Connection(*preflight(names=("a", "a"))[:2])
    with pytest.raises(ValueError, match="Duplicate SELECT columns"):
        connector(connection).write_table("Orders", SELECT, "append")
    connection.assert_done(preflight_calls()[:2])


@pytest.mark.parametrize("rows,message", [([], "does not exist"), ([("VIEW",)], "base table")])
def test_append_missing_or_view(rows, message):
    connection = Connection(reply(TABLE, rows=rows))
    with pytest.raises(ValueError, match=message):
        connector(connection).write_table("Orders", SELECT, "append")
    connection.assert_done([execute(TABLE, PARAMS)])


def test_append_refuses_active_transaction_without_committing_caller():
    connection = Connection(*preflight(), reply(ACTIVE, rows=[(123,)]))
    with pytest.raises(ValueError, match="active caller transaction"):
        connector(connection).write_table("Orders", SELECT, "append")
    connection.assert_done(preflight_calls() + [execute(ACTIVE)])


@pytest.mark.parametrize("fail_on", ["insert", "commit"])
@pytest.mark.parametrize("rollback_fails", [False, True])
def test_append_rollback_preserves_original_exception(fail_on, rollback_fails):
    original = RuntimeError("original failure")
    replies = preflight() + [reply(ACTIVE, rows=[(None,)]), reply("BEGIN"),
                             reply(INSERT, error=original if fail_on == "insert" else None)]
    calls = preflight_calls() + [execute(ACTIVE), execute("BEGIN"), execute(INSERT)]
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
    connection = Connection(reply(sql, rows=[("FR",)]), reply(ddl))
    c = connector(connection)
    parsed = parse_to_ir(parse_schema('''
        tables: [{name: Orders, alias: Ord}]
        select_final: [[country, Country, [upper]]]
    '''))
    assert c.compile(parsed) == sql
    assert c.report(parsed) == {"op:upper": capability("snowflake", "op:upper")}
    assert c.capability("op:upper") is capability("snowflake", "op:upper")
    assert c.execute_schema(parsed).dataframe.fetchall() == [("FR",)]
    c.publish_schema(parsed, "Result", "overwrite")
    with pytest.raises(KeyError):
        c.capability("op:unknown")
    connection.assert_done([execute(sql), execute(ddl)])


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
