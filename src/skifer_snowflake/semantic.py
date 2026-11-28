"""Thin construction of the core semantic runtime with Snowflake rendering."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from skifer.semantic.semantic import SemanticEngine


def semantic_engine(
    models_dir,
    connector,
    *,
    catalog=None,
    environment="DEV",
    config=None,
    certification_store=None,
) -> "SemanticEngine":
    """Use the injected connector; model tables supply schema and optional database.

    With catalog=None use fully qualified model tables. With catalog="Db", a
    two-part model table Sales.Orders resolves to Db.Sales.Orders. All components
    retain their exact case. Connectivity and cursor lifetime belong to the caller.
    """
    try:
        from skifer.semantic.semantic import SemanticEngine
    except ModuleNotFoundError as exc:
        if not (exc.name or "").startswith("skifer.semantic"):
            raise
        raise ModuleNotFoundError(
            "semantic_engine requires the semantic extra: "
            "pip install 'skifer-snowflake[semantic]'",
            name=exc.name,
        ) from exc

    return SemanticEngine.from_backend(
        connector,
        models_dir=models_dir,
        dialect="snowflake",
        catalog=catalog,
        environment=environment,
        config=config,
        certification_store=certification_store,
    )
