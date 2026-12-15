"""Verify remote B14 ledger columns against the SQL migration sequence."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "apps" / "korean-ai-platform" / "migrations"
TABLES = ("b14_model_call", "b14_model_call_attempt")


def migration_files(migrations_dir: Path = MIGRATIONS) -> list[Path]:
    """Return every numbered migration in the same order Wrangler applies them."""
    files = sorted(migrations_dir.glob("*.sql"))
    if not files:
        raise AssertionError(f"no SQL migrations found in {migrations_dir}")

    versions = [path.name.split("_", 1)[0] for path in files]
    expected = [f"{number:04d}" for number in range(1, len(files) + 1)]
    if versions != expected:
        raise AssertionError(f"migration sequence must be consecutive: {versions}")
    return files


def apply_migrations(migrations: Sequence[Path]) -> dict[str, list[str]]:
    """Apply the supplied SQL files to an in-memory SQLite database in order."""
    connection = sqlite3.connect(":memory:")
    try:
        for migration in migrations:
            connection.executescript(migration.read_text(encoding="utf-8"))

        schema: dict[str, list[str]] = {}
        for table in TABLES:
            rows = connection.execute(f'PRAGMA table_info("{table}")').fetchall()
            if not rows:
                raise AssertionError(f"migration sequence did not create {table}")
            schema[table] = [row[1] for row in rows]
        return schema
    finally:
        connection.close()


def assert_schema_matches(
    expected: Mapping[str, Sequence[str]],
    actual: Mapping[str, Sequence[str]],
) -> None:
    """Require exact column names and order for both ledger tables."""
    for table in TABLES:
        expected_columns = list(expected[table])
        actual_columns = list(actual[table])
        if actual_columns != expected_columns:
            raise AssertionError(
                f"{table} column list mismatch: "
                f"expected {expected_columns}, found {actual_columns}"
            )


def _rows(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "results" in data:
        data = data["results"]
    if isinstance(data, list) and data and isinstance(data[0], dict) and "results" in data[0]:
        data = data[0]["results"]
    if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
        raise AssertionError(f"unexpected schema readback format in {path}")
    return data


def verify_remote_schema(
    call_columns_json: Path,
    attempt_columns_json: Path,
    github_env: Path | None = None,
) -> dict[str, list[str]]:
    migrations = migration_files()
    expected = apply_migrations(migrations)
    actual = {
        "b14_model_call": [row["name"] for row in _rows(call_columns_json)],
        "b14_model_call_attempt": [row["name"] for row in _rows(attempt_columns_json)],
    }
    assert_schema_matches(expected, actual)

    migration_ids = [path.name.split("_", 1)[0] for path in migrations]
    migration_marker = ",".join(migration_ids)
    column_marker = (
        f"{len(actual['b14_model_call'])},{len(actual['b14_model_call_attempt'])}"
    )
    print(f"D1_MIGRATIONS={migration_marker}")
    print("B14_LEDGER_COLUMN_ASSERT=PASS")
    print(f"B14_LEDGER_COLUMNS={column_marker}")

    if github_env is not None:
        with github_env.open("a", encoding="utf-8") as environment:
            environment.write(f"D1_MIGRATIONS={migration_marker}\n")
            environment.write(f"B14_LEDGER_COLUMNS={column_marker}\n")
    return actual


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--call-columns-json", type=Path, required=True)
    parser.add_argument("--attempt-columns-json", type=Path, required=True)
    parser.add_argument("--github-env", type=Path)
    args = parser.parse_args()
    verify_remote_schema(
        args.call_columns_json,
        args.attempt_columns_json,
        github_env=args.github_env,
    )


if __name__ == "__main__":
    main()
