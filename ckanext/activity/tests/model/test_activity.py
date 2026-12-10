# -*- coding: utf-8 -*-

import copy
import pytest
import sqlalchemy as sa

import ckan.model as model
import ckan.plugins.toolkit as tk
from ckan.tests.helpers import call_action
from ckanext.activity.model import (
    activity_dict_save,
    activity as activity_model,
    Activity,
)


@pytest.mark.ckan_config("ckan.plugins", "activity")
@pytest.mark.usefixtures("with_plugins", "clean_db")
class TestActivity(object):
    def test_include_data(self, package, user, activity_factory):
        activity = activity_factory(
            user_id=user["id"],
            object_id=package["id"],
            activity_type="new package",
            data={"package": copy.deepcopy(package), "actor": "Mr Someone"},
        )
        activity_obj = Activity.get(activity["id"])
        context = {"model": model, "session": model.Session}
        dictized = activity_model.activity_dictize(activity_obj, context)
        assert dictized["user_id"] == user["id"]
        assert dictized["activity_type"] == "new package"
        assert dictized["data"]["package"]["title"] == package["title"]
        assert dictized["data"]["package"]["id"] == package["id"]
        assert dictized["data"]["actor"] == "Mr Someone"

    def test_activity_save(self, user):

        # Add a new Activity object to the database by passing a dict to
        # activity_dict_save()
        context = {"model": model, "session": model.Session}
        sent = {
            "user_id": user["id"],
            "object_id": user["id"],
            "activity_type": "changed user",
        }
        activity_dict_save(sent, context)
        model.Session.commit()

        # Retrieve the newest Activity object from the database, check that its
        # attributes match those of the dict we saved.
        got = call_action("user_activity_list", context, id=user["id"])[0]
        assert got["user_id"] == sent["user_id"]
        assert got["object_id"] == sent["object_id"]
        assert got["activity_type"] == sent["activity_type"]

        # The activity object should also have an ID and timestamp.
        assert got["id"]
        assert got["timestamp"]

    def test_data_none_stores_sql_null(self, user):
        activity = Activity(user["id"], user["id"], "changed user")
        activity.data = None  # type: ignore
        model.Session.add(activity)
        model.repo.commit_and_remove()

        is_null = model.Session.execute(
            sa.text("SELECT data IS NULL FROM activity WHERE id = :id"),
            {"id": activity.id},
        ).scalar()
        assert is_null is True
        assert Activity.get(activity.id).data is None

    @pytest.mark.parametrize("invalid_value", [[1, 2], "text", 42, True])
    def test_data_rejects_non_object(self, user, invalid_value):
        activity = Activity(user["id"], user["id"], "changed user")
        activity.data = invalid_value
        model.Session.add(activity)
        with pytest.raises(sa.exc.IntegrityError):
            model.Session.commit()
        model.Session.rollback()

    def test_data_rejects_json_null(self, user):
        activity = Activity(user["id"], user["id"], "changed user")
        model.Session.add(activity)
        model.Session.commit()
        with pytest.raises(sa.exc.IntegrityError):
            model.Session.execute(
                sa.text(
                    "UPDATE activity SET data = CAST('null' AS jsonb)"
                    " WHERE id = :id"
                ),
                {"id": activity.id},
            )
            model.Session.commit()
        model.Session.rollback()

    def test_activity_json_edge_cases(self, sysadmin, package):
        context = {"user": sysadmin["name"]}
        nested_data = {
            "package": {"id": package["id"], "tags": ["ü", "ñ"]},
            "meta": {"count": 3, "active": True, "empty": None},
        }
        created = call_action(
            "activity_create",
            context=context,
            user_id=sysadmin["id"],
            object_id=package["id"],
            activity_type="changed package",
            data=nested_data,
        )
        shown = call_action("activity_show", context=context, id=created["id"])
        assert shown["data"] == nested_data

        empty_act = call_action(
            "activity_create",
            context=context,
            user_id=sysadmin["id"],
            object_id=package["id"],
            activity_type="changed package",
        )
        assert empty_act["data"] == {}

    def test_activity_actions_with_sql_null_data(self, sysadmin, package):
        context = {"user": sysadmin["name"]}
        act1 = call_action(
            "activity_create",
            context=context,
            user_id=sysadmin["id"],
            object_id=package["id"],
            activity_type="changed package",
        )
        act2 = call_action(
            "activity_create",
            context=context,
            user_id=sysadmin["id"],
            object_id=package["id"],
            activity_type="changed package",
        )
        model.Session.execute(
            sa.text("UPDATE activity SET data = NULL WHERE id IN (:id1, :id2)"),
            {"id1": act1["id"], "id2": act2["id"]},
        )
        model.repo.commit_and_remove()

        shown = call_action("activity_show", context=context, id=act2["id"])
        assert shown["data"] == {}

        data = call_action("activity_data_show", context=context, id=act2["id"])
        assert data == {}

        with pytest.raises(tk.ObjectNotFound):
            call_action(
                "activity_data_show",
                context=context,
                id=act2["id"],
                object_type="package",
            )

        with pytest.raises(tk.ObjectNotFound):
            call_action(
                "activity_diff",
                context=context,
                id=act2["id"],
                object_type="package",
            )
