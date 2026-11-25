"""Optional real-account parity; NEVER EXECUTED during Plan 46.6 implementation.

Enable only with SKIFER_SNOWFLAKE_INTEGRATION=1 and all documented variables.
A fresh session creates UUID-named temporary tables in an existing supplied schema.
Session closure removes them; no user table is replaced and no schema is created.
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

from skifer_snowflake import SnowflakeConnector
from tests._normalize import _rows

GOLDEN = json.loads((Path(__file__).parent / "fixtures/snowflake_sql.json").read_text())
REQUIRED = ("ACCOUNT", "USER", "PASSWORD", "WAREHOUSE", "DATABASE", "SCHEMA", "REFERENCE")
MISSING = [name for name in REQUIRED if not os.environ.get("SKIFER_SNOWFLAKE_" + name)]
pytestmark = pytest.mark.skipif(
    os.environ.get("SKIFER_SNOWFLAKE_INTEGRATION") != "1" or bool(MISSING),
    reason="Real Snowflake integration is opt-in; requires account variables and Spark reference",
)


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


@pytest.fixture(scope="module")
def runtime():
    # The driver is deliberately absent from the normal test environment.
    import snowflake.connector

    raw = Path(os.environ["SKIFER_SNOWFLAKE_REFERENCE"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == GOLDEN["reference_sha256"], (
        "Use the exact Spark reference recorded in snowflake_sql.json"
    )
    reference = json.loads(raw)
    options = {key.lower(): os.environ["SKIFER_SNOWFLAKE_" + key]
               for key in REQUIRED if key != "REFERENCE"}
    if os.environ.get("SKIFER_SNOWFLAKE_ROLE"):
        options["role"] = os.environ["SKIFER_SNOWFLAKE_ROLE"]
    # Identifier-case and autocommit settings are explicit for reproducibility.
    options["session_parameters"] = {"QUOTED_IDENTIFIERS_IGNORE_CASE": False}
    options["autocommit"] = True
    with closing(snowflake.connector.connect(**options)) as connection:
        connector = SnowflakeConnector(
            connection, database=options["database"], schema=options["schema"],
        )
        physical = {name: f"skifer_parity_{uuid4().hex}_{name}" for name in reference["dataset"]}
        with closing(connection.cursor()) as cursor:
            for name, dataset in reference["dataset"].items():
                fqn = ".".join(_quote(part) for part in (
                    options["database"], options["schema"], physical[name],
                ))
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
        yield connector, reference, physical


@pytest.mark.parametrize("case", [c for c in GOLDEN["cases"] if "sql" in c], ids=lambda c: c["id"])
def test_real_snowflake_against_spark_reference(runtime, case):
    connector, reference, physical = runtime
    source = next(c for c in reference["cases"] if c["id"] == case["id"])
    assert source["yaml"] == case["yaml"]
    schema = yaml.safe_load(case["yaml"])
    for table in schema["tables"]:
        table["name"] = physical[table["name"]]
    parsed = parse_to_ir(parse_schema(yaml.safe_dump(schema)))
    expected = [tuple(Decimal(v["decimal"]) if isinstance(v, dict) else v for v in row)
                for row in source["rows_dataframe"]]
    sql = connector.compile(parsed)
    with closing(connector.execute_schema(parsed).dataframe) as cursor:
        names = [column.name for column in cursor.description]
        assert sorted(names) == source["columns"]
        actual = _rows(cursor.fetchall(), names, source["columns"])
    assert expected and actual == expected, (
        f"{case['id']}\nSQL: {sql}\nExpected Spark rows: {expected!r}\nActual: {actual!r}"
    )
