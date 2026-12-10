from __future__ import annotations

import pytest

from ckan import model, types

from ckanext.relationships.model import PackageRelationship


@pytest.mark.ckan_config("ckan.plugins", "relationships")
@pytest.mark.usefixtures("clean_db", "with_plugins")
class TestPackageRelationshipModel:
    def test_types_mapping(self):
        assert PackageRelationship.get_forward_types() == [
            "depends_on",
            "derives_from",
            "links_to",
            "child_of",
        ]
        assert PackageRelationship.get_reverse_types() == [
            "dependency_of",
            "has_derivation",
            "linked_from",
            "parent_of",
        ]
        assert len(PackageRelationship.get_all_types()) == 8
        assert PackageRelationship.forward_to_reverse_type("child_of") == "parent_of"
        assert PackageRelationship.reverse_to_forward_type("parent_of") == "child_of"
        assert PackageRelationship.reverse_type("child_of") == "parent_of"
        assert PackageRelationship.reverse_type("parent_of") == "child_of"

    def test_add_forward_and_reverse_relationship(
        self, package_factory: types.TestFactory
    ):
        child = package_factory.model()
        parent = package_factory.model()

        rel = PackageRelationship.add_relationship(
            parent, "parent_of", child, comment="parent link"
        )
        model.Session.commit()

        assert rel.subject == child
        assert rel.object == parent
        assert rel.type == "child_of"
        assert rel.comment == "parent link"

        assert rel.as_dict(child, ref_package_by="name") == {
            "subject": child.name,
            "type": "child_of",
            "object": parent.name,
            "comment": "parent link",
        }
        assert rel.as_dict(parent, ref_package_by="name") == {
            "subject": parent.name,
            "type": "parent_of",
            "object": child.name,
            "comment": "parent link",
        }

    def test_add_invalid_type_raises(self, package_factory: types.TestFactory):
        pkg1 = package_factory.model()
        pkg2 = package_factory.model()
        with pytest.raises(KeyError):
            PackageRelationship.add_relationship(pkg1, "invalid_type", pkg2)

    def test_self_relationship_raises(self, package_factory: types.TestFactory):
        pkg = package_factory.model()
        with pytest.raises(ValueError):
            PackageRelationship.add_relationship(pkg, "depends_on", pkg)

    def test_duplicate_relationship_raises(self, package_factory: types.TestFactory):
        child = package_factory.model()
        parent = package_factory.model()

        comment = "new comment"
        rel = PackageRelationship.add_relationship(child, "child_of", parent)
        model.Session.commit()
        assert rel.comment == ""

        PackageRelationship.add_relationship(child, "child_of", parent, comment=comment)
        assert rel.comment == comment

    def test_hard_delete_relationship(self, package_factory: types.TestFactory):
        pkg1 = package_factory.model()
        pkg2 = package_factory.model()

        rel = PackageRelationship.add_relationship(
            pkg1, "depends_on", pkg2, comment="v1"
        )
        model.Session.commit()

        model.Session.delete(rel)
        model.Session.commit()
        assert model.Session.query(PackageRelationship).all() == []

    def test_get_relationships_printable_includes_siblings(
        self, package_factory: types.TestFactory
    ):
        parent = package_factory.model()
        child1 = package_factory.model()
        child2 = package_factory.model()

        PackageRelationship.add_relationship(child1, "child_of", parent)
        PackageRelationship.add_relationship(child2, "child_of", parent)
        model.Session.commit()

        printable = PackageRelationship.get_relationships_printable(child1)
        related_pkgs = [p for p, _t, _c in printable]
        assert parent in related_pkgs
        assert child2 in related_pkgs
