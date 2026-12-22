# encoding: utf-8

import pytest
import sqlalchemy as sa

import ckan.model as model
import ckan.tests.factories as factories

Resource = model.Resource


class TestResource(object):
    def test_edit_url(self):
        res_dict = factories.Resource(url="http://first")
        res = Resource.get(res_dict["id"])
        res.url = "http://second"
        model.repo.commit_and_remove()
        res = Resource.get(res_dict["id"])
        assert res.url == "http://second"

    def test_edit_extra(self):
        res_dict = factories.Resource(newfield="first")
        res = Resource.get(res_dict["id"])
        res.extras = {"newfield": "second"}
        model.repo.commit_and_remove()
        res = Resource.get(res_dict["id"])
        assert res.extras["newfield"] == "second"

    def test_resource_count(self):
        """Resource.count() should return a count of instances of Resource
        class"""
        initial = Resource.count()
        factories.Resource()
        factories.Resource()
        factories.Resource()
        assert Resource.count() == initial + 3

    def test_package_deletion_does_not_delete_resources(self):
        parent = factories.Dataset()
        initial = model.Resource.active().count()
        factories.Resource(package_id=parent["id"])
        factories.Resource(package_id=parent["id"])

        assert model.Resource.active().count() == initial + 2

        pkg = model.Package.get(parent["id"])
        pkg.delete()
        model.repo.commit_and_remove()

        assert model.Resource.active().count() == initial + 2

    def test_package_purge_deletes_resources(self):
        parent = factories.Dataset()
        initial = model.Resource.active().count()
        factories.Resource(package_id=parent["id"])
        factories.Resource(package_id=parent["id"])

        pkg = model.Package.get(parent["id"])
        pkg.purge()
        model.repo.commit_and_remove()

        assert model.Resource.active().count() == initial

    def test_extras_none_stores_sql_null(self):
        res_dict = factories.Resource(newfield="first")
        res = Resource.get(res_dict["id"])
        res.extras = None
        model.repo.commit_and_remove()

        is_null = model.Session.execute(
            sa.text("SELECT extras IS NULL FROM resource WHERE id = :id"),
            {"id": res_dict["id"]},
        ).scalar()
        assert is_null is True
        assert Resource.get(res_dict["id"]).extras is None

    @pytest.mark.parametrize(
        "invalid_json", ["[1, 2]", '"text"', "42", "true", "null"]
    )
    def test_extras_rejects_non_object(self, invalid_json):
        res_dict = factories.Resource()
        with pytest.raises(sa.exc.IntegrityError):
            model.Session.execute(
                sa.text(
                    "UPDATE resource SET extras = CAST(:val AS jsonb)"
                    " WHERE id = :id"
                ),
                {"val": invalid_json, "id": res_dict["id"]},
            )
            model.Session.commit()
        model.Session.rollback()

    def test_extras_in_place_mutation(self):
        res_dict = factories.Resource(existing="a")
        res = Resource.get(res_dict["id"])
        res.extras["added"] = {"nested": [1, True, None]}
        model.repo.commit_and_remove()

        res = Resource.get(res_dict["id"])
        assert res.extras == {"existing": "a", "added": {"nested": [1, True, None]}}
