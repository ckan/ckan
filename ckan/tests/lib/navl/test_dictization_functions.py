# encoding: utf-8

import pytest

from pprint import pformat
from ckan.lib.navl.dictization_functions import (
    validate,
    Invalid,
    check_dict,
    resolve_string_key,
    DataError,
    check_string_key,
    filter_glob_match,
    update_merge_dict,
    update_merge_string_key,
    flatten_dict,
    unflatten,
)

from ckan.lib.navl.validators import (
    empty,
    unicode_safe,
    not_empty,
    ignore_missing,
    default,
    convert_int,
    ignore,
)


class TestValidate(object):

    @pytest.mark.parametrize("value", (1, "aa", ["aa"], {"a": "b"}, [{"a": "b"}]))
    def test_validate_ignores_non_schema_fields(self, value):

        schema = {
            "my_field": [ignore_missing],
            "__extras": [ignore],
            "__junk": [empty],
        }

        data_dict = {
            "my_field": "some value",
            "some_other_field": value

        }

        data, errors = validate(data_dict, schema, {})
        assert data == {"my_field": "some value"}
        assert not errors

    def test_validate_passes_a_copy_of_the_context_to_validators(self):

        # We need to pass some keys on the context, otherwise validate
        # will do context = context || {}, which creates a new one, defeating
        # the purpose of this test
        context = {"foo": "bar"}

        def my_validator(key, data, errors, context_in_validator):

            assert not id(context) == id(context_in_validator)

        data_dict = {"my_field": "test"}

        schema = {"my_field": [my_validator]}

        data, errors = validate(data_dict, schema, context)

    def test_validate_adds_schema_keys_to_context(self):
        def my_validator(key, data, errors, context):

            assert "schema_keys" in context

            assert context["schema_keys"] == ["my_field"]

        data_dict = {"my_field": "test"}

        schema = {"my_field": [my_validator]}

        context = {}

        data, errors = validate(data_dict, schema, context)


class TestDictizationError(object):
    def test_str_error(self):
        err_obj = Invalid("Some ascii error")
        assert str(err_obj) == "Invalid: 'Some ascii error'"

    def test_repr_error(self):
        err_obj = Invalid("Some ascii error")
        assert repr(err_obj) == "<Invalid 'Some ascii error'>"

    # Error msgs should be ascii, but let's just see what happens for unicode

    def test_str_blank(self):
        err_obj = Invalid("")
        assert str(err_obj) == "Invalid"


class TestCheckDict(object):
    def test_exact(self):
        assert (
            check_dict(
                {"a": [{"b": "c"}], "d": "e"}, {"a": [{"b": "c"}], "d": "e"}
            )
            == []
        )

    def test_child(self):
        assert (
            check_dict({"a": [{"b": "c"}], "d": "e"}, {"a": [{"b": "c"}]})
            == []
        )

    def test_parent(self):
        assert check_dict({"a": [{"b": "c"}], "d": "e"}, {"d": "e"}) == []

    def test_all_wrong(self):
        assert (
            check_dict(
                {"a": [{"b": "c"}], "d": "e"},
                {"q": [{"b": "c"}], "a": [{"z": "x"}], "r": "e"},
            )
            == [("a", 0, "z"), ("q",), ("r",)]
        )

    def test_list_expected(self):
        assert check_dict(
            {"a": [{"b": []}], "d": "e"}, {"a": [{"b": {}}]}
        ) == [("a", 0, "b")]

    def test_dict_expected(self):
        assert check_dict({"a": [{"b": []}], "d": "e"}, {"a": [["b"]]}) == [
            ("a", 0)
        ]


