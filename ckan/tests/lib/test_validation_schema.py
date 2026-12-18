from __future__ import annotations

from typing import Any

import pytest

import ckan.lib.navl.validators as nv
import ckan.logic as logic
import ckan.logic.validators as lv
import ckan.plugins as p
import ckan.plugins.toolkit as tk
from ckan.lib.validation import (
    FieldContext,
    FieldNode,
    ListNode,
    ObjectNode,
    SchemaAdapter,
    SchemaAdapterError,
    UnknownSchema,
    ValidationSchema,
    adapt_schema,
    get_schema,
    tree_validator,
)


def _strip(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def _no_admin(value: Any) -> Any:
    if value == "admin":
        raise tk.Invalid("Reserved value")
    return value


def _needs_context_prefix(value: Any, context: dict[str, Any]) -> Any:
    prefix = context.get("prefix", "")
    return f"{prefix}{value}"


class TestTreeIR:
    def test_direct_nested_object_and_scalar_list(self):
        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "title": FieldNode(required=True, core_validators=[_strip]),
                    "address": ObjectNode(
                        required=True,
                        fields={
                            "city": FieldNode(required=True),
                            "zip": FieldNode(
                                required=False, default="00000"
                            ),
                        },
                    ),
                    "tags": ListNode(
                        item=FieldNode(core_validators=[_strip]),
                        required=False,
                    ),
                }
            )
        )

        data, errors = schema.validate(
            {
                "title": "  Demo  ",
                "address": {"city": "Kyiv"},
                "tags": ["  open ", " data"],
            }
        )
        assert errors == {}
        assert data == {
            "title": "Demo",
            "address": {"city": "Kyiv", "zip": "00000"},
            "tags": ["open", "data"],
        }

    def test_nested_object_errors_and_nullable(self):
        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "address": ObjectNode(
                        nullable=True,
                        fields={"city": FieldNode(required=True)},
                    )
                }
            )
        )
        data, errors = schema.validate({"address": None})
        assert errors == {}
        assert data == {"address": None}

        _, errors = schema.validate({"address": {}})
        assert errors == {"address": {"city": ["Missing value"]}}

        _, errors = schema.validate({"address": "not-a-dict"})
        assert errors == {"address": ["Must be a dictionary"]}

    def test_scalar_and_nested_list_errors_preserve_positions(self):
        @tree_validator
        def flag_third_tag(fc: FieldContext):
            fc.add_error("Bad third tag", path=("tags", 2))
            return fc.value

        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "tags": ListNode(item=FieldNode(core_validators=["not_empty"])),
                    "matrix": ListNode(
                        item=ListNode(item=FieldNode(core_validators=["not_empty"]))
                    ),
                    "trigger": FieldNode(core_validators=[flag_third_tag]),
                }
            )
        )

        # Valid scalar & nested lists produce no errors
        data, errors = schema.validate(
            {"tags": ["a", "b"], "matrix": [["x"], ["y", "z"]]}
        )
        assert errors == {}
        assert data == {"tags": ["a", "b"], "matrix": [["x"], ["y", "z"]]}

        # Positional errors for scalar lists, nested lists, and merged cross-field error
        _, errors = schema.validate(
            {
                "tags": ["hehe", "", "hoho", ""],
                "matrix": [["ok"], ["", "ok"]],
                "trigger": "go",
            }
        )
        assert errors == {
            "tags": [[], ["Missing value"], ["Bad third tag"], ["Missing value"]],
            "matrix": [[], [["Missing value"], []]],
        }

    def test_partial_validation_skips_required_and_defaults(self):
        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "name": FieldNode(required=True),
                    "role": FieldNode(default="member"),
                    "email": FieldNode(core_validators=[_strip]),
                }
            )
        )

        data, errors = schema.validate({"email": " a@b.com "}, partial=True)
        assert errors == {}
        assert data == {"email": "a@b.com"}

    def test_unknown_policies(self):
        base = ValidationSchema(ObjectNode(fields={"a": FieldNode()}))

        data, errors = base.clone().set_unknown("ignore").validate({"a": 1, "b": 2})
        assert errors == {}
        assert data == {"a": 1}

        data, errors = base.clone().set_unknown("keep").validate({"a": 1, "b": 2})
        assert errors == {}
        assert data == {"a": 1, "b": 2}

        data, errors = base.clone().set_unknown("collect").validate({"a": 1, "b": 2})
        assert errors == {}
        assert data == {"a": 1, "__extras": {"b": 2}}

        _, errors = base.clone().set_unknown("forbid").validate({"a": 1, "b": 2})
        assert "b" in errors


