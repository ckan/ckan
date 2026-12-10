# encoding: utf-8

import pytest
import sqlalchemy as sa

import ckan.model as model
import ckan.tests.factories as factories

ResourceView = model.ResourceView


@pytest.mark.ckan_config("ckan.plugins", "image_view webpage_view")
@pytest.mark.usefixtures("with_plugins")
class TestResourceView(object):
    def test_resource_view_get(self):
        resource_view_id = factories.ResourceView()["id"]
        resource_view = ResourceView.get(resource_view_id)

        assert resource_view is not None

    @pytest.mark.usefixtures("clean_db")
    def test_get_count_view_type(self):
        factories.ResourceView(view_type="image_view")
        factories.ResourceView(view_type="webpage_view")

        result = ResourceView.get_count_not_in_view_types(["image_view"])

        assert result == [("webpage_view", 1)]

    @pytest.mark.usefixtures("clean_db")
    def test_delete_view_type(self):
        factories.ResourceView(view_type="image_view")
        factories.ResourceView(view_type="webpage_view")

        ResourceView.delete_not_in_view_types(["image_view"])

        result = ResourceView.get_count_not_in_view_types(["image_view"])
        assert result == []

    @pytest.mark.usefixtures("clean_db")
    def test_delete_view_type_doesnt_commit(self):
        factories.ResourceView(view_type="image_view")
        factories.ResourceView(view_type="webpage_view")

        ResourceView.delete_not_in_view_types(["image_view"])
        model.Session.rollback()

        result = ResourceView.get_count_not_in_view_types(["image_view"])
        assert result == [("webpage_view", 1)]

    def test_purging_resource_removes_its_resource_views(self):
        resource_view_dict = factories.ResourceView()
        resource = model.Resource.get(resource_view_dict["resource_id"])

        resource.purge()
        model.repo.commit_and_remove()

        assert ResourceView.get(resource_view_dict["id"]) is None

    def test_config_none_stores_sql_null(self):
        view_dict = factories.ResourceView()
        view = ResourceView.get(view_dict["id"])
        view.config = None
        model.repo.commit_and_remove()

        is_null = model.Session.execute(
            sa.text("SELECT config IS NULL FROM resource_view WHERE id = :id"),
            {"id": view_dict["id"]},
        ).scalar()
        assert is_null is True
        assert ResourceView.get(view_dict["id"]).config is None

    @pytest.mark.parametrize(
        "invalid_json", ["[1, 2]", '"text"', "42", "true", "null"]
    )
    def test_config_rejects_non_object(self, invalid_json):
        view_dict = factories.ResourceView()
        with pytest.raises(sa.exc.IntegrityError):
            model.Session.execute(
                sa.text(
                    "UPDATE resource_view SET config = CAST(:val AS jsonb)"
                    " WHERE id = :id"
                ),
                {"val": invalid_json, "id": view_dict["id"]},
            )
            model.Session.commit()
        model.Session.rollback()

    def test_config_in_place_mutation(self):
        view_dict = factories.ResourceView()
        view = ResourceView.get(view_dict["id"])
        view.config["nested"] = {"items": [1, "x"]}
        model.repo.commit_and_remove()

        view = ResourceView.get(view_dict["id"])
        assert view.config["nested"] == {"items": [1, "x"]}
