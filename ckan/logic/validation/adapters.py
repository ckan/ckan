from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any

import ckan.lib.navl.validators as navl_validators
import ckan.plugins as p
from ckan.lib.navl.dictization_functions import DataError

from .nodes import (
    FieldContext,
    FieldNode,
    ListNode,
    ObjectNode,
    SchemaNode,
    ValidatorSpec,
    _run_pipeline,
    is_tree_validator,
    missing,
    tree_validator,
)
from .schema import ValidationSchema


def _wrap_navl_hook(
    validators: list[ValidatorSpec],
    hook_name: str,
    known_fields: set[str],
) -> ValidatorSpec:
    @tree_validator
    def _navl_hook(field_ctx: FieldContext) -> Any:
        hook_errors: list[str] = []
        is_dict = isinstance(field_ctx.value, dict)
        if hook_name == "__before" and is_dict:
            extras = {
                k: field_ctx.value.pop(k)
                for k in list(field_ctx.value.keys())
                if k not in known_fields and not k.startswith("__")
            }
            if extras:
                field_ctx.value["__extras"] = extras

        hook_val = field_ctx.value.get(hook_name, missing) if is_dict else missing
        hook_ctx = FieldContext(
            path=field_ctx.path + (hook_name,),
            value=hook_val,
            parent=field_ctx.value if is_dict else field_ctx.parent,
            root=field_ctx.root,
            errors=hook_errors,
            all_errors=field_ctx.all_errors,
            context=field_ctx.context,
            child_errors=field_ctx.child_errors,
        )
        _run_pipeline(validators, hook_ctx, pass_missing=True)
        if hook_name == "__before" and is_dict:
            remaining_extras = field_ctx.value.pop("__extras", None)
            if isinstance(remaining_extras, dict):
                for k, v in remaining_extras.items():
                    field_ctx.value.setdefault(k, v)
        if hook_errors:
            field_ctx.errors.extend(hook_errors)
        return field_ctx.value

    return _navl_hook


@tree_validator
def _navl_require_list_of_dicts(field_ctx: FieldContext) -> Any:
    val = field_ctx.value
    if not isinstance(val, list):
        raise DataError(
            f"Only lists of dicts can be placed against subschema "
            f"{field_ctx.path}, not {type(val)}"
        )
    for item in val:
        if not isinstance(item, dict):
            raise DataError("Values in lists need to be dicts")
    return val


class SchemaAdapterError(TypeError):
    """Raised when a raw schema object cannot be adapted into Tree IR."""


class SchemaAdapter(ABC):
    """Contract for adapting external schema definitions into CKAN's Tree IR.

    External plugins implement ``IValidationSchema.get_validation_schema_adapters()`` to
    register custom adapters (for example Pydantic or Marshmallow).
    """

    name: str = ""
    """Short identifier stored on ``ValidationSchema.source_adapter``"""

    @abstractmethod
    def can_adapt(self, raw_schema: Any) -> bool:
        """Return True if this adapter can convert a top-level ``raw_schema``.

        Prefer checking the type of the ``raw_schema`` against expected
        class. Avoid returning ``True`` for all plain callable factory
        functions: you can accidetally try to adapt function that produces
        dictionary with classic navl-schema.
        """

    def can_adapt_field(self, raw_field: Any) -> bool:
        """Return True if this adapter can convert a field-level spec.

        Defaults to ``self.can_adapt(raw_field)``. This method is used for
        field-level objects passed to ``add_field()``, ``replace()``, or
        ``adapt_node()``. If current adapter cannot adapt the field, other
        adapters will be checked. In this way you can mix different field
        types(marshmallow and pydantic) in the same schema.
        """
        return self.can_adapt(raw_field)

    @abstractmethod
    def to_node(self, raw_schema: Any) -> SchemaNode:
        """Convert ``raw_schema`` into a ``SchemaNode``.

        Always convert ``raw_schema`` into a tree of ``ObjectNode``,
        ``ListNode``, and ``FieldNode`` instances. Wrap library-specific field
        validation in ``@tree_validator`` functions that record errors via
        ``field_ctx.add_error(...)`` and assign converted values to
        ``field_ctx.value``. Raise
        :py:exc:`~ckan.logic.validation.SchemaAdapterError` if given an
        unsupported object.

        """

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
        obj = ObjectNode(
            unknown="collect",
            metadata={"navl_schema_keys": list(raw_dict.keys())},
        )
        known_fields = {
            k for k in raw_dict if not k.startswith("__")
        }
        for key, spec in raw_dict.items():
            if key == "__before":
                hooks = self._as_list(spec)
                if all(is_tree_validator(v) for v in hooks):
                    obj.before_validators.extend(hooks)
                else:
                    obj.before_validators.append(
                        _wrap_navl_hook(hooks, "__before", known_fields)
                    )
            elif key == "__after":
                hooks = self._as_list(spec)
                if all(is_tree_validator(v) for v in hooks):
                    obj.after_validators.extend(hooks)
                else:
                    obj.after_validators.append(
                        _wrap_navl_hook(hooks, "__after", known_fields)
                    )
            elif key == "__extras":
                self._apply_extras_spec(obj, self._as_list(spec))
            elif key == "__junk":
                obj.junk_validators.extend(self._as_list(spec))
            elif isinstance(spec, Mapping):
                # Classic navl edge case: nested dict means a list of dicts.
                obj.fields[key] = ListNode(
                    item=self._adapt_dict(spec),
                    required=False,
                    before_validators=[_navl_require_list_of_dicts],
                    metadata={"drop_empty_items": True},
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
            return FieldNode(required=False, core_validators=items)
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
