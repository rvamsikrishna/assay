from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session, sessionmaker

from prwb.db.engine import make_engine, make_session_factory, migrate, session_scope
from prwb.db.models import Base, MyStatus, PullRequest, Repo
from prwb.db.types import UTCDateTime


def test_migrations_match_models(tmp_path: Path) -> None:
    engine = make_engine(tmp_path / "db.sqlite3")
    migrate(engine)
    with engine.connect() as conn:
        diff = compare_metadata(
            MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata
        )
    assert diff == [], "models changed without a migration; run alembic revision --autogenerate"


def test_migrate_is_idempotent_and_creates_tables(tmp_path: Path) -> None:
    engine = make_engine(tmp_path / "db.sqlite3")
    migrate(engine)
    migrate(engine)
    tables = set(inspect(engine).get_table_names())
    assert {"repos", "pull_requests", "findings", "jobs", "llm_calls", "alembic_version"} <= tables


def test_file_database_uses_wal_and_foreign_keys(tmp_path: Path) -> None:
    engine = make_engine(tmp_path / "db.sqlite3")
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1


def _factory() -> sessionmaker[Session]:
    engine = make_engine(None)
    migrate(engine)
    return make_session_factory(engine)


def _add_all(factory: sessionmaker[Session], *objects: object) -> None:
    with session_scope(factory) as session:
        for obj in objects:
            session.add(obj)
            session.flush()


def _fail_inside_scope(factory: sessionmaker[Session]) -> None:
    with session_scope(factory) as session:
        session.add(Repo(owner="o", name="r2", remote_url="x", mirror_path="m"))
        raise RuntimeError("boom")


def test_foreign_keys_are_enforced() -> None:
    with pytest.raises(IntegrityError):
        _add_all(_factory(), PullRequest(repo_id=999, number=1, url="u"))


def test_session_scope_commits_and_rolls_back() -> None:
    factory = _factory()
    _add_all(factory, Repo(owner="o", name="r", remote_url="x", mirror_path="m"))
    with pytest.raises(RuntimeError, match="boom"):
        _fail_inside_scope(factory)
    with session_scope(factory) as session:
        assert [r.name for r in session.query(Repo).all()] == ["r"]


def test_enum_and_defaults_round_trip() -> None:
    engine = make_engine(None)
    migrate(engine)
    factory = make_session_factory(engine)
    with session_scope(factory) as session:
        repo = Repo(owner="o", name="r", remote_url="x", mirror_path="m")
        session.add(repo)
        session.flush()
        session.add(PullRequest(repo_id=repo.id, number=7, url="u"))
    with session_scope(factory) as session:
        pr = session.query(PullRequest).one()
        assert pr.my_status is MyStatus.NEW
        assert pr.severity_counts == {}
        assert pr.repo.full_name == "o/r"
        assert pr.created_at.tzinfo is UTC


def test_invalid_enum_value_is_rejected() -> None:
    factory = _factory()
    _add_all(factory, Repo(owner="o", name="r", remote_url="x", mirror_path="m"))
    with pytest.raises(StatementError):
        _add_all(factory, PullRequest(repo_id=1, number=1, url="u", my_status="bogus"))


class TestUTCDateTime:
    def test_converts_other_zones_to_utc(self) -> None:
        kolkata = timezone(timedelta(hours=5, minutes=30))
        stored = UTCDateTime().process_bind_param(datetime(2026, 1, 1, 12, 0, tzinfo=kolkata), None)  # type: ignore[arg-type]
        assert stored == datetime(2026, 1, 1, 6, 30)

    def test_rejects_naive(self) -> None:
        with pytest.raises(ValueError, match="naive"):
            UTCDateTime().process_bind_param(datetime(2026, 1, 1), None)  # type: ignore[arg-type]

    def test_none_passes_through(self) -> None:
        assert UTCDateTime().process_bind_param(None, None) is None  # type: ignore[arg-type]
        assert UTCDateTime().process_result_value(None, None) is None  # type: ignore[arg-type]
