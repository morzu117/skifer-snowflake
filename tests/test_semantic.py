from contextlib import closing

import pytest
import sqlglot
import yaml
from skifer.observability.certification_store import SqliteCertificationStore
from skifer.semantic.access_policy import SemanticAccessDenied
from skifer.semantic.evidence import EvidencePolicy, hash_sql
from skifer.semantic.resolver import SemanticQuery
from sqlglot import exp

from skifer_snowflake import SnowflakeConnector, semantic_engine
from tests.fakes import Connection
from tests.test_connector import execute, reply


@pytest.fixture
def models_dir(tmp_path):
    model = {
        "key": "orders", "name": "orders", "table": "Sales.Orders",
        "dimensions": [{"name": "Country", "sql": "country", "type": "string"}],
        "metrics": [{"name": "Revenue", "sql": "amount", "type": "sum"}],
    }
    (tmp_path / "orders.yaml").write_text(yaml.safe_dump({"models": [model]}))
    (tmp_path / "semantic_catalog.yaml").write_text(yaml.safe_dump({"models": [{
        "key": "orders", "file": "orders.yaml", "dimensions": ["Country"],
        "metrics": ["Revenue"],
    }]}))
    return str(tmp_path)


@pytest.mark.parametrize("catalog,prefix", [(None, '"Sales"'), ("Db", '"Db"."Sales"')])
def test_semantic_end_to_end_native_cursor_and_exact_sql(models_dir, catalog, prefix):
    sql = ('SELECT "country" AS "Country", SUM("amount") AS "Revenue" FROM '
           + prefix + '."Orders" GROUP BY "country"')
    connection = Connection(reply(sql, rows=[("FR", 30)]))
    connector = SnowflakeConnector(connection, database="Db", schema="Sales")
    engine = semantic_engine(models_dir, connector, catalog=catalog)
    assert engine._cache == {}
    result = engine.query_with_evidence(
        SemanticQuery("orders", metrics=["Revenue"], group_by=["Country"]),
        evidence_policy=EvidencePolicy(include_sql=True),
    )
    assert result.dataframe is connection.cursors[0]
    assert result.dataframe.fetchall() == [("FR", 30)]
    assert result.evidence.sql_dialect == "snowflake"
    assert result.evidence.statement_id == "query-123"
    assert result.evidence.to_dict(include_sql=True)["sql_text"] == sql
    assert result.evidence.sql_hash == hash_sql(sql)
    identifiers = list(sqlglot.parse_one(sql, read="snowflake").find_all(exp.Identifier))
    assert identifiers and all(i.args.get("quoted") for i in identifiers)
    result.dataframe.close()
    connection.assert_done([execute(sql)])


def test_semantic_certification_denies_before_execution(models_dir, tmp_path):
    connection = Connection()
    connector = SnowflakeConnector(connection, database="Db", schema="Sales")
    with closing(SqliteCertificationStore(str(tmp_path / "certification.db"))) as store:
        engine = semantic_engine(
            models_dir, connector, catalog="Db", environment="PROD", certification_store=store,
            config={"environments": {"prod": {"semantic_certification_policy": "enforce"}}},
        )
        with pytest.raises(SemanticAccessDenied) as denied:
            engine.query_with_evidence(SemanticQuery("orders", metrics=["Revenue"]))
        assert denied.value.reasons == ("MISSING",)
        # Preflight attests the declared model dependency before SQL resolution.
        assert denied.value.datasets == ("Sales.Orders",)
    connection.assert_done([])
