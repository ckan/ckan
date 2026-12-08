# -*- coding: utf-8 -*-

from unittest import mock
import pytest
from ckan import logic, model
import ckan.lib.navl.dictization_functions as df

from ckan.types import Context
import ckan.tests.factories as factories


@pytest.mark.parametrize("row", [2, "2"])
def test_validation_error_summary_with_nested_errors(row):
    error = logic.ValidationError({
        "records": {row: ["first error", "second error"]},
        "other_field": ["other error"],
        "message": "message",
    })

    assert error.error_summary == {
        "Records": "first error",
        "Other field": "other error",
        "Message": "message",
    }


def test_validation_error_explicit_summary_with_nested_errors():
    error = logic.ValidationError(
        {"records": {1: ["error"]}}, error_summary={"Custom": "summary"}
    )

    assert error.error_summary == {"Custom": "summary"}


def test_model_name_to_class():
    assert logic.model_name_to_class(model, "package") == model.Package
    with pytest.raises(logic.ValidationError):
        logic.model_name_to_class(model, "inexistent_model_name")


def test_check_access_auth_user_obj_is_not_set():

    user_names = ("unknown_user", "", None)
    for user_name in user_names:
        context = {"user": user_name}

        result = logic.check_access("package_search", context)

        assert result
        assert context["__auth_user_obj_checked"]
        assert context["auth_user_obj"] is None


@pytest.mark.usefixtures("non_clean_db")
def test_check_access_auth_user_obj_is_set():
    user = factories.User()
    context = {"user": user["name"]}

    result = logic.check_access("package_create", context)

    assert result
    assert context["__auth_user_obj_checked"]
    assert context["auth_user_obj"].name == user["name"]


@mock.patch("ckan.authz.is_authorized")
def test_user_inside_context_of_check_access(is_authorized: mock.Mock):
    logic.check_access("package_create", {})
    is_authorized.assert_called_once()
    context = is_authorized.call_args[0][1]
    assert context["user"] == ""

    is_authorized.reset_mock()

    logic.check_access("package_create", {"user": "test"})
    context = is_authorized.call_args[0][1]
    assert context["user"] == "test"


def test_get_action_optional_params():

    assert "ckan_version" in logic.get_action("status_show")()


def test_fresh_context():
    """ Test the fresh_context function.
        It should return a new context object only with
        'model', 'session', 'user', 'auth_user_obj', 'ignore_auth'
        values (if they exists)."""

    dirty_context: Context = {
        "user": "test",
        "ignore_auth": True,
        "to_be_cleaned": "test",
    }

    cleaned_context = logic.fresh_context(dirty_context)

    assert "to_be_cleaned" not in cleaned_context
    assert cleaned_context["user"] == "test"
    assert cleaned_context["ignore_auth"] is True
    assert "model" not in cleaned_context
    assert "session" not in cleaned_context
    assert "auth_user_obj" not in cleaned_context


def test_check_access_auth_user_for_different_objects():
    user1 = factories.User()
    user2 = factories.User()
    context = {"user": user1["name"]}

    organization1 = factories.Organization(user=user1)
    organization2 = factories.Organization(user=user2)

    datasets1 = [
        factories.Dataset(owner_org=organization1["id"], private=True)
        for _ in range(0, 1)
    ]
    datasets2 = [
        factories.Dataset(owner_org=organization2["id"], private=True)
        for _ in range(0, 1)
    ]
    dataset3 = datasets1 + datasets2

    with pytest.raises(logic.NotAuthorized):
        for dataset in dataset3:
            logic.check_access("package_show", context, {'id': dataset["id"]})


def test_tuplize_dict():

    data_dict = {
        "author": "Test Author",
        "extras__0__key": "extra1",
        "extras__0__value": "value1",
        "extras__1__key": "extra2",
        "extras__1__value": "value2",
        "extras__2__key": "extra3",
        "extras__2__value": "value3",
        "extras__3__key": "",
        "extras__3__value": "",
        "groups__0__id": "5a65eae8-ef2b-4a85-8022-d9e5a71ad074",
        "name": "test-title",
        "notes": "Test desc",
        "owner_org": "5a65eae8-ef2b-4a85-8022-d9e5a71ad074",
        "private": "True",
        "tag_string": "economy,climate",
        "title": "Test title",
    }

    expected = {
        ("author",): "Test Author",
        ("extras", 0, "key"): "extra1",
        ("extras", 0, "value"): "value1",
        ("extras", 1, "key"): "extra2",
        ("extras", 1, "value"): "value2",
        ("extras", 2, "key"): "extra3",
        ("extras", 2, "value"): "value3",
        ("extras", 3, "key"): "",
        ("extras", 3, "value"): "",
        ("groups", 0, "id"): "5a65eae8-ef2b-4a85-8022-d9e5a71ad074",
        ("name",): "test-title",
        ("notes",): "Test desc",
        ("owner_org",): "5a65eae8-ef2b-4a85-8022-d9e5a71ad074",
        ("private",): "True",
        ("tag_string",): "economy,climate",
        ("title",): "Test title",
    }

    assert logic.tuplize_dict(data_dict) == expected


def test_tuplize_dict_random_indexes():

    data_dict = {
        "extras__22__key": "extra2",
        "extras__22__value": "value2",
        "extras__1__key": "extra1",
        "extras__1__value": "value1",
        "extras__245566546__key": "extra3",
        "extras__245566546__value": "value3",
        "groups__13__id": "group2",
        "groups__1__id": "group1",
        "groups__13__nested__7__name": "latter",
        "groups__13__nested__2__name": "former",

    }

    expected = {
        ("extras", 0, "key"): "extra1",
        ("extras", 0, "value"): "value1",
        ("extras", 1, "key"): "extra2",
        ("extras", 1, "value"): "value2",
        ("extras", 2, "key"): "extra3",
        ("extras", 2, "value"): "value3",
        ("groups", 0, "id"): "group1",
        ("groups", 1, "id"): "group2",
        ("groups", 1, "nested", 0, "name"): "former",
        ("groups", 1, "nested", 1, "name"): "latter",
    }

    assert logic.tuplize_dict(data_dict) == expected


def test_tuplize_dict_wrong_index():

    with pytest.raises(df.DataError):
        data_dict = {
            "extras__2a__key": "extra",
        }
        logic.tuplize_dict(data_dict)