class TestResolveStringKey(object):
    def test_dict_value(self):
        assert resolve_string_key(
            {"a": [{"b": "c"}], "d": "e"}, "a__0__b"
        ) == ("c", ("a", 0, "b"))

    def test_list_value(self):
        assert resolve_string_key({"a": [{"b": "c"}], "d": "e"}, "a__0") == (
            {"b": "c"},
            ("a", 0),
        )

    def test_bad_dict_value(self):
        with pytest.raises(DataError) as de:
            resolve_string_key({"a": [{"b": "c"}], "d": "e"}, "a__0__c")
        assert de.value.error == "Unmatched key a__0__c"

    def test_bad_list_value(self):
        with pytest.raises(DataError) as de:
            resolve_string_key({"a": [{"b": "c"}], "d": "e"}, "a__1__c")
        assert de.value.error == "Unmatched key a__1"

    def test_partial_id_key(self):
        assert resolve_string_key(
            {"a": [{"id": "deadbeef", "d": "e"}]}, "a__deadb__d"
        ) == ("e", ("a", 0, "d"))

    def test_invalid_partial_id_key(self):
        with pytest.raises(DataError) as de:
            resolve_string_key(
                {"a": [{"id": "deadbeef", "d": "e"}]}, "a__dead__d"
            )
        assert de.value.error == "Unmatched key a__dead"


class TestCheckStringKey(object):
    def test_list_child(self):
        assert (
            check_string_key({"a": [{"b": "c"}], "d": "e"}, "a", [{"b": "c"}])
            == []
        )

    def test_string_child(self):
        assert check_string_key({"a": [{"b": "c"}], "d": "e"}, "d", "e") == []

    def test_all_wrong(self):
        assert check_string_key(
            {"t": {"a": [{"b": "c"}], "d": "e"}},
            "t",
            {"q": [{"b": "c"}], "a": [{"z": "x"}], "r": "e"},
        ) == [
            ("t", "a", 0, "z"),
            (
                "t",
                "q",
            ),
            (
                "t",
                "r",
            ),
        ]

    def test_child(self):
        assert check_string_key(
            {"a": [{"b": "c"}], "d": "e"}, "a__0__b", "z"
        ) == [("a", 0, "b")]

    def test_list_expected(self):
        assert check_string_key(
            {"a": [{"b": []}], "d": "e"}, "a__0__b", {}
        ) == [("a", 0, "b")]

    def test_dict_expected(self):
        assert check_string_key(
            {"a": [{"b": []}], "d": "e"}, "a__0", ["b"]
        ) == [("a", 0)]


class TestFilterGlobMatch(object):
    def test_remove_leaves(self):
        data = {"q": [{"b": "c"}, {"z": "x"}], "r": "e"}
        filter_glob_match(data, ["q__0__b", "q__1__z", "r"])
        assert data == {"q": [{}, {}]}

    def test_remove_list_item(self):
        data = {"q": [{"b": "c"}, {"z": "x"}], "r": "e"}
        filter_glob_match(data, ["q__0"])
        assert data == {"q": [{"z": "x"}], "r": "e"}

    def test_protect_list_item(self):
        data = {"q": [{"b": "c"}, {"z": "x"}], "r": "e"}
        filter_glob_match(data, ["+q__1", "q__*"])
        assert data == {"q": [{"z": "x"}], "r": "e"}

    def test_protect_dict_key(self):
        data = {"q": [{"b": "c"}, {"z": "x"}], "r": "e"}
        filter_glob_match(data, ["+q", "*"])
        assert data == {"q": [{"b": "c"}, {"z": "x"}]}

    def test_del_protect_del_dict(self):
        data = {"q": "b", "c": "z", "r": "e"}
        filter_glob_match(data, ["q", "+*", "r"])
        assert data == {"c": "z", "r": "e"}

    def test_del_protect_del_list(self):
        data = [{"id": "hello"}, {"id": "world"}, {"id": "people"}]
        filter_glob_match(data, ["world", "+*", "hello"])
        assert data == [{"id": "hello"}, {"id": "people"}]


