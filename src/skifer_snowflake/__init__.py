"""Snowflake execution, catalog and publication for Skifer, loaded on demand."""

from importlib import import_module

__version__ = "0.1.0.dev0"
__all__ = ["SnowflakeConnector", "__version__", "semantic_engine"]

_EXPORTS = {
    "semantic_engine": (".semantic", "semantic_engine"),
    "SnowflakeConnector": (".connector", "SnowflakeConnector"),
}


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module, attribute = _EXPORTS[name]
    value = getattr(import_module(module, __name__), attribute)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