class TestNavlAdapter:
    def test_classic_dict_and_nested_list_of_dicts_edge_case(self):
        raw = {
            "name": [nv.not_empty, nv.unicode_safe],
            "title": [nv.if_empty_same_as("name"), nv.unicode_safe],
            "count": [nv.ignore_missing, lv.int_validator],
            "state": [nv.ignore],
            "resources": {
                "url": [nv.not_empty, nv.unicode_safe],
                "size": [nv.ignore_missing, lv.int_validator],
            },
            "__extras": [nv.ignore],
        }
        schema = adapt_schema(raw)

        assert isinstance(schema.field("resources").node, ListNode)
        assert isinstance(schema.field("resources.*").node, ObjectNode)

        data, errors = schema.validate(
            {
                "name": "pkg-1",
                "count": "42",
                "state": "deleted",
                "extra_ignored": "bye",
                "resources": [
                    {"url": "https://example.org/a.csv", "size": "10"},
                    {"url": "https://example.org/b.csv"},
                ],
            }
        )
        assert errors == {}
        assert data == {
            "name": "pkg-1",
            "title": "pkg-1",
            "count": 42,
            "resources": [
                {"url": "https://example.org/a.csv", "size": 10},
                {"url": "https://example.org/b.csv"},
            ],
        }

    def test_navl_nested_list_errors_match_ckan_format(self):
        schema = adapt_schema(
            {
                "resources": {
                    "url": [nv.not_empty, nv.unicode_safe],
                }
            }
        )
        _, errors = schema.validate(
            {
                "resources": [
                    {"url": "https://ok.example"},
                    {"url": ""},
                ]
            }
        )
        assert errors == {"resources": [{}, {"url": ["Missing value"]}]}

    def test_navl_empty_list_preserved(self):
        schema = adapt_schema({"resources": {"url": [nv.not_empty]}})
        data, errors = schema.validate({"resources": []})
        assert errors == {}
        assert data == {"resources": []}

    def test_navl_keep_extras_and_string_validators(self):
        schema = adapt_schema(
            {
                "id": ["not_empty", "unicode_safe"],
                "__extras": ["keep_extras"],
            }
        )
        data, errors = schema.validate({"id": "1", "custom": "kept"})
        assert errors == {}
        assert data == {"id": "1", "custom": "kept"}

    def test_navl_empty_forbidden_field(self):
        schema = adapt_schema({"id": [nv.empty]})
        data, errors = schema.validate({})
        assert errors == {}
        assert data == {}

        _, errors = schema.validate({"id": "not-allowed"})
        assert "id" in errors


class TestTreeAwareValidators:
    def test_tree_validator_sibling_and_cross_field_error(self):
        @tree_validator(on_missing=True)
        def fallback_to_name(field: FieldContext) -> Any:
            if field.value is tk.missing or not field.value:
                return field.get_sibling("name")
            return field.value

        @tree_validator
        def check_private_requires_org(field: FieldContext) -> Any:
            if field.value and not field.get_sibling("owner_org", None):
                field.add_error("Private datasets require an organization")
            return field.value

        schema = adapt_schema(
            {
                "name": [nv.not_empty],
                "title": [fallback_to_name],
                "owner_org": [nv.ignore_missing],
                "private": [nv.ignore_missing, check_private_requires_org],
            }
        )

        data, errors = schema.validate({"name": "demo", "private": False})
        assert errors == {}
        assert data == {"name": "demo", "title": "demo", "private": False}

        _, errors = schema.validate({"name": "demo", "private": True})
        assert errors == {"private": ["Private datasets require an organization"]}

    def test_tree_validator_drop_and_root_path_lookup(self):
        @tree_validator
        def drop_blank(field: FieldContext) -> Any:
            if field.value == "":
                field.drop()
                return None
            return field.value

        @tree_validator
        def check_matches_root_name(field: FieldContext) -> Any:
            if field.value == field.get_path("name"):
                field.add_error("Resource name duplicates package name")
            return field.value

        schema = adapt_schema(
            {
                "name": [nv.not_empty],
                "notes": [nv.ignore_missing, drop_blank],
                "resources": {"name": [nv.not_empty, check_matches_root_name]},
            }
        )
        data, errors = schema.validate(
            {
                "name": "pkg",
                "notes": "",
                "resources": [{"name": "res-1"}],
            }
        )
        assert errors == {}
        assert data == {"name": "pkg", "resources": [{"name": "res-1"}]}

        _, errors = schema.validate({"name": "pkg", "resources": [{"name": "pkg"}]})
        assert errors == {
            "resources": [{"name": ["Resource name duplicates package name"]}]
        }

    def test_tree_validator_on_missing_respected_in_navl_schema(self):
        called: list[str] = []

        @tree_validator(on_missing=False)
        def skip_when_missing(field: FieldContext) -> Any:
            called.append("skip_when_missing")
            return f"seen:{field.value}"

        @tree_validator(on_missing=True)
        def populate_if_flag(field: FieldContext) -> Any:
            called.append("populate_if_flag")
            if field.context.get("populate"):
                return "filled"
            return None

        schema = adapt_schema(
            {
                "a": [skip_when_missing],
                "b": [populate_if_flag, skip_when_missing],
            }
        )

        data, errors = schema.validate({})
        assert errors == {}
        assert data == {}
        assert called == ["populate_if_flag"]

        called.clear()
        data, errors = schema.validate({"a": "ok"}, context={"populate": True})
        assert errors == {}
        assert data == {"a": "seen:ok", "b": "seen:filled"}
        assert called == ["skip_when_missing", "populate_if_flag", "skip_when_missing"]

    def test_on_missing_per_validator_with_before_and_after_hooks(self):
        @tree_validator(on_missing=True)
        def fallback_email(field: FieldContext) -> Any:
            if field.value is tk.missing:
                return "default@example.org"
            return field.value

        schema = adapt_schema(
            {
                "name": [nv.not_empty, nv.unicode_safe],
                "title": [nv.if_empty_same_as("name"), nv.unicode_safe],
                "email": [nv.ignore_missing, nv.unicode_safe],
            }
        )
        schema.field("title").before(lambda v: v.strip(), prepend=True)
        schema.field("email").before(lambda v: v.strip(), prepend=True).after(fallback_email)

        data, errors = schema.validate({"name": "pkg"})
        assert errors == {}
        assert data == {
            "name": "pkg",
            "title": "pkg",
            "email": "default@example.org",
        }


