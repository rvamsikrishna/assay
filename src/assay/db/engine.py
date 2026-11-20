"""Engine, sessions and migrations."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def make_engine(db_path: Path | None) -> Engine:
    """SQLite engine. `None` gives an in-memory database (tests only)."""
    url = f"sqlite:///{db_path.as_posix()}" if db_path is not None else "sqlite://"
    kwargs: dict[str, Any] = {"connect_args": {"check_same_thread": False, "timeout": 30}}
    if db_path is None:
        from sqlalchemy.pool import StaticPool  # noqa: PLC0415 - test-only path

        kwargs["poolclass"] = StaticPool
    engine = create_engine(url, **kwargs)

    @event.listens_for(engine, "connect")
    def _set_pragmas(dbapi_connection: Any, _record: Any) -> None:  # noqa: ANN401 - DB-API object
        cursor = dbapi_connection.cursor()
        try:
            if db_path is not None:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
        finally:
            cursor.close()

    return engine


def alembic_config() -> Config:
    cfg = Config()
    # The connection is handed over in `migrate`; no URL goes through configparser, which
    # would choke on the percent-encoded characters of Windows paths.
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    return cfg


class MigrationError(RuntimeError):
    pass


def _pending(connection: Connection, cfg: Config) -> bool:
    current = MigrationContext.configure(connection).get_current_revision()
    return current != ScriptDirectory.from_config(cfg).get_current_head()


def _back_up(connection: Connection, db_path: Path) -> Path:
    """A copy of the database before migrating: SQLite schema changes are not all atomic."""
    connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    backup = db_path.with_name(f"{db_path.stem}.before-migration{db_path.suffix}")
    shutil.copyfile(db_path, backup)
    return backup


def migrate(engine: Engine) -> None:
    """Bring the schema to the latest migration.

    Foreign keys are switched off while migrating: SQLite changes a table's constraints by
    copying it and dropping the old one, which other rows' references would block. Every
    reference is checked afterwards. A file database is copied first when anything is to do.
    """
    cfg = alembic_config()
    db_path = Path(engine.url.database) if engine.url.database else None
    with engine.connect() as connection:
        # Before any statement starts a transaction: the pragma is ignored inside one.
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            if not _pending(connection, cfg):
                return
            if db_path is not None and db_path.is_file():
                _back_up(connection, db_path)
            cfg.attributes["connection"] = connection
            command.upgrade(cfg, "head")
            connection.commit()
            broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            if broken:
                raise MigrationError(
                    f"migrating left {len(broken)} broken reference(s): {broken[:5]}"
                )
        finally:
            connection.rollback()
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.commit()


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """One unit of work: commits on success, rolls back on error."""
    session = factory()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
