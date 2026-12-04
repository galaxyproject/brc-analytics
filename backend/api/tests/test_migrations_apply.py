"""The migrations have to actually run.

Every other DB test builds its schema from Base.metadata.create_all, which
means a migration could be malformed -- a bad server_default, a constraint the
dialect refuses -- and nothing would notice until a deploy ran
`alembic upgrade head` on startup. This runs the real chain against a throwaway
sqlite file, the same way app.db.session._run_migrations_sync does.
"""

import logging
from contextlib import contextmanager

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from app.core.config import get_settings
from app.db.models import KmindexNotification
from app.db.session import _alembic_ini_path

GALAXY_JOBS_COLUMNS = {
    "created_at",
    "galaxy_instance_url",
    "galaxy_job_id",
    "id",
    "params",
    "tool",
    "user_id",
}


@contextmanager
def _logging_restored():
    """Undo any logger-disabling side effect of running alembic's env.py.

    env.py passes disable_existing_loggers=False now, but if that regresses,
    every logger the ini doesn't name switches off -- which would silently
    empty caplog for whatever test runs next, not just fail the test below.
    """
    before = {
        name: logger.disabled
        for name, logger in logging.root.manager.loggerDict.items()
        if isinstance(logger, logging.Logger)
    }
    try:
        yield
    finally:
        for name, was_disabled in before.items():
            logger = logging.root.manager.loggerDict.get(name)
            if isinstance(logger, logging.Logger):
                logger.disabled = was_disabled


@pytest.fixture()
def migrated_db(tmp_path, monkeypatch):
    """Apply every migration to a fresh sqlite file, return its sync URL."""
    db_path = tmp_path / "migrations.db"
    # env.py reads the URL from settings, not from the Config, so the env var
    # is what actually steers this -- and it needs the async driver.
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    get_settings.cache_clear()

    cfg = Config(str(_alembic_ini_path()))
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_path}")
    with _logging_restored():
        command.upgrade(cfg, "head")

    yield f"sqlite:///{db_path}"
    get_settings.cache_clear()


def test_upgrade_leaves_app_loggers_enabled(tmp_path, monkeypatch):
    """Startup migrations must not switch off the app's own logging.

    The backend runs `alembic upgrade head` in-process after its modules have
    created their loggers, so a fileConfig that disables existing loggers
    silences every app warning for the life of the process.
    """
    app_logger = logging.getLogger("app.services.galaxy_service")
    db_path = tmp_path / "logging.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    get_settings.cache_clear()
    cfg = Config(str(_alembic_ini_path()))
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_path}")
    try:
        with _logging_restored():
            command.upgrade(cfg, "head")
            assert not app_logger.disabled
    finally:
        get_settings.cache_clear()


KMINDEX_SUBMISSIONS_COLUMNS = {
    "created_at",
    "galaxy_job_id",
    "id",
    "identity",
    "indexes",
    "partner_id",
    "query_bases",
    "source",
    "threshold",
    "user_id",
    "zvalue",
}


def test_upgrade_head_creates_kmindex_submissions(migrated_db):
    engine = create_engine(migrated_db)
    try:
        inspector = inspect(engine)
        columns = {c["name"] for c in inspector.get_columns("kmindex_submissions")}
        assert columns == KMINDEX_SUBMISSIONS_COLUMNS
    finally:
        engine.dispose()


def test_kmindex_submissions_has_a_per_user_history_index(migrated_db):
    engine = create_engine(migrated_db)
    try:
        indexes = {
            i["name"]: i["column_names"]
            for i in inspect(engine).get_indexes("kmindex_submissions")
        }
        assert indexes["ix_kmindex_submissions_user_id_created_at"] == [
            "user_id",
            "created_at",
        ]
    finally:
        engine.dispose()


def test_upgrade_head_creates_galaxy_jobs(migrated_db):
    engine = create_engine(migrated_db)
    try:
        inspector = inspect(engine)
        assert "galaxy_jobs" in inspector.get_table_names()

        columns = {c["name"] for c in inspector.get_columns("galaxy_jobs")}
        assert columns == GALAXY_JOBS_COLUMNS
    finally:
        engine.dispose()


def test_galaxy_jobs_indexes_and_constraints_are_named(migrated_db):
    engine = create_engine(migrated_db)
    try:
        inspector = inspect(engine)
        index_names = {i["name"] for i in inspector.get_indexes("galaxy_jobs")}
        assert "ix_galaxy_jobs_user_id" in index_names

        unique_names = {
            u["name"] for u in inspector.get_unique_constraints("galaxy_jobs")
        }
        assert "uq_galaxy_jobs_galaxy_job_id" in unique_names
    finally:
        engine.dispose()


def test_galaxy_jobs_params_defaults_to_an_empty_object(migrated_db):
    engine = create_engine(migrated_db)
    try:
        params = next(
            c
            for c in inspect(engine).get_columns("galaxy_jobs")
            if c["name"] == "params"
        )
        assert params["default"] is not None
        assert "{}" in str(params["default"])
    finally:
        engine.dispose()


