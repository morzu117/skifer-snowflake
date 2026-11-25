"""The public package and connector import without the Snowflake driver."""

import subprocess
import sys


def test_import_does_not_load_driver_or_semantic_layer():
    subprocess.run([sys.executable, "-c", '''
import sys
import skifer_snowflake
assert skifer_snowflake.__version__ == "0.1.0.dev0"
assert "skifer_snowflake.connector" not in sys.modules
from skifer_snowflake import SnowflakeConnector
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