class TestMergeDict(object):
    def test_deep(self):
        data = {"a": [{"b": "c"}], "d": "e"}
        update_merge_dict(
            data, {"q": [{"b": "c"}], "a": [{"z": "x"}], "r": "e"}
        )
        assert data == {
            "q": [{"b": "c"}],
            "a": [{"b": "c", "z": "x"}],
            "r": "e",
            "d": "e",
        }

    def test_replace_child(self):
        data = {"a": [{"b": "c"}], "d": "e"}
        update_merge_dict(data, {"a": [{"b": "z"}]})
        assert data == {"a": [{"b": "z"}], "d": "e"}

    def test_replace_parent(self):
        data = {"a": [{"b": "c"}], "d": "e"}
        update_merge_dict(data, {"d": "d"})
        assert data == {"a": [{"b": "c"}], "d": "d"}

    def test_simple_list(self):
        data = {"a": ["q", "w", "e", "r", "t"]}
        update_merge_dict(data, {"a": ["z", "x", "c"]})
        assert data == {"a": ["z", "x", "c", "r", "t"]}

    def test_list_expected(self):
        data = {"a": [{"b": []}], "d": "e"}
        with pytest.raises(DataError) as de:
            update_merge_dict(data, {"a": [{"b": {}}]})
        assert de.value.error == "Expected list for a__0__b"

    def test_dict_expected(self):
        data = {"a": [{"b": []}], "d": "e"}
        with pytest.raises(DataError) as de:
            update_merge_dict(data, {"a": [["b"]]})
        assert de.value.error == "Expected dict for a__0"


class TestMergeStringKey(object):
    def test_replace_child(self):
        data = {"a": [{"b": "c"}], "d": "e"}
        update_merge_string_key(data, "a__0__b", "z")
        assert data == {"a": [{"b": "z"}], "d": "e"}

    def test_replace_parent(self):
        data = {"a": [{"b": "c"}], "d": "e"}
        update_merge_string_key(data, "d", "d")
        assert data == {"a": [{"b": "c"}], "d": "d"}

    def test_simple_list(self):
        data = {"a": ["q", "w", "e", "r", "t"]}
        update_merge_string_key(data, "a__0", "z")
        assert data == {"a": ["z", "w", "e", "r", "t"]}

    def test_list_expected(self):
        data = {"a": [{"b": []}], "d": "e"}
        with pytest.raises(DataError) as de:
            update_merge_string_key(data, "a__0__b", {})
        assert de.value.error == "Expected list for a__0__b"

    def test_dict_expected(self):
        data = {"a": [{"b": []}], "d": "e"}
        with pytest.raises(DataError) as de:
            update_merge_string_key(data, "a__0", ["b"])
        assert de.value.error == "Expected dict for a__0"


