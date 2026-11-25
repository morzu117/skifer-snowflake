"""Freeze syntax, not execution parity.

python scripts/freeze_sql.py /path/to/skifer-duckdb/tests/fixtures/parity_reference.json \
    --skifer-repo /path/to/skifer

The imported core must be that clean checkout. Review output before committing.
"""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

import sqlglot
from skifer.core import sql_compiler
from skifer.core.ir import parse_to_ir
from skifer.core.schema_loader import parse_schema
from skifer.core.sql_compiler import SqlCompilationError, compile_select
from sqlglot import exp

ROOT = Path(__file__).resolve().parents[1]


def freeze(reference_path, skifer_repo):
    core = skifer_repo.resolve()
    assert Path(sql_compiler.__file__).resolve().is_relative_to(core)
    subprocess.run(["git", "-C", str(core), "diff", "--exit-code", "HEAD", "--", "src/"],
                   check=True, capture_output=True)
    sha = subprocess.check_output(["git", "-C", str(core), "rev-parse", "HEAD"], text=True).strip()
    raw = reference_path.read_bytes()
    reference = json.loads(raw)
    assert len(reference["cases"]) == 23
    cases = []
    for case in reference["cases"]:
        frozen = {"id": case["id"], "yaml": case["yaml"]}
        try:
            sql = compile_select(parse_to_ir(parse_schema(case["yaml"])), dialect="snowflake")
        except SqlCompilationError as error:
            frozen["refused"] = str(error)
        else:
            tree = sqlglot.parse_one(sql, read="snowflake")
            identifiers = list(tree.find_all(exp.Identifier))
            assert identifiers and all(i.args.get("quoted") for i in identifiers), case["id"]
            frozen["sql"] = sql
        cases.append(frozen)
    return {
        "skifer_commit": sha,
        "sqlglot_version": sqlglot.__version__,
        "reference_skifer_commit": reference["skifer_commit"],
        "reference_sha256": hashlib.sha256(raw).hexdigest(),
        "cases": cases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--skifer-repo", required=True, type=Path)
    args = parser.parse_args()
    frozen = freeze(args.reference, args.skifer_repo)
    path = ROOT / "tests/fixtures/snowflake_sql.json"
    path.write_text(json.dumps(frozen, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{sum('sql' in case for case in frozen['cases'])} compiled, "
          f"{sum('refused' in case for case in frozen['cases'])} refused")


if __name__ == "__main__":
    main()
