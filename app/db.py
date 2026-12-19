"""Database access. SQLite for v1; the same SQL runs on Postgres.

DATABASE_URL selects the driver:
    sqlite:///var/recruiter.db      (default)
    postgresql://user:pw@host/db    (requires `pip install "psycopg[binary]"`)

Only the connection, the placeholder style and the DDL file change between the
two. Every query in this codebase is written once.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA_DIR = Path(__file__).resolve().parent


class Database:
    def __init__(self, url: str):
        self.url = url
        self.dialect = "postgres" if url.startswith(("postgresql://", "postgres://")) else "sqlite"
        if self.dialect == "sqlite":
            raw = url[len("sqlite:///"):] if url.startswith("sqlite:///") else url
            self.path = Path(raw)
            if str(self.path) != ":memory:":
                self.path.parent.mkdir(parents=True, exist_ok=True)
        else:
            self.path = None

    # ---------------------------------------------------------------- connect
    def connect(self) -> Any:
        if self.dialect == "sqlite":
            conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            if str(self.path) != ":memory:":
                conn.execute("PRAGMA journal_mode = WAL")
            return conn
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:  # pragma: no cover - optional driver
            raise RuntimeError(
                "DATABASE_URL points at Postgres but psycopg is not installed. "
                'Run: pip install "psycopg[binary]"'
            ) from exc
        return psycopg.connect(self.url, row_factory=dict_row)

    @property
    def placeholder(self) -> str:
        return "?" if self.dialect == "sqlite" else "%s"

    def q(self, sql: str) -> str:
        """Translate '?' placeholders for Postgres. Our SQL contains no '?' literals."""
        return sql if self.dialect == "sqlite" else sql.replace("?", "%s")

    # ----------------------------------------------------------------- schema
    def init_schema(self) -> None:
        name = "schema.sql" if self.dialect == "sqlite" else "schema_postgres.sql"
        ddl = (SCHEMA_DIR / name).read_text(encoding="utf-8")
        with self.connect() as conn:
            if self.dialect == "sqlite":
                conn.executescript(ddl)
                self._widen_application_states(conn, ddl)
                self._add_missing_columns(conn)
                conn.commit()
            else:  # pragma: no cover - needs a live server
                with conn.cursor() as cur:
                    cur.execute(ddl)
                conn.commit()

    # ------------------------------------------------------------- migration
    def _add_missing_columns(self, conn: Any) -> None:
        """Add a column that a later version introduced. SQLite allows this in place."""
        wanted = {
            "criterion_score": {"reason_code": "TEXT"},
        }
        for table, columns in wanted.items():
            existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if not existing:
                continue
            for name, ddl_type in columns.items():
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}")

    def _widen_application_states(self, conn: Any, ddl: str) -> None:
        """Add the quarantine and needs_ocr states to a database made before them.

        SQLite cannot alter a CHECK constraint, so the table is rebuilt: create
        the new shape, copy every row, drop the old one, put the indexes back.
        Foreign keys are switched off for the swap so dropping the old table
        cannot cascade, and legacy_alter_table keeps the rename from rewriting
        the child tables' references. A database created by this version is left
        untouched, so this is a no-op on every fresh install.
        """
        import re

        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'application'"
        ).fetchone()
        if row is None or not row["sql"] or "quarantined" in row["sql"]:
            return
        match = re.search(r"CREATE TABLE IF NOT EXISTS application \(.*?\n\);", ddl, re.DOTALL)
        if match is None:
            return
        block = match.group(0).replace("CREATE TABLE IF NOT EXISTS application",
                                       "CREATE TABLE application__new", 1)
        columns = [r["name"] for r in conn.execute("PRAGMA table_info(application)").fetchall()]
        column_list = ", ".join(columns)
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("PRAGMA legacy_alter_table = ON")
        try:
            conn.execute("BEGIN")
            conn.execute("ALTER TABLE application RENAME TO application__old")
            conn.execute(block)
            conn.execute(f"INSERT INTO application ({column_list}) SELECT {column_list} FROM application__old")
            conn.execute("DROP TABLE application__old")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_application_state ON application(state)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_application_email ON application(candidate_email)")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.execute("PRAGMA legacy_alter_table = OFF")
            conn.execute("PRAGMA foreign_keys = ON")

    # ------------------------------------------------------------ transaction
    @contextmanager
    def tx(self) -> Iterator[Any]:
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def read(self) -> Iterator[Any]:
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()