class TestModificationAPI:
    def test_field_modifications_on_navl_schema(self):
        schema = adapt_schema(
            {
                "name": [nv.not_empty, nv.unicode_safe],
                "author": [nv.ignore_missing, nv.unicode_safe],
                "state": [nv.ignore],
                "resources": {
                    "url": [nv.not_empty, nv.unicode_safe],
                },
            }
        )

        schema.field("name").before(_strip, prepend=True).after(_no_admin)
        schema.field("author").require()
        schema.field("state").replace([nv.unicode_safe])
        schema.field("resources.*.url").before(_strip, prepend=True)
        schema.add_field("resources.format", [nv.unicode_safe], default="CSV")
        schema.add_field("context_tag", [_needs_context_prefix], required=False)

        data, errors = schema.validate(
            {
                "name": "  hello  ",
                "author": "Alice",
                "state": "active",
                "context_tag": "v1",
                "resources": [{"url": "  https://example.org  "}],
            },
            context={"prefix": "tag:"},
        )
        assert errors == {}
        assert data == {
            "name": "hello",
            "author": "Alice",
            "state": "active",
            "context_tag": "tag:v1",
            "resources": [{"url": "https://example.org", "format": "CSV"}],
        }

        _, errors = schema.validate({"name": " admin "})
        assert errors == {
            "name": ["Reserved value"],
            "author": ["Missing value"],
        }

    def test_replace_leaf_with_direct_nested_object_and_remove(self):
        schema = adapt_schema(
            {"meta": [nv.ignore_missing], "obsolete": [nv.ignore_missing]}
        )
        schema.field("meta").replace(
            ObjectNode(fields={"version": FieldNode(required=True)})
        )
        schema.remove_field("obsolete")

        assert not schema.has_field("obsolete")
        data, errors = schema.validate({"meta": {"version": "2.0"}})
        assert errors == {}
        assert data == {"meta": {"version": "2.0"}}

        _, errors = schema.validate({"meta": {}})
        assert errors == {"meta": {"version": ["Missing value"]}}

    def test_conditional_ignore_and_forbid_by_context(self):
        schema = adapt_schema(
            {
                "id": [nv.ignore_missing, nv.unicode_safe],
                "plugin_data": [nv.ignore_missing],
                "resources": {"url": [nv.not_empty, nv.unicode_safe]},
            }
        )
        schema.field("id").forbid(lambda fc: not fc.context.get("user_is_admin"))
        schema.field("plugin_data").ignore(
            lambda fc: not fc.context.get("user_is_admin")
        )
        schema.field("resources").ignore(
            lambda fc: bool(fc.context.get("strip_resources"))
        )

        # Non-sysadmin: plugin_data silently ignored, id forbidden if given
        data, errors = schema.validate(
            {"plugin_data": {"a": 1}, "resources": [{"url": "https://example.org"}]},
            context={"user_is_admin": False},
        )
        assert errors == {}
        assert data == {"resources": [{"url": "https://example.org"}]}

        _, errors = schema.validate(
            {"id": "custom-id"},
            context={"user_is_admin": False},
        )
        assert "id" in errors

        # Sysadmin: both id and plugin_data accepted
        data, errors = schema.validate(
            {"id": "custom-id", "plugin_data": {"a": 1}},
            context={"user_is_admin": True},
        )
        assert errors == {}
        assert data == {"id": "custom-id", "plugin_data": {"a": 1}}

        # Conditional ignore on ListNode
        data, errors = schema.validate(
            {"resources": [{"url": "https://example.org"}]},
            context={"strip_resources": True},
        )
        assert errors == {}
        assert data == {}

    def test_conditional_required_optional_and_nullable(self):
        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "private": FieldNode(default=False),
                    "owner_org": FieldNode(),
                    "name": FieldNode(required=True),
                    "meta": ObjectNode(fields={"k": FieldNode(required=True)}),
                }
            )
        )
        schema.field("owner_org").require(lambda fc: bool(fc.get_sibling("private")))
        schema.field("name").optional(
            lambda fc: bool(fc.context.get("for_update"))
        )
        schema.field("meta").allow_none(
            lambda fc: bool(fc.context.get("allow_null_meta"))
        )

        data, errors = schema.validate({"name": "pkg", "private": False})
        assert errors == {}
        assert data == {"name": "pkg", "private": False}

        _, errors = schema.validate({"name": "pkg", "private": True})
        assert errors == {"owner_org": ["Missing value"]}

        data, errors = schema.validate({"private": False}, context={"for_update": True})
        assert errors == {}
        assert data == {"private": False}

        _, errors = schema.validate({"name": "pkg", "meta": None})
        assert errors == {"meta": ["Must be a dictionary"]}

        data, errors = schema.validate(
            {"name": "pkg", "meta": None}, context={"allow_null_meta": True}
        )
        assert errors == {}
        assert data == {"name": "pkg", "private": False, "meta": None}


def _apply_presence(handle: Any, mode: str, when: Any = None) -> None:
    if mode == "optional":
        handle.optional(when)
    elif mode == "require":
        handle.require(when)
    elif mode == "ignore":
        handle.ignore(when)
    elif mode == "forbid":
        handle.forbid(when)
    else:
        raise ValueError(mode)


def _assert_mode_behavior(
    schema: ValidationSchema,
    mode: str,
    context: dict[str, Any] | None = None,
) -> None:
    absent_data, absent_err = schema.validate({}, context=context)
    present_data, present_err = schema.validate({"f": "val"}, context=context)

    if mode == "optional":
        assert absent_err == {}
        assert absent_data == {}
        assert present_err == {}
        assert present_data == {"f": "val"}
    elif mode == "require":
        assert absent_err == {"f": ["Missing value"]}
        assert present_err == {}
        assert present_data == {"f": "val"}
    elif mode == "ignore":
        assert absent_err == {}
        assert absent_data == {}
        assert present_err == {}
        assert present_data == {}
    elif mode == "forbid":
        assert absent_err == {}
        assert absent_data == {}
        assert present_err == {"f": ["The input field f was not expected."]}
        empty_data, empty_err = schema.validate({"f": ""}, context=context)
        assert empty_err == {}
        assert empty_data == {}


