from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa

import ckan.plugins.toolkit as tk
from ckan import model, types
from ckan.tests import helpers


@pytest.mark.usefixtures("clean_db")
class TestRelationshipsDisabled:
    def test_actions_not_registered_when_disabled(self):
        for action_name in (
            "package_relationship_create",
            "package_relationships_list",
            "package_relationship_update",
            "package_relationship_delete",
        ):
            with pytest.raises(KeyError):
                tk.get_action(action_name)

    def test_package_show_omits_relationships_and_runs_no_relationship_queries(
        self, package: dict[str, Any]
    ):
        executed_sql: list[str] = []

        def before_cursor_execute(
            conn, cursor, statement, parameters, context, executemany
        ):
            executed_sql.append(statement)

        engine = model.meta.engine
        sa.event.listen(engine, "before_cursor_execute", before_cursor_execute)
        try:
            shown = helpers.call_action(
                "package_show", context={"use_cache": False}, id=package["id"]
            )
        finally:
            sa.event.remove(engine, "before_cursor_execute", before_cursor_execute)

        assert "relationships_as_subject" not in shown
        assert "relationships_as_object" not in shown
        assert not any("package_relationship" in sql for sql in executed_sql)

    def test_dataset_purge_works_without_relationships_plugin(
        self, package: dict[str, Any]
    ):
        helpers.call_action(
            "dataset_purge", context={"ignore_auth": True}, id=package["id"]
        )
        assert model.Package.get(package["id"]) is None

    def test_dataset_purge_cascades_leftover_relationship_rows_when_disabled(
        self, package_factory: types.TestFactory
    ):
        child = package_factory()
        parent = package_factory()

        with model.ensure_engine().begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO package_relationship "
                    "(id, subject_package_id, object_package_id, type, comment, state) "
                    "VALUES (:id, :subj, :obj, :type, :comment, :state)"
                ),
                {
                    "id": "leftover-rel-1",
                    "subj": child["id"],
                    "obj": parent["id"],
                    "type": "child_of",
                    "comment": "",
                    "state": "active",
                },
            )

        helpers.call_action(
            "dataset_purge", context={"ignore_auth": True}, id=parent["id"]
        )

        assert model.Package.get(parent["id"]) is None
        with model.ensure_engine().connect() as conn:
            remaining = conn.execute(
                sa.text("SELECT COUNT(*) FROM package_relationship")
            ).scalar()
        assert remaining == 0
