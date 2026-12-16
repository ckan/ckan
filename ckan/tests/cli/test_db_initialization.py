import os
import subprocess
import uuid

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from ckan.common import config


TABLES = {
    "activity": {"activity", "activity_detail"},
    "tracking": {"tracking_raw", "tracking_summary"},
}


@pytest.fixture
def isolated_database(tmp_path, request):
    schema = "test_db_init_" + uuid.uuid4().hex
    admin = sa.create_engine(config["sqlalchemy.url"])
    with admin.begin() as conn:
        conn.execute(sa.schema.CreateSchema(schema))

    engine = sa.create_engine(
        config["sqlalchemy.url"],
        connect_args={"options": f"-csearch_path={schema}"},
    )
    ini = tmp_path / "ckan.ini"
    base_ini = os.path.abspath(request.config.getoption("--ckan-ini"))
    env = os.environ.copy()
    env["CKAN_SQLALCHEMY_URL"] = config["sqlalchemy.url"]
    env["PGOPTIONS"] = f"-csearch_path={schema}"

    def run(plugins, *args, succeeds=True):
        ini.write_text(
            f"[app:main]\nuse = config:{base_ini}\n"
            f"ckan.plugins = {' '.join(plugins)}\n"
        )
        result = subprocess.run(
            ["ckan", "-c", str(ini), "db", *args],
            env=env, text=True, capture_output=True,
        )
        if succeeds:
            assert result.returncode == 0, result.stdout + result.stderr
        else:
            assert result.returncode != 0, result.stdout + result.stderr
        return result

    try:
        yield engine, run
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(sa.schema.DropSchema(schema, cascade=True))
        admin.dispose()


@pytest.mark.parametrize("table", ["package", "activity"])
def test_init_refuses_existing_model_tables(isolated_database, table):
    engine, run = isolated_database
    with engine.begin() as conn:
        conn.execute(sa.text(f"CREATE TABLE {table} (marker text)"))
        conn.execute(sa.text(f"INSERT INTO {table} VALUES ('preserve')"))
        conn.execute(sa.text(
            "CREATE TABLE activity_alembic_version (version_num text)"
        ))
        conn.execute(sa.text(
            "INSERT INTO activity_alembic_version VALUES ('old_plugin')"
        ))

    result = run(["activity"], "init", succeeds=False)
    assert "Failed to create database from model" in result.stderr
    assert table in result.stderr
    assert set(sa.inspect(engine).get_table_names()) == {
        table, "activity_alembic_version"
    }
    with engine.connect() as conn:
        assert conn.execute(sa.text(
            f"SELECT marker FROM {table}"
        )).scalar_one() == "preserve"
        assert conn.execute(sa.text(
            "SELECT version_num FROM activity_alembic_version"
        )).scalar_one() == "old_plugin"


def test_init_succeeds_on_empty_database(isolated_database):
    engine, run = isolated_database
    run(["activity"], "init")
    inspector = sa.inspect(engine)
    assert inspector.has_table("package")
    assert inspector.has_table("activity")
    with engine.connect() as conn:
        assert conn.execute(sa.text(
            "SELECT version_num FROM alembic_version"
        )).scalar_one()
        assert conn.execute(sa.text(
            "SELECT version_num FROM activity_alembic_version"
        )).scalar_one()


def test_init_allows_unrelated_tables(isolated_database):
    engine, run = isolated_database
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE unrelated (marker text)"))
        conn.execute(sa.text("INSERT INTO unrelated VALUES ('preserve')"))
    run(["activity"], "init")
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT marker FROM unrelated")).scalar_one() == (
            "preserve"
        )
    assert sa.inspect(engine).has_table("activity")