class TestPresenceCombinations:
    @pytest.mark.parametrize("start", ["optional", "require", "ignore", "forbid"])
    @pytest.mark.parametrize("end", ["optional", "require", "ignore", "forbid"])
    def test_static_transition_matrix(self, start: str, end: str):
        schema = ValidationSchema(ObjectNode(fields={"f": FieldNode()}))
        _apply_presence(schema.field("f"), start)
        _apply_presence(schema.field("f"), end)
        _assert_mode_behavior(schema, end)

    @pytest.mark.parametrize("base", ["optional", "require", "ignore", "forbid"])
    @pytest.mark.parametrize("override", ["optional", "require", "ignore", "forbid"])
    def test_conditional_override_matrix(self, base: str, override: str):
        pred = lambda fc: bool(fc.context.get("flag"))  # noqa: E731
        schema = ValidationSchema(ObjectNode(fields={"f": FieldNode()}))
        _apply_presence(schema.field("f"), base)
        _apply_presence(schema.field("f"), override, pred)

        _assert_mode_behavior(schema, override, context={"flag": True})
        expected_when_false = "optional" if base == override else base
        _assert_mode_behavior(schema, expected_when_false, context={"flag": False})

    def test_allow_none_toggle_and_unconditional_reset(self):
        is_locked = lambda fc: bool(fc.context.get("locked"))  # noqa: E731
        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "meta": ObjectNode(
                        nullable=True, fields={"k": FieldNode(required=True)}
                    ),
                    "code": FieldNode(required=True),
                }
            )
        )
        schema.field("meta").allow_none(False)
        _, err = schema.validate({"meta": None, "code": "x"})
        assert err == {"meta": ["Must be a dictionary"]}

        # Conditional forbid then unconditional require resets cleanly
        schema.field("code").forbid(is_locked).require()
        data, err = schema.validate({"code": "x"}, context={"locked": True})
        assert err == {}
        assert data == {"code": "x"}
        _, err = schema.validate({}, context={"locked": True})
        assert err == {"code": ["Missing value"]}

    def test_root_object_errors_always_return_error_dict(self):
        schema = ValidationSchema(ObjectNode(fields={"a": FieldNode()}))
        data, err = schema.validate("not-a-dict")  # type: ignore[arg-type]
        assert data == {}
        assert err == {"__schema": ["Must be a dictionary"]}

        ignored_root = ValidationSchema(ObjectNode(ignored=True))
        data, err = ignored_root.validate({"a": 1})
        assert data == {}
        assert err == {}

        forbidden_root = ValidationSchema(ObjectNode(forbidden=True))
        data, err = forbidden_root.validate({"a": 1})
        assert data == {}
        assert err == {"__schema": ["The input field  was not expected."]}

    def test_before_on_missing_populates_before_required_default_and_containers(self):
        calls: list[str] = []

        @tree_validator(on_missing=True)
        def title_from_name(fc: FieldContext):
            calls.append("before")
            if fc.value is tk.missing:
                return fc.get_sibling("name")
            return fc.value

        def strip_once(val: Any):
            calls.append("strip")
            return val.strip()

        @tree_validator(on_missing=True)
        def role_from_ctx(fc: FieldContext):
            if fc.value is tk.missing and "role" in fc.context:
                return fc.context["role"]
            return fc.value

        @tree_validator(on_missing=True)
        def default_address(fc: FieldContext):
            if fc.value is tk.missing and fc.context.get("auto_address"):
                return {"city": "  Kyiv  "}
            return fc.value

        @tree_validator(on_missing=True)
        def default_tags(fc: FieldContext):
            if fc.value is tk.missing and fc.context.get("auto_tags"):
                return [" a ", " b "]
            return fc.value

        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "name": FieldNode(),
                    "title": FieldNode(
                        required=True,
                        before_validators=[title_from_name, strip_once],
                        core_validators=[nv.not_empty],
                    ),
                    "role": FieldNode(default="member", before_validators=[role_from_ctx]),
                    "address": ObjectNode(
                        before_validators=[default_address],
                        fields={
                            "city": FieldNode(
                                required=True, before_validators=[_strip]
                            ),
                            "zip": FieldNode(default="00000"),
                        },
                    ),
                    "tags": ListNode(
                        before_validators=[default_tags],
                        item=FieldNode(before_validators=[_strip]),
                    ),
                }
            )
        )

        # Populates required title from sibling name; before_validators run once
        data, err = schema.validate(
            {"name": "  My Dataset  "},
            context={"role": "editor", "auto_address": True, "auto_tags": True},
        )
        assert err == {}
        assert data == {
            "name": "  My Dataset  ",
            "title": "My Dataset",
            "role": "editor",
            "address": {"city": "Kyiv", "zip": "00000"},
            "tags": ["a", "b"],
        }
        assert calls == ["before", "strip"]

        # When before leaves missing: required errors, default falls back
        calls.clear()
        data, err = schema.validate({})
        assert err == {"title": ["Missing value"]}
        assert data == {"role": "member"}
        assert calls == ["before"]

        # partial=True skips on_missing before_validators
        calls.clear()
        data, err = schema.validate({}, partial=True)
        assert err == {}
        assert data == {}
        assert calls == []

        # ignored / forbidden still skip on_missing before_validators
        calls.clear()
        schema.field("title").ignore()
        data, err = schema.validate({"name": "x"})
        assert err == {}
        assert calls == []

        schema.field("title").forbid()
        data, err = schema.validate({"name": "x"})
        assert err == {}
        assert calls == []

    def test_nullable_skips_core_and_after_consistently_on_field_node(self):
        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "email": FieldNode(
                        nullable=True,
                        default=None,
                        before_validators=[lambda v: None if v == "" else v],
                        core_validators=[nv.not_empty],
                        after_validators=[lambda v: v.lower()],
                    )
                }
            )
        )

        # Explicit None, before-normalized None, and default=None all skip core & after
        for payload in ({"email": None}, {"email": ""}, {}):
            data, err = schema.validate(payload)
            assert err == {}
            assert data == {"email": None}

        # Non-None value still runs full before -> core -> after pipeline
        data, err = schema.validate({"email": "USER@EXAMPLE.COM"})
        assert err == {}
        assert data == {"email": "user@example.com"}

    def test_dropped_consistency_across_pipeline(self):
        ran_after: list[str] = []

        @tree_validator
        def drop_by_attr(fc: FieldContext):
            fc.dropped = True

        @tree_validator
        def should_not_run(fc: FieldContext):
            ran_after.append(str(fc.name))
            return fc.value

        def legacy_del(key, data, errors, context):
            del data[key]

        @tree_validator
        def set_missing_and_stop(fc: FieldContext):
            fc.value = tk.missing
            raise tk.StopOnError

        @tree_validator
        def drop_root(fc: FieldContext):
            fc.drop()

        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "a": FieldNode(
                        before_validators=[drop_by_attr],
                        core_validators=[should_not_run],
                        after_validators=[should_not_run],
                    ),
                    "obj": ObjectNode(
                        before_validators=[legacy_del],
                        fields={"k": FieldNode(required=True)},
                    ),
                    "items": ListNode(
                        item=FieldNode(core_validators=[set_missing_and_stop])
                    ),
                }
            )
        )
        data, err = schema.validate({"a": "x", "obj": {"k": "v"}, "items": ["1"]})
        assert err == {}
        assert data == {"items": []}
        assert ran_after == []

        root_drop_schema = ValidationSchema(
            ObjectNode(fields={"a": FieldNode()}, after_validators=[drop_root])
        )
        data, err = root_drop_schema.validate({"a": "x"})
        assert err == {}
        assert data == {}

    def test_disjoint_predicates_are_order_independent(self):
        is_admin = lambda fc: bool(fc.context.get("admin"))  # noqa: E731
        not_admin = lambda fc: not fc.context.get("admin")  # noqa: E731

        s1 = ValidationSchema(ObjectNode(fields={"f": FieldNode()}))
        s1.field("f").forbid(not_admin).require(is_admin)

        s2 = ValidationSchema(ObjectNode(fields={"f": FieldNode()}))
        s2.field("f").require(is_admin).forbid(not_admin)

        for schema in (s1, s2):
            _assert_mode_behavior(schema, "require", context={"admin": True})
            _assert_mode_behavior(schema, "forbid", context={"admin": False})

    def test_multi_step_overlapping_predicates_last_rule_wins(self):
        is_a = lambda fc: bool(fc.context.get("a"))  # noqa: E731
        is_b = lambda fc: bool(fc.context.get("b"))  # noqa: E731
        is_c = lambda fc: bool(fc.context.get("c"))  # noqa: E731

        schema = ValidationSchema(ObjectNode(fields={"f": FieldNode()}))
        schema.field("f").require(is_a).forbid(is_b).ignore(is_c)

        _assert_mode_behavior(schema, "optional", context={})
        _assert_mode_behavior(schema, "require", context={"a": True})
        _assert_mode_behavior(schema, "forbid", context={"a": True, "b": True})
        _assert_mode_behavior(
            schema, "ignore", context={"a": True, "b": True, "c": True}
        )

    def test_defaults_with_conditional_require_ignore_and_forbid(self):
        pred = lambda fc: bool(fc.context.get("flag"))  # noqa: E731

        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "req": FieldNode(default="d_req"),
                    "ign": FieldNode(default="d_ign"),
                    "frb": FieldNode(default="d_frb"),
                }
            )
        )
        schema.field("req").require(pred)
        schema.field("ign").ignore(pred)
        schema.field("frb").forbid(pred)

        # flag=False: all three fall back to their defaults
        data, err = schema.validate({}, context={"flag": False})
        assert err == {}
        assert data == {"req": "d_req", "ign": "d_ign", "frb": "d_frb"}

        # flag=True: req missing errors; ign & frb omitted (defaults not applied)
        data, err = schema.validate({"ign": "x"}, context={"flag": True})
        assert err == {"req": ["Missing value"]}
        assert data == {}

        # flag=True + partial=True: req omitted without error, no defaults inserted
        data, err = schema.validate({}, context={"flag": True}, partial=True)
        assert err == {}
        assert data == {}

    @pytest.mark.parametrize(
        "node_factory,sample",
        [
            (lambda: ObjectNode(fields={"k": FieldNode()}), {"k": "v"}),
            (lambda: ListNode(item=FieldNode()), ["v"]),
        ],
    )
    def test_conditional_presence_on_object_and_list_nodes(
        self, node_factory: Any, sample: Any
    ):
        pred = lambda fc: bool(fc.context.get("flag"))  # noqa: E731

        # Forbidden base overridden by conditional optional
        schema = ValidationSchema(ObjectNode(fields={"n": node_factory()}))
        schema.field("n").forbid().optional(pred)

        _, err = schema.validate({"n": sample}, context={"flag": False})
        assert err == {"n": ["The input field n was not expected."]}
        data, err = schema.validate({"n": sample}, context={"flag": True})
        assert err == {}
        assert data == {"n": sample}

        # Ignored base overridden by conditional require
        schema2 = ValidationSchema(ObjectNode(fields={"n": node_factory()}))
        schema2.field("n").ignore().require(pred)

        data, err = schema2.validate({"n": sample}, context={"flag": False})
        assert err == {}
        assert data == {}
        _, err = schema2.validate({}, context={"flag": True})
        assert err == {"n": ["Missing value"]}
        data, err = schema2.validate({"n": sample}, context={"flag": True})
        assert err == {}
        assert data == {"n": sample}


