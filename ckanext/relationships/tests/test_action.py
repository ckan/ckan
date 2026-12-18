from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa

import ckan.plugins.toolkit as tk
from ckan import model, types
from ckan.tests import helpers

from ckanext.relationships.model import PackageRelationship


@pytest.mark.ckan_config("ckan.plugins", "relationships")
@pytest.mark.usefixtures("clean_db", "with_plugins")
class TestPackageRelationshipActions:
    def test_create_list_update_delete(self, package_factory: types.TestFactory):
        pkg1 = package_factory()
        pkg2 = package_factory()

        created = helpers.call_action(
            "package_relationship_create",
            subject=pkg1["name"],
            object=pkg2["name"],
            type="depends_on",
            comment="initial",
        )
        assert created == {
            "subject": pkg1["name"],
            "object": pkg2["name"],
            "type": "depends_on",
            "comment": "initial",
        }

        listed_from_pkg1 = helpers.call_action(
            "package_relationships_list", id=pkg1["name"]
        )
        assert listed_from_pkg1 == [created]

        listed_from_pkg2 = helpers.call_action(
            "package_relationships_list", id=pkg2["name"]
        )
        assert listed_from_pkg2 == [
            {
                "subject": pkg2["name"],
                "object": pkg1["name"],
                "type": "dependency_of",
                "comment": "initial",
            }
        ]

        listed_filtered = helpers.call_action(
            "package_relationships_list",
            id=pkg1["name"],
            id2=pkg2["name"],
            rel="depends_on",
        )
        assert listed_filtered == [created]

        updated = helpers.call_action(
            "package_relationship_update",
            subject=pkg1["name"],
            object=pkg2["name"],
            type="depends_on",
            comment="updated comment",
        )
        assert updated["comment"] == "updated comment"

        # Duplicate relationship creation is rejected (forward and reverse)
        with pytest.raises(tk.ValidationError):
            helpers.call_action(
                "package_relationship_create",
                subject=pkg1["name"],
                object=pkg2["name"],
                type="depends_on",
                comment="duplicate",
            )
        with pytest.raises(tk.ValidationError):
            helpers.call_action(
                "package_relationship_create",
                subject=pkg2["name"],
                object=pkg1["name"],
                type="dependency_of",
                comment="reverse duplicate",
            )

        helpers.call_action(
            "package_relationship_delete",
            subject=pkg1["name"],
            object=pkg2["name"],
            type="depends_on",
        )

        # Hard-deleted from database
        assert model.Session.query(PackageRelationship).all() == []
        assert helpers.call_action("package_relationships_list", id=pkg1["name"]) == []

    def test_invalid_type_raises_validation_error(
        self, package_factory: types.TestFactory
    ):
        pkg1 = package_factory()
        pkg2 = package_factory()
        with pytest.raises(tk.ValidationError):
            helpers.call_action(
                "package_relationship_create",
                subject=pkg1["name"],
                object=pkg2["name"],
                type="not_a_type",
            )
        with pytest.raises(tk.ValidationError):
            helpers.call_action(
                "package_relationships_list",
                id=pkg1["name"],
                id2=pkg2["name"],
                rel="not_a_type",
            )
        with pytest.raises(tk.ValidationError):
            helpers.call_action(
                "package_relationship_update",
                subject=pkg1["name"],
                object=pkg2["name"],
                type="not_a_type",
                comment="x",
            )
        with pytest.raises(tk.ValidationError):
            helpers.call_action(
                "package_relationship_delete",
                subject=pkg1["name"],
                object=pkg2["name"],
                type="not_a_type",
            )

    def test_self_relationship_rejected(self, package: dict[str, Any]):
        with pytest.raises(tk.ValidationError):
            helpers.call_action(
                "package_relationship_create",
                subject=package["name"],
                object=package["name"],
                type="depends_on",
            )
        with pytest.raises(tk.ValidationError):
            helpers.call_action(
                "package_relationship_create",
                subject=package["id"],
                object=package["name"],
                type="child_of",
            )

    def test_missing_package_raises_not_found(self, package: dict[str, Any]):
        with pytest.raises(tk.ObjectNotFound):
            helpers.call_action(
                "package_relationship_create",
                subject=package["name"],
                object="does-not-exist",
                type="child_of",
            )
        with pytest.raises(tk.ObjectNotFound):
            helpers.call_action(
                "package_relationships_list",
                id="does-not-exist",
            )

    def test_list_missing_rel_raises_not_found(
        self, package_factory: types.TestFactory
    ):
        pkg1 = package_factory()
        pkg2 = package_factory()
        with pytest.raises(tk.ObjectNotFound):
            helpers.call_action(
                "package_relationships_list",
                id=pkg1["name"],
                id2=pkg2["name"],
                rel="child_of",
            )

    def test_purged_dataset_removed_from_relationships(
        self, package_factory: types.TestFactory
    ):
        child = package_factory()
        parent = package_factory()
        grandparent = package_factory()

        helpers.call_action(
            "package_relationship_create",
            subject=child["id"],
            type="child_of",
            object=parent["id"],
        )

        helpers.call_action(
            "package_relationship_create",
            subject=parent["id"],
            type="child_of",
            object=grandparent["id"],
        )

        assert len(model.Session.query(PackageRelationship).all()) == 2

        helpers.call_action(
            "dataset_purge", context={"ignore_auth": True}, id=parent["name"]
        )

        assert model.Session.query(PackageRelationship).all() == []

    def test_package_show_includes_relationships(
        self, package_factory: types.TestFactory
    ):
        child = package_factory()
        parent = package_factory()

        helpers.call_action(
            "package_relationship_create",
            subject=child["id"],
            type="child_of",
            object=parent["id"],
            comment="note",
        )

        child_show = helpers.call_action("package_show", id=child["id"])
        assert len(child_show["relationships_as_subject"]) == 1
        assert child_show["relationships_as_subject"][0]["type"] == "child_of"
        assert (
            child_show["relationships_as_subject"][0]["object_package_id"]
            == parent["id"]
        )
        assert child_show["relationships_as_object"] == []

        parent_show = helpers.call_action("package_show", id=parent["id"])
        assert parent_show["relationships_as_subject"] == []
        assert len(parent_show["relationships_as_object"]) == 1
        assert parent_show["relationships_as_object"][0]["type"] == "child_of"
        assert (
            parent_show["relationships_as_object"][0]["subject_package_id"]
            == child["id"]
        )

    def test_package_create_and_update_ignore_relationships(
        self, package: dict[str, Any]
    ):

        created = helpers.call_action(
            "package_create",
            name="pkg-ignore-rel",
            relationships_as_subject=[
                {
                    "object_package_id": package["id"],
                    "type": "depends_on",
                    "comment": "ignored",
                }
            ],
        )
        assert created["relationships_as_subject"] == []

        helpers.call_action(
            "package_relationship_create",
            subject=created["id"],
            object=package["id"],
            type="depends_on",
        )

        # Updating the package does not overwrite or remove existing relationships
        updated = helpers.call_action(
            "package_update",
            id=created["id"],
            name=created["name"],
            title="New Title",
            relationships_as_subject=[],
        )
        assert updated["title"] == "New Title"
        assert len(updated["relationships_as_subject"]) == 1
        assert (
            updated["relationships_as_subject"][0]["object_package_id"] == package["id"]
        )

    @pytest.mark.usefixtures("clean_index")
    def test_package_search_indexes_relationships_automatically(
        self, package_factory: types.TestFactory
    ):
        child = package_factory()
        parent = package_factory()

        helpers.call_action(
            "package_relationship_create",
            subject=child["id"],
            type="child_of",
            object=parent["id"],
            comment="initial",
        )

        children_res = helpers.call_action(
            "package_search", fq=f"child_of:{parent['name']}"
        )
        assert [r["id"] for r in children_res["results"]] == [child["id"]]
        assert (
            children_res["results"][0]["relationships_as_subject"][0]["comment"]
            == "initial"
        )

        parents_res = helpers.call_action(
            "package_search", fq=f"parent_of:{child['name']}"
        )
        assert [r["id"] for r in parents_res["results"]] == [parent["id"]]
        assert len(parents_res["results"][0]["relationships_as_object"]) == 1

        helpers.call_action(
            "package_relationship_update",
            subject=child["id"],
            type="child_of",
            object=parent["id"],
            comment="updated",
        )
        children_res = helpers.call_action(
            "package_search", fq=f"child_of:{parent['name']}"
        )
        assert (
            children_res["results"][0]["relationships_as_subject"][0]["comment"]
            == "updated"
        )

        helpers.call_action(
            "package_relationship_delete",
            subject=child["id"],
            type="child_of",
            object=parent["id"],
        )

        assert (
            helpers.call_action("package_search", fq=f"child_of:{parent['name']}")[
                "results"
            ]
            == []
        )
        assert (
            helpers.call_action("package_search", fq=f"parent_of:{child['name']}")[
                "results"
            ]
            == []
        )

    @pytest.mark.usefixtures("clean_index")
    def test_dataset_purge_reindexes_related_datasets(
        self, package_factory: types.TestFactory
    ):
        child = package_factory()
        parent = package_factory()

        helpers.call_action(
            "package_relationship_create",
            subject=child["id"],
            type="child_of",
            object=parent["id"],
        )
        assert (
            len(
                helpers.call_action("package_search", fq=f"child_of:{parent['name']}")[
                    "results"
                ]
            )
            == 1
        )

        helpers.call_action(
            "dataset_purge", context={"ignore_auth": True}, id=parent["id"]
        )

        assert (
            helpers.call_action("package_search", fq=f"child_of:{parent['name']}")[
                "results"
            ]
            == []
        )

    @pytest.mark.usefixtures("clean_index")
    def test_cached_show_and_search_avoid_relationship_queries(
        self, package_factory: types.TestFactory
    ):
        parent = package_factory()
        child1 = package_factory()
        child2 = package_factory()

        helpers.call_action(
            "package_relationship_create",
            subject=child1["id"],
            type="child_of",
            object=parent["id"],
        )
        helpers.call_action(
            "package_relationship_create",
            subject=child2["id"],
            type="child_of",
            object=parent["id"],
        )

        rel_queries: list[str] = []

        def before_cursor_execute(
            conn, cursor, statement, parameters, context, executemany
        ):
            if "package_relationship" in statement:
                rel_queries.append(statement)

        engine = model.meta.engine
        sa.event.listen(engine, "before_cursor_execute", before_cursor_execute)
        try:
            uncached = helpers.call_action(
                "package_show", context={"use_cache": False}, id=parent["id"]
            )
            assert len(uncached["relationships_as_object"]) == 2
            assert len(rel_queries) == 1

            rel_queries.clear()
            cached = helpers.call_action("package_show", id=parent["id"])
            assert len(cached["relationships_as_object"]) == 2
            assert len(rel_queries) == 0

            rel_queries.clear()
            res = helpers.call_action("package_search", q="*:*")
            assert len(res["results"]) == 3
            parent_res = next(r for r in res["results"] if r["id"] == parent["id"])
            assert len(parent_res["relationships_as_object"]) == 2
            assert len(rel_queries) == 0
        finally:
            sa.event.remove(engine, "before_cursor_execute", before_cursor_execute)
