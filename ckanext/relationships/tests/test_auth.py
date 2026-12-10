from __future__ import annotations

import pytest
from typing import Any

import ckan.plugins.toolkit as tk
from ckan import types
from ckan.tests import helpers


@pytest.mark.ckan_config("ckan.plugins", "relationships")
@pytest.mark.usefixtures("clean_db", "with_plugins")
class TestPackageRelationshipAuth:
    def test_list_allowed_for_public_datasets(self, package_factory: types.TestFactory):
        pkg1, pkg2 = package_factory.create_batch(2)

        assert helpers.call_auth(
            "package_relationships_list",
            context={"user": ""},
            id=pkg1["id"],
            id2=pkg2["id"],
        )

    def test_list_denied_for_private_dataset(
        self, organization: dict[str, Any], package_factory: types.TestFactory
    ):
        pkg1 = package_factory(owner_org=organization["id"], private=True)
        pkg2 = package_factory()

        with pytest.raises(tk.NotAuthorized):
            helpers.call_auth(
                "package_relationships_list",
                context={"user": ""},
                id=pkg1["id"],
                id2=pkg2["id"],
            )

    def test_create_update_delete_requires_edit_on_both_packages(
        self,
        package_factory: types.TestFactory,
        user_factory: types.TestFactory,
        organization_factory: types.TestFactory,
    ):
        editor = user_factory()
        outsider = user_factory()
        org1 = organization_factory(
            users=[{"name": editor["name"], "capacity": "editor"}]
        )
        org2 = organization_factory()
        pkg1 = package_factory(owner_org=org1["id"])
        pkg2 = package_factory(owner_org=org2["id"])

        with pytest.raises(tk.NotAuthorized):
            helpers.call_auth(
                "package_relationship_create",
                context={"user": editor["name"]},
                subject=pkg1["id"],
                object=pkg2["id"],
                type="child_of",
            )

        with pytest.raises(tk.NotAuthorized):
            helpers.call_auth(
                "package_relationship_update",
                context={"user": outsider["name"]},
                subject=pkg1["id"],
                object=pkg2["id"],
                type="child_of",
            )

        pkg3 = package_factory(owner_org=org1["id"])
        assert helpers.call_auth(
            "package_relationship_create",
            context={"user": editor["name"]},
            subject=pkg1["id"],
            object=pkg3["id"],
            type="child_of",
        )
        assert helpers.call_auth(
            "package_relationship_update",
            context={"user": editor["name"]},
            subject=pkg1["id"],
            object=pkg3["id"],
            type="child_of",
        )

        # Create the relationship so delete auth can check it
        helpers.call_action(
            "package_relationship_create",
            context={"user": editor["name"]},
            subject=pkg1["id"],
            object=pkg3["id"],
            type="child_of",
        )
        with pytest.raises(tk.NotAuthorized):
            helpers.call_action(
                "package_relationship_delete",
                context={"user": outsider["name"], "ignore_auth": False},
                subject=pkg1["id"],
                object=pkg3["id"],
                type="child_of",
            )
