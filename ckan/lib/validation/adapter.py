from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any
from typing_extensions import override
from file_keeper import Registry

import ckan.lib.navl.validators as navl_validators
import ckan.plugins as p

from .exc import DataError, SchemaAdapterError, missing
from .nodes import (
    FieldContext,
    FieldNode,
    ListNode,
    ObjectNode,
    SchemaNode,
    ValidatorSpec,
    _run_pipeline,
    is_tree_validator,
    tree_validator,
)


# LEGACY(4-arg): adapts navl ``__before`` / ``__after`` 4-arg hooks
# (e.g. duplicate_extras_key, collect_prefix_validate) to run on a node.
def _wrap_navl_hook(
    validators: list[ValidatorSpec],
    hook_name: str,
) -> ValidatorSpec:
    @tree_validator
    def _navl_hook(field_ctx: FieldContext) -> Any:
        hook_errors: list[str] = []
        is_dict = isinstance(field_ctx.value, dict)
        if hook_name == "__before" and is_dict:
            known_fields = field_ctx._known_fields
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
    """Validator of the existing CKAN rule that requires combining lists with dicts.."""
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


class SchemaAdapter(ABC):
    """Contract for adapting external schema definitions into tree representation.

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
        functions: you can accidentally try to adapt a function that produces
        a dictionary with classic navl-schema.
        """

    def can_adapt_field(self, raw_field: Any) -> bool:
        """Return True if this adapter can convert a field-level spec.

        Defaults to ``self.can_adapt(raw_field)``. This method is used for
        field-level objects passed to ``add_field()`` or ``replace()``. If the
        current adapter cannot adapt the field, other adapters will be
        checked. In this way you can mix different field types (marshmallow
        and pydantic) in the same schema.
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
        :py:exc:`~ckan.lib.validation.SchemaAdapterError` if given an
        unsupported object.

        """


class NavlAdapter(SchemaAdapter):
    """Built-in adapter for classic CKAN navl dict schemas and validator lists."""

    name = "navl"

    @override
    def can_adapt(self, raw_schema: Any) -> bool:
        return isinstance(raw_schema, Mapping)

    @override
    def can_adapt_field(self, raw_field: Any) -> bool:
        return isinstance(raw_field, (Mapping, list, tuple, str)) or (
            callable(raw_field) and not isinstance(raw_field, type)
        )

    @override
    def to_node(self, raw_schema: Any) -> SchemaNode:
        if isinstance(raw_schema, Mapping):
            return self._adapt_dict(raw_schema)

        if isinstance(raw_schema, (list, tuple)):
            return self._adapt_validator_list(list(raw_schema))

        if isinstance(raw_schema, str) or (
            callable(raw_schema) and not isinstance(raw_schema, type)
        ):
            return self._adapt_validator_list([raw_schema])

        raise SchemaAdapterError(
            f"NavlAdapter cannot adapt {type(raw_schema).__name__}"
        )

    def _adapt_dict(self, raw_dict: Mapping[str, Any]) -> ObjectNode:
        """Convert a classic navl dict schema into an ObjectNode tree."""
        obj = ObjectNode(
            unknown="collect",
            metadata={"navl_schema_keys": list(raw_dict.keys())},
        )
        for key, spec in raw_dict.items():
            if key == "__before":
                hooks = self._as_list(spec)
                if all(is_tree_validator(v) for v in hooks):
                    obj.before_validators.extend(hooks)
                else:
                    obj.before_validators.append(_wrap_navl_hook(hooks, "__before"))

            elif key == "__after":
                hooks = self._as_list(spec)
                if all(is_tree_validator(v) for v in hooks):
                    obj.after_validators.extend(hooks)
                else:
                    obj.after_validators.append(_wrap_navl_hook(hooks, "__after"))

            elif key == "__extras":
                self._apply_extras_spec(obj, self._as_list(spec))

            elif key == "__junk":
                # Tree engine saves all unknown structures to ``__extras`` via
                # ``unknown`` policy; ignore legacy ``__junk`` entries.
                continue

            else:
                obj.fields[key] = self._adapt_field_spec(spec)

        return obj

    def _adapt_field_spec(self, spec: Any) -> SchemaNode:
        """Convert a classic navl field spec into a SchemaNode."""
        if isinstance(spec, Mapping):
            # Classic navl edge case: nested dict means a list of dicts.
            return ListNode(
                item=self._adapt_dict(spec),
                required=False,
                before_validators=[_navl_require_list_of_dicts],
                metadata={"drop_empty_items": True},
            )

        if isinstance(spec, SchemaNode):
            return spec.clone()

        if isinstance(getattr(spec, "root", None), ObjectNode) and callable(
            getattr(spec, "validate", None)
        ):
            return spec.root.clone()

        if isinstance(spec, type):
            raise SchemaAdapterError(f"NavlAdapter cannot adapt class {spec.__name__}")

        return self._adapt_validator_list(self._as_list(spec))

    def _apply_extras_spec(
        self, obj: ObjectNode, validators: list[ValidatorSpec]
    ) -> None:
        """Apply a classic navl ``__extras`` spec to an ObjectNode.

        The spec can be a list of validators, or a single string like "ignore"
        or "keep_extras".
        """
        if validators == [navl_validators.ignore] or validators == ["ignore"]:
            obj.unknown = "ignore"

        elif validators == [navl_validators.keep_extras] or validators == [
            "keep_extras"
        ]:
            obj.unknown = "keep"

        else:
            obj.unknown = list(validators)

    def _adapt_validator_list(self, validators: Sequence[ValidatorSpec]) -> FieldNode:
        """Convert a classic navl list of validators into a FieldNode."""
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
            # LEGACY(4-arg): unknown leading validator may be a 4-arg missing
            # handler (e.g. default(), convert_from_extras).
            pass_missing_to_validators=True,
        )

    @staticmethod
    def _as_list(spec: Any) -> list[ValidatorSpec]:
        if isinstance(spec, (list, tuple)):
            return list(spec)
        return [spec]


def collect_adapters() -> dict[str, SchemaAdapter]:
    result: dict[str, SchemaAdapter] = {}
    for plugin in p.PluginImplementations(p.IValidationSchema):
        for adapter in plugin.get_validation_schema_adapters():
            key = (
                adapter.name
                or f"{type(adapter).__module__}.{type(adapter).__qualname__}"
            )
            result[key] = adapter
    adapter = NavlAdapter()
    result[adapter.name] = adapter
    return result


adapters: Registry[SchemaAdapter, str] = Registry(collector=collect_adapters)


def get_schema_adapters() -> list[SchemaAdapter]:
    """Return all registered adapters (plugin adapters first, then built-in navl)."""
    if not adapters:
        adapters.collect()
    return list(adapters.members.values())
