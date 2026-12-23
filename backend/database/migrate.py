"""Idempotent MySQL migration runner for sbsteqgf_faceai."""
from pathlib import Path
from sqlalchemy import text
from backend.database.db import engine


def run_migrations() -> None:
    migrations_dir = Path(__file__).parent / "migrations"
    sql_files = sorted(migrations_dir.glob("*.sql"))
    if not sql_files:
        print("No migration files found.")
        return

    with engine.begin() as conn:
        for sql_file in sql_files:
            print(f"Applying migration: {sql_file.name}")
            content = sql_file.read_text(encoding="utf-8")
            # Strip single-line SQL comments before splitting on ';'
            lines = [
                line for line in content.splitlines()
                if not line.strip().startswith("--")
            ]
            cleaned = "\n".join(lines)
            statements = [stmt.strip() for stmt in cleaned.split(";") if stmt.strip()]
            for stmt in statements:
                conn.execute(text(stmt))
            print(f"  Applied {len(statements)} statements from {sql_file.name}.")


if __name__ == "__main__":
    run_migrations()
    print("All migrations completed successfully.")
