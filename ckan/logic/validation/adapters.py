from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any

import ckan.lib.navl.validators as navl_validators
import ckan.plugins as p

from .nodes import FieldNode, ListNode, ObjectNode, SchemaNode, ValidatorSpec
from .schema import ValidationSchema


class SchemaAdapterError(TypeError):
    """Raised when a raw schema object cannot be adapted into Tree IR."""


class SchemaAdapter(ABC):
    """Contract for adapting external schema definitions into CKAN's Tree IR.

    External plugins implement ``IValidationSchema.get_validation_schema_adapters()`` to
    register custom adapters (for example Pydantic or Marshmallow).
    """

    name: str = ""

    @abstractmethod
    def can_adapt(self, raw_schema: Any) -> bool:
        """Return True if this adapter can convert a top-level ``raw_schema``."""

    def can_adapt_field(self, raw_field: Any) -> bool:
        """Return True if this adapter can convert a field-level spec."""
        return self.can_adapt(raw_field)

    @abstractmethod
    def to_node(self, raw_schema: Any) -> SchemaNode:
        """Convert ``raw_schema`` into a Tree IR ``SchemaNode``."""

    def to_schema(self, raw_schema: Any) -> ValidationSchema:
        """Convert ``raw_schema`` into a top-level ``ValidationSchema``."""
        node = self.to_node(raw_schema)
        if not isinstance(node, ObjectNode):
            raise SchemaAdapterError(
                f"Adapter {self.name!r} produced {type(node).__name__}, "
                "expected ObjectNode for top-level schema"
            )
        return ValidationSchema(root=node, source_adapter=self.name)


class NavlAdapter(SchemaAdapter):
    """Built-in adapter for classic CKAN navl dict schemas and validator lists."""

    name = "navl"

    def can_adapt(self, raw_schema: Any) -> bool:
        return isinstance(raw_schema, Mapping)

    def can_adapt_field(self, raw_field: Any) -> bool:
        return (
            isinstance(raw_field, (Mapping, list, tuple, str))
            or callable(raw_field)
        )

    def to_node(self, raw_schema: Any) -> SchemaNode:
        if isinstance(raw_schema, Mapping):
            return self._adapt_dict(raw_schema)
        if isinstance(raw_schema, (list, tuple)):
            return self._adapt_validator_list(list(raw_schema))
        if isinstance(raw_schema, str) or callable(raw_schema):
            return self._adapt_validator_list([raw_schema])
        raise SchemaAdapterError(
            f"NavlAdapter cannot adapt {type(raw_schema).__name__}"
        )

    def _adapt_dict(self, raw_dict: Mapping[str, Any]) -> ObjectNode:
        obj = ObjectNode(unknown="collect")
        for key, spec in raw_dict.items():
            if key == "__before":
                obj.before_validators.extend(self._as_list(spec))
            elif key == "__after":
                obj.after_validators.extend(self._as_list(spec))
            elif key == "__extras":
                self._apply_extras_spec(obj, self._as_list(spec))
            elif key == "__junk":
                obj.junk_validators.extend(self._as_list(spec))
            elif isinstance(spec, Mapping):
                # Classic navl edge case: nested dict means a list of dicts.
                obj.fields[key] = ListNode(
                    item=self._adapt_dict(spec),
                    required=False,
                )
            elif isinstance(spec, SchemaNode):
                obj.fields[key] = spec.clone()
            else:
                obj.fields[key] = self._adapt_validator_list(self._as_list(spec))
        return obj

    def _apply_extras_spec(
        self, obj: ObjectNode, validators: list[ValidatorSpec]
    ) -> None:
        if validators == [navl_validators.ignore] or validators == ["ignore"]:
            obj.unknown = "ignore"
        elif (
            validators == [navl_validators.keep_extras]
            or validators == ["keep_extras"]
        ):
            obj.unknown = "keep"
        elif validators == [navl_validators.empty] or validators == ["empty"]:
            obj.unknown = "forbid"
        else:
            obj.unknown = "ignore"
            obj.extras_validators = list(validators)

    def _adapt_validator_list(
        self, validators: Sequence[ValidatorSpec]
    ) -> FieldNode:
        items = list(validators)
        if not items:
            return FieldNode(required=False)

        first = items[0]
        rest = items[1:]

        if first is navl_validators.ignore or first == "ignore":
            return FieldNode(ignored=True)
        if first is navl_validators.empty or first == "empty":
            return FieldNode(forbidden=True)
        if first is navl_validators.ignore_missing or first == "ignore_missing":
            return FieldNode(required=False, core_validators=rest)
        if first is navl_validators.not_missing or first == "not_missing":
            return FieldNode(required=True, core_validators=rest)
        if first is navl_validators.not_empty or first == "not_empty":
            return FieldNode(required=True, core_validators=items)

        return FieldNode(
            required=False,
            core_validators=items,
            pass_missing_to_validators=True,
        )

    @staticmethod
    def _as_list(spec: Any) -> list[ValidatorSpec]:
        if isinstance(spec, (list, tuple)):
            return list(spec)
        return [spec]


_NAVL_ADAPTER = NavlAdapter()


def get_schema_adapters() -> list[SchemaAdapter]:
    """Return all registered adapters (plugin adapters first, then built-in navl)."""
    adapters: list[SchemaAdapter] = []
    for plugin in p.PluginImplementations(p.IValidationSchema):
        adapters.extend(plugin.get_validation_schema_adapters())
    adapters.append(_NAVL_ADAPTER)
    return adapters


def adapt_schema(raw_schema: Any) -> ValidationSchema:
    """Adapt any supported schema definition into a ``ValidationSchema``."""
    if isinstance(raw_schema, ValidationSchema):
        return raw_schema.clone()
    if isinstance(raw_schema, ObjectNode):
        return ValidationSchema(root=raw_schema.clone(), source_adapter="tree")

    for adapter in get_schema_adapters():
        if adapter.can_adapt(raw_schema):
            return adapter.to_schema(raw_schema)

    raise SchemaAdapterError(
        f"No registered schema adapter can handle {raw_schema!r} "
        f"(type: {type(raw_schema).__name__})"
    )


def adapt_node(raw_field: Any) -> SchemaNode:
    """Adapt any supported field or subschema spec into a ``SchemaNode``."""
    if isinstance(raw_field, ValidationSchema):
        return raw_field.root.clone()
    if isinstance(raw_field, SchemaNode):
        return raw_field.clone()

    for adapter in get_schema_adapters():
        if adapter.can_adapt_field(raw_field):
            return adapter.to_node(raw_field)

    raise SchemaAdapterError(
        f"No registered schema adapter can handle field spec {raw_field!r} "
        f"(type: {type(raw_field).__name__})"
    )
