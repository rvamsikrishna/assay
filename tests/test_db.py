from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, MetaData, Table, inspect, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session, sessionmaker

from assay.db.engine import (
    alembic_config,
    make_engine,
    make_session_factory,
    migrate,
    session_scope,
)
from assay.db.models import Base, MyStatus, PullRequest, Repo
from assay.db.types import UTCDateTime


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


def _insert(conn: Connection, table: str, values: dict[str, object]) -> int:
    """A row with the given values; other required columns get placeholder values.

    The table is read from the database as it is at that revision, not from today's models.
    """
    reflected = Table(table, MetaData(), autoload_with=conn)
    row = dict(values)
    for column in reflected.columns:
        if column.name in row or column.primary_key or column.nullable:
            continue
        if column.server_default is not None:
            continue
        placeholders: dict[type, object] = {
            int: 0,
            float: 0.0,
            bool: False,
            datetime: datetime(2026, 1, 1, tzinfo=UTC),
            dict: {},
            str: "x",
        }
        try:
            python_type = column.type.python_type
        except NotImplementedError:  # JSON and other types without one
            python_type = dict
        row[column.name] = placeholders.get(python_type, "x")
    key = conn.execute(reflected.insert().values(**row)).inserted_primary_key
    if key is None:
        raise AssertionError(f"no row id for {table}")
    return int(key[0])


def test_upgrading_a_database_with_linked_rows(tmp_path: Path) -> None:
    """Rebuilding a table others point at (adding a foreign key) must not trip over them."""
    db_path = tmp_path / "db.sqlite3"
    engine = make_engine(db_path)
    cfg = alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0012")
    with engine.begin() as conn:
        repo = _insert(conn, "repos", {"owner": "acme", "name": "shop"})
        pr = _insert(conn, "pull_requests", {"repo_id": repo, "number": 1})
        snapshot = _insert(conn, "pr_snapshots", {"pr_id": pr})
        run = _insert(conn, "analysis_runs", {"pr_id": pr, "snapshot_id": snapshot})
        agent = _insert(conn, "agent_runs", {"run_id": run, "status": "done"})
        _insert(conn, "llm_calls", {"run_id": run, "agent_run_id": agent})
        _insert(conn, "raw_findings", {"agent_run_id": agent})
        finding = _insert(
            conn,
            "findings",
            {"run_id": run, "pr_id": pr, "severity": "high", "confidence_tier": "likely"},
        )
        _insert(
            conn,
            "draft_comments",
            {"pr_id": pr, "snapshot_id": snapshot, "source_finding_id": finding},
        )

    migrate(engine)

    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert version == ScriptDirectory.from_config(cfg).get_current_head()
        assert conn.execute(text("SELECT count(*) FROM findings")).scalar() == 1
        assert conn.execute(text("SELECT count(*) FROM agent_runs")).scalar() == 1
        drafts = conn.execute(text("SELECT source_finding_id FROM draft_comments")).scalar()
        assert drafts == finding
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    assert (tmp_path / "db.before-migration.sqlite3").is_file()


def test_agent_rows_from_before_the_live_view_get_an_empty_activity(tmp_path: Path) -> None:
    engine = make_engine(tmp_path / "db.sqlite3")
    cfg = alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0024")
    with engine.begin() as conn:
        repo = _insert(conn, "repos", {"owner": "acme", "name": "shop"})
        pr = _insert(conn, "pull_requests", {"repo_id": repo, "number": 1})
        run = _insert(conn, "analysis_runs", {"pr_id": pr})
        _insert(conn, "agent_runs", {"run_id": run, "status": "done"})

    migrate(engine)

    with engine.connect() as conn:
        row = conn.execute(text("SELECT started_at, finished_at, activity FROM agent_runs")).one()
    assert tuple(row) == (None, None, "[]")


def test_a_repository_left_on_strict_follows_the_default_after_upgrading(tmp_path: Path) -> None:
    engine = make_engine(tmp_path / "db.sqlite3")
    cfg = alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0030")
    with engine.begin() as conn:
        _insert(conn, "repos", {"owner": "acme", "name": "shop", "strictness": "strict"})
        _insert(conn, "repos", {"owner": "acme", "name": "api", "strictness": "relaxed"})

    migrate(engine)

    with engine.connect() as conn:
        rows = conn.execute(text("SELECT name, strictness FROM repos ORDER BY name")).all()
    # "strict" was where every repository started, so it cannot be told from a choice.
    assert [tuple(r) for r in rows] == [("api", "relaxed"), ("shop", None)]


def test_a_pr_with_two_active_runs_keeps_the_newest_after_upgrading(tmp_path: Path) -> None:
    engine = make_engine(tmp_path / "db.sqlite3")
    cfg = alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0031")
    with engine.begin() as conn:
        repo = _insert(conn, "repos", {"owner": "acme", "name": "shop"})
        pr = _insert(conn, "pull_requests", {"repo_id": repo, "number": 1})
        other = _insert(conn, "pull_requests", {"repo_id": repo, "number": 2})
        older = _insert(conn, "analysis_runs", {"pr_id": pr, "status": "running"})
        newer = _insert(conn, "analysis_runs", {"pr_id": pr, "status": "queued"})
        done = _insert(conn, "analysis_runs", {"pr_id": pr, "status": "done"})
        alone = _insert(conn, "analysis_runs", {"pr_id": other, "status": "waiting"})

    migrate(engine)

    with engine.connect() as conn:
        rows: dict[int, str] = {
            int(r[0]): str(r[1])
            for r in conn.execute(text("SELECT id, status FROM analysis_runs")).all()
        }
        error = conn.execute(
            text("SELECT error FROM analysis_runs WHERE id = :id"), {"id": older}
        ).scalar()
    assert rows == {older: "failed", newer: "queued", done: "done", alone: "waiting"}
    assert error == "replaced by a newer analysis of the same PR"
    # The index now refuses a second active run for a PR.
    with pytest.raises(IntegrityError), engine.begin() as conn:
        _insert(conn, "analysis_runs", {"pr_id": pr, "status": "running"})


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
