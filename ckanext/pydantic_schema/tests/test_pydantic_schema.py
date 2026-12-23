from __future__ import annotations

from typing import Any

import pytest

pydantic = pytest.importorskip("pydantic")
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator  # noqa: E402

import ckan.lib.validation as v  # noqa: E402
import ckan.plugins as p  # noqa: E402
import ckan.plugins.toolkit as tk  # noqa: E402

from ckanext.pydantic_schema.plugin import PydanticSchemaPlugin  # noqa: E402


class _AddressModel(BaseModel):
    city: str
    zip_code: str = "00000"


class _ResourceModel(BaseModel):
    url: str = Field(min_length=5)
    size: int | None = None


class _DatasetModel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=2)
    score: int = Field(ge=0, le=100, default=10)
    address: _AddressModel | None = None
    tags: list[str] = Field(default_factory=list)
    resources: list[_ResourceModel] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def reject_reserved(self) -> _DatasetModel:
        if self.name == "forbidden":
            raise ValueError("Name is forbidden")
        return self


class _PydanticProviderPlugin(p.IValidationSchema, p.SingletonPlugin):
    def get_validation_schemas(self):
        return {
            "pd_dataset": _DatasetModel,
            ("pd_dataset", "strict"): _DatasetModel,
        }


class _AgnosticModifierPlugin(p.IValidationSchema, p.SingletonPlugin):
    def modify_validation_schema(
        self,
        name: str,
        schema: v.ValidationSchema,
        variant: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> v.ValidationSchema | None:
        if name != "pd_dataset":
            return None

        schema.field("address.city").before(
            lambda v: v.strip() if isinstance(v, str) else v, prepend=True
        )
        schema.add_field("extra_ckan_field", ["unicode_safe"], default="ckan")

        if variant == "strict":
            schema.field("address").require()
            schema.field("score").replace(["not_empty", "unicode_safe"])
        return None


@pytest.mark.provide_plugin("pydantic_schema", PydanticSchemaPlugin)
@pytest.mark.provide_plugin("pd_provider", _PydanticProviderPlugin)
@pytest.mark.provide_plugin("pd_modifier", _AgnosticModifierPlugin)
@pytest.mark.ckan_config("ckan.plugins", "pydantic_schema pd_provider pd_modifier")
@pytest.mark.usefixtures("with_plugins")
class TestPydanticSchemaExtension:
    def test_direct_nesting_lists_and_validators(self):
        schema = tk.get_schema("pd_dataset")
        assert schema.source_adapter == "pydantic"
        assert isinstance(schema.field("address").node, v.ObjectNode)
        assert isinstance(schema.field("tags").node, v.ListNode)
        assert isinstance(schema.field("resources").node, v.ListNode)

        data, errors = schema.validate(
            {
                "name": "  dataset-1  ",
                "score": "55",
                "address": {"city": "  Kyiv "},
                "tags": ["open", "gov"],
                "resources": [{"url": "https://example.org", "size": "12"}],
                "ignored_unknown": "drop-me",
            }
        )
        assert errors == {}
        assert data == {
            "name": "dataset-1",
            "score": 55,
            "address": {"city": "Kyiv", "zip_code": "00000"},
            "tags": ["open", "gov"],
            "resources": [{"url": "https://example.org", "size": 12}],
            "extra_ckan_field": "ckan",
        }

    def test_validation_errors_and_model_validator(self):
        schema = tk.get_schema("pd_dataset")
        _, errors = schema.validate(
            {
                "name": "x",
                "score": 999,
                "resources": [{"url": "no"}],
            }
        )
        assert "name" in errors
        assert "score" in errors
        assert "resources" in errors
        assert "url" in errors["resources"][0]

        _, errors = schema.validate({"name": "forbidden"})
        assert errors == {"__after": ["Name is forbidden"]}

    def test_variant_override_replaces_pydantic_field_with_ckan_validators(self):
        strict = tk.get_schema("pd_dataset", variant="strict")
        data, errors = strict.validate(
            {
                "name": "ok-name",
                "score": "high-priority",
                "address": {"city": "Odesa"},
            }
        )
        assert errors == {}
        assert data["score"] == "high-priority"

        _, errors = strict.validate({"name": "ok-name", "score": "high"})
        assert errors == {"address": ["Missing value"]}

    def test_pydantic_model_can_replace_navl_field(self):
        navl = v.adapt_schema({"location": ["ignore_missing"]})
        navl.field("location").replace(_AddressModel)

        data, errors = navl.validate({"location": {"city": "Dnipro"}})
        assert errors == {}
        assert data == {"location": {"city": "Dnipro", "zip_code": "00000"}}