def test_orm_json_columns_match_what_the_migrations_create():
    """The models and the migrations must agree on JSON vs JSONB.

    Every migration types its JSON columns through an identical `_json_type()`
    helper -- JSONB on PostgreSQL, plain JSON elsewhere -- while the models
    declared bare JSON. On Postgres that put the ORM and the live schema in
    disagreement on all seven columns, which surfaces as autogenerate
    proposing a migration that changes nothing anybody asked for, and as the
    wrong answer whenever someone reads the metadata to find out what a column
    actually is.

    Driven off the metadata rather than a hand-written list so a JSON column
    added later is covered without anyone remembering to add it here.
    """
    from sqlalchemy.dialects import postgresql, sqlite

    from app.db.models import Base

    json_columns = [
        (table.name, column)
        for table in Base.metadata.sorted_tables
        for column in table.c
        if "JSON" in column.type.compile(postgresql.dialect()).upper()
    ]
    # Ten today. The assertion is the shape, not the number, but a count of
    # zero would pass every check below while testing nothing.
    assert len(json_columns) == 10

    for name, column in json_columns:
        where = f"{name}.{column.name}"
        assert column.type.compile(postgresql.dialect()) == "JSONB", where
        assert column.type.compile(sqlite.dialect()) == "JSON", where


def test_turn_log_logan_job_id_upgrades_and_downgrades(migrated_db, monkeypatch):
    """0008 adds an indexed, nullable logan_job_id; its downgrade removes both
    and leaves the table's other indexes alone (SQLite rebuilds the table to
    drop a column, which is where an index could get lost)."""

    def _columns_and_indexes():
        engine = create_engine(migrated_db)
        try:
            inspector = inspect(engine)
            columns = {
                c["name"]: c for c in inspector.get_columns("assistant_turn_log")
            }
            indexes = {
                i["name"]: i["column_names"]
                for i in inspector.get_indexes("assistant_turn_log")
            }
            return columns, indexes
        finally:
            engine.dispose()

    columns, indexes = _columns_and_indexes()
    assert columns["logan_job_id"]["nullable"] is True
    assert indexes["ix_assistant_turn_log_logan_job_id"] == ["logan_job_id"]
    before = {k: v for k, v in indexes.items() if "logan" not in k}

    async_url = migrated_db.replace("sqlite:///", "sqlite+aiosqlite:///")
    monkeypatch.setenv("DATABASE_URL", async_url)
    get_settings.cache_clear()
    cfg = Config(str(_alembic_ini_path()))
    cfg.set_main_option("sqlalchemy.url", async_url)
    with _logging_restored():
        command.downgrade(cfg, "20261005_0007")
    columns, indexes = _columns_and_indexes()
    assert "logan_job_id" not in columns
    assert indexes == before

    with _logging_restored():
        command.upgrade(cfg, "head")
    columns, indexes = _columns_and_indexes()
    assert "logan_job_id" in columns
    assert indexes["ix_assistant_turn_log_logan_job_id"] == ["logan_job_id"]


def test_turn_log_logan_job_id_matches_the_model(migrated_db):
    """Every other DB test builds its schema from the ORM, so a migration that
    drifted from it would go unnoticed there. The column's length and its
    index must agree between the two."""
    from app.db.models import AssistantTurnLog

    engine = create_engine(migrated_db)
    try:
        inspector = inspect(engine)
        column = next(
            c
            for c in inspector.get_columns("assistant_turn_log")
            if c["name"] == "logan_job_id"
        )
        migrated_indexes = {
            i["name"]: (tuple(i["column_names"]), bool(i["unique"]))
            for i in inspector.get_indexes("assistant_turn_log")
            if "logan_job_id" in i["column_names"]
        }
    finally:
        engine.dispose()

    model_column = AssistantTurnLog.__table__.c.logan_job_id
    assert column["type"].length == model_column.type.length
    assert column["nullable"] == model_column.nullable
    model_indexes = {
        i.name: (tuple(c.name for c in i.columns), bool(i.unique))
        for i in AssistantTurnLog.__table__.indexes
        if "logan_job_id" in i.columns
    }
    assert migrated_indexes == model_indexes


def test_kmindex_notifications_matches_the_model(migrated_db):
    """The notification tests build the table from the ORM, so only this sees
    a column or index the migration lacks."""
    table = KmindexNotification.__table__
    engine = create_engine(migrated_db)
    try:
        inspector = inspect(engine)
        columns = {c["name"]: c["nullable"] for c in inspector.get_columns(table.name)}
        indexes = {
            i["name"]: i["column_names"] for i in inspector.get_indexes(table.name)
        }
    finally:
        engine.dispose()

    assert columns == {c.name: c.nullable for c in table.columns}
    assert indexes == {i.name: [c.name for c in i.columns] for i in table.indexes}


def test_upgrade_head_creates_kmindex_held_searches(migrated_db):
    engine = create_engine(migrated_db)
    try:
        inspector = inspect(engine)
        columns = {c["name"] for c in inspector.get_columns("kmindex_held_searches")}
        assert columns == {
            "attempts",
            "created_at",
            "galaxy_job_id",
            "id",
            "last_attempt_at",
            "search_key",
            "sent_at",
            "status",
            "submission",
            "tool_request_id",
        }
        notes = {c["name"] for c in inspector.get_columns("kmindex_notifications")}
        assert "hold_id" in notes
    finally:
        engine.dispose()


def test_a_notification_may_wait_on_a_hold_alone(migrated_db):
    engine = create_engine(migrated_db)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO kmindex_notifications "
                "(id, hold_id, result_url, status, created_at) "
                "VALUES ('n1', 'h1', 'https://x/r?job=', 'pending', "
                "'2026-12-01 00:00:00')"
            )
            with pytest.raises(Exception):
                with connection.begin_nested():
                    connection.exec_driver_sql(
                        "INSERT INTO kmindex_notifications "
                        "(id, result_url, status, created_at) "
                        "VALUES ('n2', 'https://x/r?job=', 'pending', "
                        "'2026-12-01 00:00:00')"
                    )
    finally:
        engine.dispose()