class TestDictization:
    def test_flatten(self):

        data = {
            "extras": [
                {"key": "genre", "value": u"horror"},
                {"key": "media", "value": u"dvd"},
            ],
            "license_id": u"gpl-3.0",
            "name": u"testpkg",
            "resources": [
                {
                    u"alt_url": u"alt_url",
                    u"description": u"Second file",
                    u"extras": {u"size": u"200"},
                    u"format": u"xml",
                    u"hash": u"def123",
                    u"url": u"http://blah.com/file2.xml",
                },
                {
                    u"alt_url": u"alt_url",
                    u"description": u"Main file",
                    u"extras": {u"size": u"200"},
                    u"format": u"xml",
                    u"hash": u"abc123",
                    u"url": u"http://blah.com/file.xml",
                },
            ],
            "tags": [{"name": u"russion"}, {"name": u"novel"}],
            "title": u"Some Title",
            "url": u"http://blahblahblah.mydomain",
        }

        assert flatten_dict(data) == {
            ("extras", 0, "key"): "genre",
            ("extras", 0, "value"): u"horror",
            ("extras", 1, "key"): "media",
            ("extras", 1, "value"): u"dvd",
            ("license_id",): u"gpl-3.0",
            ("name",): u"testpkg",
            ("resources", 0, u"alt_url"): u"alt_url",
            ("resources", 0, u"description"): u"Second file",
            ("resources", 0, u"extras"): {u"size": u"200"},
            ("resources", 0, u"format"): u"xml",
            ("resources", 0, u"hash"): u"def123",
            ("resources", 0, u"url"): u"http://blah.com/file2.xml",
            ("resources", 1, u"alt_url"): u"alt_url",
            ("resources", 1, u"description"): u"Main file",
            ("resources", 1, u"extras"): {u"size": u"200"},
            ("resources", 1, u"format"): u"xml",
            ("resources", 1, u"hash"): u"abc123",
            ("resources", 1, u"url"): u"http://blah.com/file.xml",
            ("tags", 0, "name"): u"russion",
            ("tags", 1, "name"): u"novel",
            ("title",): u"Some Title",
            ("url",): u"http://blahblahblah.mydomain",
        }, pformat(flatten_dict(data))

        assert data == unflatten(flatten_dict(data))

    def test_flatten_deeper(self):
        data = {
            u"resources": [
                {
                    u"subfields": [
                        {
                            u"test": u"hello",
                        },
                    ],
                },
            ],
        }

        assert flatten_dict(data) == {
            ("resources", 0, u"subfields", 0, u"test"): u"hello",
        }, pformat(flatten_dict(data))

        assert data == unflatten(flatten_dict(data)), pformat(
            unflatten(flatten_dict(data))
        )

    def test_unflatten_regression(self):
        fdata = {
            (u"items", 0, u"name"): u"first",
            (u"items", 0, u"value"): u"v1",
            (u"items", 3, u"name"): u"second",
            (u"items", 3, u"value"): u"v2",
        }
        expected = {
            u"items": [
                {u"name": u"first", u"value": u"v1"},
                {u"name": u"second", u"value": u"v2"},
            ],
        }
        assert unflatten(fdata) == expected, pformat(unflatten(fdata))

    def test_simple(self):
        schema = {
            "name": [not_empty],
            "age": [ignore_missing, convert_int],
            "gender": [default("female")],
        }

        data = {"name": "fred", "age": "32"}

        converted_data, errors = validate(data, schema)

        assert not errors
        assert converted_data == {
            "gender": "female",
            "age": 32,
            "name": "fred",
        }, converted_data

        data = {"name": "", "age": "dsa32", "extra": "extra"}

        converted_data, errors = validate(data, schema)

        assert errors == {
            "age": [u"Please enter an integer value"],
            "name": [u"Missing value"],
        }, errors

        assert converted_data == {
            "gender": "female",
            "age": "dsa32",
            "name": "",
            "__extras": {"extra": "extra"},
        }

        data = {
            "name": "fred",
            "numbers": [
                {"number": "13221312"},
                {"number": "432423432", "code": "+44"},
            ],
        }

        schema = {
            "name": [not_empty],
            "numbers": {
                "number": [convert_int],
                "code": [not_empty],
                "__extras": [ignore],
            },
        }

        converted_data, errors = validate(data, schema)

        assert errors == {"numbers": [{"code": [u"Missing value"]}, {}]}

    def test_error_list_position(self):
        data = {
            "name": "fred",
            "cats": [{"name": "rita"}, {"name": "otis"}],
            "numbers": [
                {"number": "432423432", "code": "+44"},
                {"number": "13221312"},
                {"number": "432423432", "code": "+44"},
                {"number": "13221312"},
                {"number": "432423432", "code": "+44"},
            ],
        }

        schema = {
            "name": [not_empty],
            "cats": {
                "name": [not_empty],
            },
            "numbers": {
                "number": [convert_int],
                "code": [not_empty],
                "__extras": [ignore],
            },
        }

        converted_data, errors = validate(data, schema)

        assert errors == {
            "numbers": [
                {},
                {"code": [u"Missing value"]},
                {},
                {"code": [u"Missing value"]},
                {},
            ]
        }

    def test_simple_converter_types(self):
        schema = {
            "name": [not_empty, unicode_safe],
            "age": [ignore_missing, convert_int],
            "gender": [default("female")],
        }

        data = {"name": "fred", "age": "32"}

        converted_data, errors = validate(data, schema)
        assert not errors
        assert converted_data == {
            "gender": "female",
            "age": 32,
            "name": u"fred",
        }, converted_data

        assert isinstance(converted_data["name"], str)
        assert isinstance(converted_data["gender"], str)