class _CustomSpec:
    def __init__(self, required_fields: list[str]) -> None:
        self.required_fields = required_fields


class _CustomAdapter(SchemaAdapter):
    name = "custom_test"

    def can_adapt(self, raw_schema: Any) -> bool:
        return isinstance(raw_schema, _CustomSpec)

    def to_node(self, raw_schema: Any) -> ObjectNode:
        return ObjectNode(
            fields={
                name: FieldNode(required=True) for name in raw_schema.required_fields
            }
        )


class _SchemaProviderPlugin(p.SingletonPlugin):
    p.implements(p.IValidationSchema, inherit=True)

    def get_validation_schema_adapters(self):
        return (_CustomAdapter(),)

    def get_validation_schemas(self):
        return {
            "custom_item": _CustomSpec(["title"]),
            "package_demo": {
                "name": [nv.not_empty, nv.unicode_safe],
                "title": [nv.ignore_missing, nv.unicode_safe],
            },
            ("package_demo", "special"): {
                "name": [nv.not_empty, nv.unicode_safe],
                "special_code": [nv.not_empty, nv.unicode_safe],
                "__extras": [nv.ignore],
            },
        }


class _SchemaModifierPlugin(p.SingletonPlugin):
    p.implements(p.IValidationSchema, inherit=True)

    def modify_validation_schema(
        self,
        name: str,
        schema: ValidationSchema,
        variant: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> ValidationSchema | None:
        if name == "custom_item":
            schema.field("title").before(_strip, prepend=True)
            schema.add_field("added_by_modifier", [nv.unicode_safe], default="yes")
        elif name == "package_demo":
            schema.field("name").before(_strip, prepend=True)
            if variant == "special":
                schema.field("special_code").after(_no_admin)
        return None


class _ConflictingProviderPlugin(p.SingletonPlugin):
    p.implements(p.IValidationSchema, inherit=True)

    def get_validation_schemas(self):
        return {"package_demo": {"name": [nv.not_empty]}}


class TestIValidationSchemaPlugin:
    @pytest.mark.provide_plugin("schema_provider", _SchemaProviderPlugin)
    @pytest.mark.provide_plugin("schema_modifier", _SchemaModifierPlugin)
    @pytest.mark.ckan_config("ckan.plugins", "schema_provider schema_modifier")
    @pytest.mark.usefixtures("with_plugins")
    def test_custom_adapter_and_agnostic_modification(self):
        schema = get_schema("custom_item")
        assert schema.source_adapter == "custom_test"

        data, errors = schema.validate({"title": "  Hi  "})
        assert errors == {}
        assert data == {"title": "Hi", "added_by_modifier": "yes"}

    @pytest.mark.provide_plugin("schema_provider", _SchemaProviderPlugin)
    @pytest.mark.provide_plugin("schema_modifier", _SchemaModifierPlugin)
    @pytest.mark.ckan_config("ckan.plugins", "schema_provider schema_modifier")
    @pytest.mark.usefixtures("with_plugins")
    def test_variants_resolution_and_fallback(self):
        base = get_schema("package_demo")
        assert base.has_field("title")
        assert not base.has_field("special_code")

        with pytest.raises(UnknownSchema):
            get_schema("package_demo", variant="unknown_variant")

        special = get_schema("package_demo", variant="special")
        assert special.has_field("special_code")
        _, errors = special.validate({"name": "  ok ", "special_code": "admin"})
        assert errors == {"special_code": ["Reserved value"]}

        colon_special = get_schema("package_demo:special")
        data, errors = colon_special.validate(
            {"name": "  ok ", "special_code": "code-1"}
        )
        assert errors == {}
        assert data == {"name": "ok", "special_code": "code-1"}

    @pytest.mark.provide_plugin("schema_provider", _SchemaProviderPlugin)
    @pytest.mark.provide_plugin("schema_conflict", _ConflictingProviderPlugin)
    @pytest.mark.ckan_config("ckan.plugins", "schema_provider schema_conflict")
    @pytest.mark.usefixtures("with_plugins")
    def test_duplicate_schema_registration_raises_name_conflict(self):
        with pytest.raises(logic.NameConflict):
            get_schema("package_demo")

    def test_core_schema_discovery_and_unknown_schema(self):
        schema = get_schema("file_show")
        data, errors = schema.validate({"id": "file-1"})
        assert errors == {}
        assert data == {"id": "file-1"}

        _, errors = schema.validate({})
        assert "id" in errors

        with pytest.raises(UnknownSchema):
            get_schema("nonexistent_schema_xyz")

    @pytest.mark.provide_plugin("schema_provider", _SchemaProviderPlugin)
    @pytest.mark.provide_plugin("schema_modifier", _SchemaModifierPlugin)
    @pytest.mark.ckan_config("ckan.plugins", "schema_provider schema_modifier")
    @pytest.mark.usefixtures("with_plugins")
    def test_validate_decorator_and_navl_validate_integration(self):
        @logic.validate(
            "package_demo",
            variant=lambda ctx, data: data.get("type"),
        )
        def demo_action(context: dict[str, Any], data_dict: dict[str, Any]):
            return data_dict

        res = demo_action({}, {"name": "  demo  ", "title": "Title"})
        assert res == {"name": "demo", "title": "Title"}

        res = demo_action(
            {},
            {"type": "special", "name": "  s ", "special_code": "ok"},
        )
        assert res == {"name": "s", "special_code": "ok"}

        with pytest.raises(logic.ValidationError) as exc_info:
            demo_action(
                {},
                {"type": "special", "name": "s", "special_code": "admin"},
            )
        assert exc_info.value.error_dict == {"special_code": ["Reserved value"]}

        schema = get_schema("custom_item")
        data, errors = tk.navl_validate({"title": "  hello "}, schema)
        assert errors == {}
        assert data == {"title": "hello", "added_by_modifier": "yes"}

    def test_unregistered_object_raises_adapter_error(self):
        with pytest.raises(SchemaAdapterError):
            adapt_schema(object())

    def test_require_preserves_default_and_prepend_ordering(self):
        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "role": FieldNode(default="member"),
                    "code": FieldNode(
                        before_validators=[lambda v: f"{v}:b1"],
                        after_validators=[lambda v: f"{v}:a1"],
                    ),
                }
            )
        )
        schema.field("role").require()
        _, errors = schema.validate({})
        assert errors == {"role": ["Missing value"]}

        schema.field("role").optional()
        data, errors = schema.validate({})
        assert errors == {}
        assert data == {"role": "member"}

        schema.field("code").before(lambda v: f"{v}:b0", prepend=True).after(
            lambda v: f"{v}:a0", prepend=True
        )
        data, errors = schema.validate({"code": "x"})
        assert errors == {}
        assert data["code"] == "x:b0:b1:a0:a1"

    def test_conditional_presence_overrides_prior_ignored_and_forbidden(self):
        is_admin = lambda fc: bool(fc.context.get("admin"))  # noqa: E731
        is_strict = lambda fc: bool(fc.context.get("strict"))  # noqa: E731

        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "id": FieldNode(forbidden=True),
                    "state": FieldNode(ignored=True),
                    "code": FieldNode(ignored=True),
                    "tag": FieldNode(required=True),
                }
            )
        )
        schema.field("id").optional(is_admin)
        schema.field("state").require(is_admin)
        schema.field("code").forbid(is_strict)
        schema.field("tag").optional(is_admin).optional(is_strict).optional(is_admin)

        # Normal user: id forbidden, state ignored, code ignored, tag required
        _, errors = schema.validate({"id": "1", "state": "active", "code": "x"})
        assert errors == {
            "id": ["The input field id was not expected."],
            "tag": ["Missing value"],
        }

        # Admin: id optional, state required, tag optional
        data, errors = schema.validate({"id": "1"}, context={"admin": True})
        assert errors == {"state": ["Missing value"]}

        data, errors = schema.validate(
            {"id": "1", "state": "active"}, context={"admin": True}
        )
        assert errors == {}
        assert data == {"id": "1", "state": "active"}

        # Strict: code forbidden instead of ignored, tag optional
        _, errors = schema.validate({"code": "x"}, context={"strict": True})
        assert errors == {"code": ["The input field code was not expected."]}

        # Repeated optional() keeps flat guards without duplicates
        tag_req = schema.field("tag").node.required
        assert getattr(tag_req, "guards", None) == (is_admin, is_strict)

    def test_registered_validation_schema_is_cloned_per_call(self):
        from ckan.lib.validation import schemas

        base = adapt_schema({"name": [nv.not_empty, nv.unicode_safe]})
        schemas.collect()
        schemas.register(("instance_demo", None), base)
        try:
            first = get_schema("instance_demo")
            first.add_field("mutated", [nv.unicode_safe], default="yes")

            second = get_schema("instance_demo")
            assert not base.has_field("mutated")
            assert not second.has_field("mutated")
        finally:
            schemas.pop(("instance_demo", None))

    def test_add_field_preserves_required_with_default(self):
        is_admin = lambda fc: bool(fc.context.get("admin"))  # noqa: E731
        schema = ValidationSchema()
        schema.add_field("role", required=is_admin, default="member")
        schema.add_field("strict", required=True, default="fallback")

        data, errors = schema.validate({}, context={"admin": False})
        assert data == {"role": "member"}
        assert errors == {"strict": ["Missing value"]}

        _, errors = schema.validate({"strict": "ok"}, context={"admin": True})
        assert errors == {"role": ["Missing value"]}

    def test_get_schema_empty_dict_and_empty_variant(self):
        from ckan.lib.validation import schemas

        schemas.collect()
        schemas.register(("empty_demo", None), {})
        try:
            s1 = get_schema("empty_demo")
            s2 = get_schema("empty_demo", variant="")
            assert s1.validate({"a": 1}) == ({"__extras": {"a": 1}}, {})
            assert s2.validate({"a": 1}) == ({"__extras": {"a": 1}}, {})
        finally:
            schemas.pop(("empty_demo", None))

    def test_navl_adapter_rejects_unregistered_class(self):
        class DummyModel:
            pass

        schema = ValidationSchema()
        with pytest.raises(SchemaAdapterError):
            schema.add_field("item", DummyModel)
        with pytest.raises(SchemaAdapterError):
            adapt_schema({"item": DummyModel})

    def test_root_before_cross_field_errors_preserved_on_early_exit(self):
        @tree_validator
        def record_and_drop(fc: FieldContext):
            fc.add_error("Bad title", path="title")
            fc.drop()

        schema = ValidationSchema(
            ObjectNode(fields={"title": FieldNode()})
        ).before(record_and_drop)
        data, errors = schema.validate({"title": "x"})
        assert data == {}
        assert errors == {"title": ["Bad title"]}

    def test_conditional_require_preserves_pass_missing_on_navl_field(self):
        is_admin = lambda fc: bool(fc.context.get("admin"))  # noqa: E731
        schema = adapt_schema({"role": [nv.default("viewer")]})
        schema.field("role").require(is_admin)

        data, errors = schema.validate({}, context={"admin": False})
        assert errors == {}
        assert data == {"role": "viewer"}

        _, errors = schema.validate({}, context={"admin": True})
        assert errors == {"role": ["Missing value"]}

    def test_error_recording_and_merging_conflicting_containers(self):
        @tree_validator
        def add_conflicting(fc: FieldContext):
            fc.add_error("Invalid address", path="address")
            fc.add_error("Too few items", path="items")
            fc.add_error("Indexed root error", path=(0,))

        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "trigger": FieldNode(core_validators=[add_conflicting]),
                    "address": ObjectNode(
                        fields={"city": FieldNode(required=True)}
                    ),
                    "items": ListNode(
                        item=ObjectNode(fields={"url": FieldNode(required=True)})
                    ),
                }
            )
        )
        _, errors = schema.validate({"trigger": "go", "address": {}, "items": [{}]})
        assert errors == {
            "address": {"city": ["Missing value"], "__schema": ["Invalid address"]},
            "items": ["Too few items"],
            "0": ["Indexed root error"],
        }

    def test_list_node_child_errors_and_scalar_parent_visibility(self):
        seen_parents: list[list[Any]] = []
        after_has_errors: list[bool] = []

        @tree_validator
        def check_item(fc: FieldContext):
            seen_parents.append(list(fc.parent))
            if fc.value == "bad":
                fc.add_error("Bad item")
                return None
            return fc.value.upper()

        @tree_validator
        def check_list_after(fc: FieldContext):
            after_has_errors.append(fc.has_errors)

        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "tags": ListNode(
                        item=FieldNode(core_validators=[check_item]),
                        after_validators=[check_list_after],
                    )
                }
            )
        )
        data, errors = schema.validate({"tags": ["a", "b"]})
        assert errors == {}
        assert data == {"tags": ["A", "B"]}
        assert seen_parents == [[], ["A"]]
        assert after_has_errors == [False]

        after_has_errors.clear()
        _, errors = schema.validate({"tags": ["a", "bad"]})
        assert errors == {"tags": [[], ["Bad item"]]}
        assert after_has_errors == [True]

    def test_callable_nullable_receives_none_for_default_none(self):
        seen_values: list[Any] = []

        def allow_when_none(fc: FieldContext) -> bool:
            seen_values.append(fc.value)
            return fc.value is None

        @tree_validator
        def should_not_run(fc: FieldContext):
            fc.add_error("Ran after validator")

        schema = ValidationSchema(
            ObjectNode(
                fields={
                    "x": FieldNode(
                        default=None,
                        nullable=allow_when_none,
                        after_validators=[should_not_run],
                    )
                }
            )
        )
        data, errors = schema.validate({})
        assert errors == {}
        assert data == {"x": None}
        assert seen_values == [None]

    def test_navl_dict_accepts_nested_validation_schema(self):
        addr = ValidationSchema(
            ObjectNode(fields={"city": FieldNode(required=True)})
        )
        schema = adapt_schema({"address": addr})
        data, errors = schema.validate({"address": {"city": "Kyiv"}})
        assert errors == {}
        assert data == {"address": {"city": "Kyiv"}}

        _, errors = schema.validate({"address": {}})
        assert errors == {"address": {"city": ["Missing value"]}}

    def test_field_handle_parity_methods(self):
        schema = ValidationSchema(
            ObjectNode(fields={"address": ObjectNode(fields={"city": FieldNode()})})
        )
        handle = schema.field("address")
        assert handle.has_field("city")
        assert not handle.has_field("zip")

        handle.add_field("meta", ObjectNode())
        handle.add_field("meta.code", required=True)
        assert handle.has_field("meta.code")

        handle.set_unknown("forbid")
        _, errors = schema.validate({"address": {"meta": {}, "extra": 1}})
        assert errors == {
            "address": {
                "meta": {"code": ["Missing value"]},
                "extra": ["The input field extra was not expected."],
            }
        }

        handle.remove_field("meta.code")
        assert not handle.has_field("meta.code")

    def test_object_before_validator_errors_under_before_key(self):
        @tree_validator
        def warn_before(fc: FieldContext):
            fc.add_error("Before warning")

        schema = ValidationSchema(
            ObjectNode(fields={"name": FieldNode(required=True)})
        ).before(warn_before)
        _, errors = schema.validate({})
        assert errors == {
            "__before": ["Before warning"],
            "name": ["Missing value"],
        }

    def test_navl_before_hook_recognizes_dynamically_added_fields(self):
        seen_extras: list[Any] = []

        def before_hook(key, data, errors, context):
            seen_extras.append(dict(data.get(("__extras",), {})))

        base = adapt_schema({"name": [nv.unicode_safe], "__before": [before_hook]})
        cloned = base.clone()
        cloned.add_field("added", [nv.unicode_safe])

        data, errors = cloned.validate({"name": "a", "added": "b", "other": "c"})
        assert errors == {}
        assert data == {"name": "a", "added": "b", "__extras": {"other": "c"}}
        assert seen_extras == [{"other": "c"}]

        # Original schema's hook still treats ``added`` as unknown.
        seen_extras.clear()
        base.validate({"name": "a", "added": "b"})
        assert seen_extras == [{"added": "b"}]

    def test_legacy_4arg_reads_and_pops_extras_and_assigns_errors(self):
        def split_date_validator(key, data, errors, context):
            extras = data.get(key[:-1] + ("__extras",))
            if not extras:
                return
            date_key = key[:-1] + (key[-1] + "_date",)
            raw_date = extras.get(key[-1] + "_date")
            if raw_date:
                del extras[key[-1] + "_date"]
            errors[date_key] = []
            if raw_date == "bad":
                errors[date_key].append("Date format incorrect")
            elif raw_date:
                data[key] = f"{raw_date}T00:00:00"

        schema = adapt_schema(
            {
                "dt": [split_date_validator],
                "__extras": [nv.ignore],
            }
        )
        data, errors = schema.validate({"dt_date": "2024-01-01", "unused": "x"})
        assert errors == {}
        assert data == {"dt": "2024-01-01T00:00:00"}

        _, errors = schema.validate({"dt_date": "bad"})
        assert errors == {"dt_date": ["Date format incorrect"]}
