"""Thin construction of the core semantic runtime with Snowflake rendering."""

from skifer.semantic.semantic import SemanticEngine


def semantic_engine(
    models_dir,
    connector,
    *,
    catalog=None,
    environment="DEV",
    config=None,
    certification_store=None,
) -> SemanticEngine:
    """Use the injected connector; model tables supply schema and optional database.

    With catalog=None use fully qualified model tables. With catalog="Db", a
    two-part model table Sales.Orders resolves to Db.Sales.Orders. All components
    retain their exact case. Connectivity and cursor lifetime belong to the caller.
    """
    return SemanticEngine.from_backend(
        connector,
        models_dir=models_dir,
        dialect="snowflake",
        catalog=catalog,
        environment=environment,
        config=config,
        certification_store=certification_store,
    )
