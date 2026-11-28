"""The public package and connector import without the Snowflake driver."""

import subprocess
import sys


def test_importing_connector_semantic_module_loads_neither_driver_nor_core_semantic():
    subprocess.run([sys.executable, "-c", '''
import sys
import skifer_snowflake
assert skifer_snowflake.__version__ == "0.1.0.dev0"
assert "skifer_snowflake.connector" not in sys.modules
from skifer_snowflake import SnowflakeConnector
import skifer_snowflake.semantic
assert SnowflakeConnector.__name__ == "SnowflakeConnector"
assert not any(n == "snowflake" or n.startswith("snowflake.") for n in sys.modules)
assert "skifer.semantic.semantic" not in sys.modules
assert "SnowflakeConnector" in dir(skifer_snowflake)
try:
    skifer_snowflake.unknown
except AttributeError:
    pass
else:
    raise AssertionError("Unknown export accepted")
'''], check=True)


def test_semantic_engine_names_the_required_extra_when_semantic_is_missing():
    subprocess.run([sys.executable, "-c", '''
import builtins
from skifer_snowflake.semantic import semantic_engine

original_import = builtins.__import__

def without_semantic(name, *args, **kwargs):
    if name == "skifer.semantic.semantic":
        raise ModuleNotFoundError(name=name)
    return original_import(name, *args, **kwargs)

builtins.__import__ = without_semantic
try:
    semantic_engine(".", object())
except ModuleNotFoundError as exc:
    assert "pip install 'skifer-snowflake[semantic]'" in str(exc)
else:
    raise AssertionError("semantic_engine accepted a missing semantic extra")
'''], check=True)
