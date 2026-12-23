from __future__ import annotations

from typing import Any

import pytest

ma = pytest.importorskip("marshmallow")
from marshmallow import Schema, fields, post_load, pre_load, validate, validates_schema  # noqa: E402

import ckan.lib.validation as v  # noqa: E402
import ckan.plugins as p  # noqa: E402
import ckan.plugins.toolkit as tk  # noqa: E402

from ckanext.marshmallow_schema.plugin import MarshmallowSchemaPlugin  # noqa: E402


class _AddressSchema(Schema):
    city = fields.Str(required=True)
    zip_code = fields.Str(load_default="00000")


class _ResourceSchema(Schema):
    url = fields.Url(required=True)
    size = fields.Int(allow_none=True)


class _DatasetSchema(Schema):
    class Meta:
        unknown = ma.EXCLUDE

    name = fields.Str(required=True, validate=validate.Length(min=2))
    email = fields.Email(required=True)
    address = fields.Nested(_AddressSchema, allow_none=True)
    tags = fields.List(fields.Str(), load_default=list)
    resources = fields.Nested(_ResourceSchema, many=True)

    @pre_load
    def strip_name(self, data: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        if isinstance(data.get("name"), str):
            data = dict(data)
            data["name"] = data["name"].strip()
        return data

    @validates_schema
    def check_reserved(self, data: dict[str, Any], **kwargs: Any) -> None:
        if data.get("name") == "forbidden":
            raise ma.ValidationError("Name is forbidden", field_name="name")

    @post_load
    def mark_loaded(self, data: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        data["loaded"] = True
        return data


class _MarshmallowProviderPlugin(p.IValidationSchema, p.SingletonPlugin):

    def get_validation_schemas(self):
        return {
            "ma_dataset": _DatasetSchema,
            ("ma_dataset", "strict"): _DatasetSchema(),
        }


class _AgnosticModifierPlugin(p.IValidationSchema, p.SingletonPlugin):
    def modify_validation_schema(
        self,
        name: str,
        schema: v.ValidationSchema,
        variant: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> v.ValidationSchema | None:
        if name != "ma_dataset":
            return None

        schema.field("email").after(lambda v: v.lower())
        schema.field("address.city").before(
            lambda v: v.strip() if isinstance(v, str) else v, prepend=True
        )
        schema.add_field("extra_ckan_field", ["unicode_safe"], default="ckan")

        if variant == "strict":
            schema.field("address").require()
            schema.field("email").replace(["not_empty", "unicode_safe"])
        return None


@pytest.mark.provide_plugin("marshmallow_schema", MarshmallowSchemaPlugin)
@pytest.mark.provide_plugin("ma_provider", _MarshmallowProviderPlugin)
@pytest.mark.provide_plugin("ma_modifier", _AgnosticModifierPlugin)
@pytest.mark.ckan_config("ckan.plugins", "marshmallow_schema ma_provider ma_modifier")
@pytest.mark.usefixtures("with_plugins")
class TestMarshmallowSchemaExtension:
    def test_direct_nesting_lists_and_hooks(self):
        schema = tk.get_schema("ma_dataset")
        assert schema.source_adapter == "marshmallow"
        assert isinstance(schema.field("address").node, v.ObjectNode)
        assert isinstance(schema.field("tags").node, v.ListNode)
        assert isinstance(schema.field("resources").node, v.ListNode)

        data, errors = schema.validate(
            {
                "name": "  dataset-1  ",
                "email": "User@Example.COM",
                "address": {"city": "  Lviv "},
                "tags": ["open", "gov"],
                "resources": [{"url": "https://example.org/file.csv", "size": "12"}],
                "ignored_unknown": "x",
            }
        )
        assert errors == {}
        assert data == {
            "name": "dataset-1",
            "email": "user@example.com",
            "address": {"city": "Lviv", "zip_code": "00000"},
            "tags": ["open", "gov"],
            "resources": [{"url": "https://example.org/file.csv", "size": 12}],
            "extra_ckan_field": "ckan",
            "loaded": True,
        }

    def test_validation_errors_and_schema_validator(self):
        schema = tk.get_schema("ma_dataset")
        _, errors = schema.validate(
            {
                "name": "x",
                "email": "not-an-email",
                "resources": [{"url": "bad-url"}],
            }
        )
        assert "name" in errors
        assert "email" in errors
        assert "resources" in errors
        assert "url" in errors["resources"][0]

        _, errors = schema.validate({"name": "forbidden", "email": "a@example.com"})
        assert errors == {"name": ["Name is forbidden"]}

    def test_variant_override_replaces_marshmallow_field_with_ckan_validators(self):
        strict = tk.get_schema("ma_dataset", variant="strict")
        data, errors = strict.validate(
            {
                "name": "ok-name",
                "email": "not-really-an-email-but-allowed-now",
                "address": {"city": "Odesa"},
            }
        )
        assert errors == {}
        assert data["email"] == "not-really-an-email-but-allowed-now"

        _, errors = strict.validate({"name": "ok-name", "email": "x"})
        assert errors == {"address": ["Missing value"]}

    def test_marshmallow_field_can_replace_navl_field(self):
        navl = v.adapt_schema({"age": ["ignore_missing", "unicode_safe"]})
        navl.field("age").replace(
            fields.Int(required=True, validate=validate.Range(min=18))
        )

        data, errors = navl.validate({"age": "21"})
        assert errors == {}
        assert data == {"age": 21}

        _, errors = navl.validate({"age": "12"})
        assert "age" in errors
