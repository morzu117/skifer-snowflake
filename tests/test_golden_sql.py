"""Byte stability and parsed syntax only: no Snowflake result is proven here."""

import json
from pathlib import Path

import pytest
import sqlglot
from skifer.core.capability_matrix import MATRIX
from skifer.core.ir import parse_to_ir
from skifer.core.schema_loader import parse_schema
from skifer.core.sql_compiler import SqlCompilationError, compile_select
from sqlglot import exp

from scripts.render_capabilities import END, START, table

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = json.loads((ROOT / "tests/fixtures/snowflake_sql.json").read_text())


def test_provenance_and_coverage():
    assert len(GOLDEN["skifer_commit"]) == 40
    assert GOLDEN["sqlglot_version"]
    assert len(GOLDEN["cases"]) == 23
    assert sum("sql" in c for c in GOLDEN["cases"]) == 20
    assert {c["id"] for c in GOLDEN["cases"] if "refused" in c} == {
        "functional_dependency_first_last", "join_left_semi", "join_left_anti",
    }
    assert all(s.kind in {"conditional", "refused"} for s in MATRIX["snowflake"].values())


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda c: c["id"])
def test_frozen_sql(case):
    parsed = parse_to_ir(parse_schema(case["yaml"]))
    if "refused" in case:
        with pytest.raises(SqlCompilationError) as error:
            compile_select(parsed, dialect="snowflake")
        assert str(error.value) == case["refused"]
    else:
        assert compile_select(parsed, dialect="snowflake") == case["sql"]
        statements = sqlglot.parse(case["sql"], read="snowflake")
        assert len(statements) == 1 and isinstance(statements[0], exp.Select)
        identifiers = list(statements[0].find_all(exp.Identifier))
        assert identifiers and all(i.args.get("quoted") for i in identifiers)


def test_readme_capabilities_are_generated_from_core():
    generated = (ROOT / "README.md").read_text().split(START)[1].split(END)[0].strip()
    assert generated == table()