@pytest.mark.parametrize("plugin", ["activity", "tracking"])
@pytest.mark.parametrize("initial_command", ["init", "upgrade"])
@pytest.mark.parametrize("initially_enabled", [True, False])
def test_plugin_initialization_paths(
    isolated_database, monkeypatch, plugin, initial_command, initially_enabled
):
    import ckan.model.meta as meta
    from ckan.model.base import BaseModel
    from ckanext.activity.model import activity  # noqa: F401
    from ckanext.tracking import model as tracking_model  # noqa: F401

    # Repository database inspection replaces meta.metadata, not model metadata.
    monkeypatch.setattr(meta, "metadata", sa.MetaData())

    engine, run = isolated_database
    run([plugin] if initially_enabled else [], initial_command)
    if not initially_enabled and initial_command == "init":
        assert not any(
            sa.inspect(engine).has_table(name) for name in TABLES[plugin]
        )
    if not initially_enabled and initial_command == "upgrade":
        with engine.begin() as conn:
            if plugin == "activity":
                conn.execute(sa.text(
                    "INSERT INTO activity (id, activity_type) "
                    "VALUES ('existing', 'new package')"
                ))
            else:
                conn.execute(sa.text(
                    "INSERT INTO tracking_raw (user_key, url, tracking_type) "
                    "VALUES ('existing', '/dataset/test', 'page')"
                ))
    if not initially_enabled:
        run([plugin], "upgrade")

    with engine.connect() as conn:
        inspector = sa.inspect(conn)
        assert all(inspector.has_table(name) for name in TABLES[plugin])
        if plugin == "tracking":
            assert inspector.get_pk_constraint("tracking_summary")["constrained_columns"] == []
            assert inspector.get_pk_constraint("tracking_raw")["constrained_columns"] == [
                "user_key", "url", "access_timestamp"
            ]
        if not initially_enabled and initial_command == "upgrade":
            if plugin == "activity":
                assert conn.execute(sa.text(
                    "SELECT permission_labels FROM activity WHERE id = 'existing'"
                )).scalar_one() == ["public"]
            else:
                assert conn.execute(sa.text(
                    "SELECT user_key FROM tracking_raw WHERE user_key = 'existing'"
                )).scalar_one() == "existing"
        context = MigrationContext.configure(
            conn,
            opts={
                "include_name": lambda name, type_, parent: (
                    type_ != "table" or name in TABLES[plugin]
                ),
                "include_object": lambda obj, name, type_, reflected, compare_to: (
                    type_ != "table" or name in TABLES[plugin]
                ),
                "compare_server_default": True,
            },
        )
        assert compare_metadata(context, BaseModel.metadata) == []

    with engine.begin() as conn:
        if plugin == "activity":
            conn.execute(sa.text(
                "INSERT INTO activity (id, activity_type) "
                "VALUES ('retained', 'new package')"
            ))
        else:
            conn.execute(sa.text(
                "INSERT INTO tracking_summary "
                "(url, tracking_type, count, tracking_date) VALUES "
                "('/test', 'page', 1, '2024-01-01'), "
                "('/test', 'page', 1, '2024-01-02')"
            ))

    run([plugin], "check")
    run([], "upgrade")
    run([], "check")
    run([plugin], "upgrade")
    with engine.connect() as conn:
        assert conn.execute(sa.text(
            f"SELECT version_num FROM {plugin}_alembic_version"
        )).scalar_one()
        if plugin == "activity":
            assert conn.execute(sa.text(
                "SELECT count(*) FROM activity WHERE id = 'retained'"
            )).scalar_one() == 1
        else:
            assert conn.execute(sa.text(
                "SELECT count(*) FROM tracking_summary WHERE url = '/test'"
            )).scalar_one() == 2


@pytest.mark.parametrize("plugin", ["activity", "tracking"])
def test_partial_legacy_tables_are_not_silently_recreated(isolated_database, plugin):
    engine, run = isolated_database
    run([], "init")
    table = "activity" if plugin == "activity" else "tracking_raw"
    with engine.begin() as conn:
        conn.execute(sa.text(f"CREATE TABLE {table} (id text)"))

    result = run([plugin], "upgrade", succeeds=False)
    assert "Expected both" in result.stderr
    assert sa.inspect(engine).has_table(table)


def test_upgrade_repairs_older_model_created_tracking_tables(isolated_database):
    from sqlalchemy.orm import Session
    from ckanext.tracking.model import TrackingSummary

    engine, run = isolated_database
    run(["tracking"], "init")
    with engine.begin() as conn:
        conn.execute(sa.text(
            "ALTER TABLE tracking_summary ADD CONSTRAINT tracking_summary_pkey "
            "PRIMARY KEY (url)"
        ))
        conn.execute(sa.text("DROP INDEX tracking_raw_access_timestamp"))
        conn.execute(sa.text("DROP INDEX tracking_summary_date"))
        conn.execute(sa.text(
            "ALTER TABLE tracking_raw ALTER COLUMN access_timestamp DROP DEFAULT"
        ))
        conn.execute(sa.text(
            "UPDATE tracking_alembic_version SET version_num = 'ff5149c1acc9'"
        ))
        conn.execute(sa.text(
            "INSERT INTO tracking_summary (url, tracking_type, count, tracking_date) "
            "VALUES ('/test', 'page', 1, '2024-01-01')"
        ))

    run(["tracking"], "upgrade")
    run(["tracking"], "check")
    with engine.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO tracking_summary (url, tracking_type, count, tracking_date) "
            "VALUES ('/test', 'page', 1, '2024-01-02')"
        ))
        assert conn.execute(sa.text(
            "SELECT count(*) FROM tracking_summary WHERE url = '/test'"
        )).scalar_one() == 2
    with Session(engine) as session:
        rows = session.scalars(
            sa.select(TrackingSummary).where(TrackingSummary.url == "/test")
        ).all()
        assert len(rows) == 2
        assert rows[0] is not rows[1]
