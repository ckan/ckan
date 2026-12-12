from __future__ import annotations

import inspect
from functools import wraps
from typing import Any, TypeAlias
from file_keeper import Registry

import ckan.authz as authz
import ckan.plugins as p
from ckan import types

from .adapters import (
    NavlAdapter,
    SchemaAdapter,
    SchemaAdapterError,
    adapt_node,
    adapt_schema,
    get_schema_adapters,
)
from .nodes import (
    Condition,
    FieldContext,
    FieldNode,
    FieldPath,
    ListNode,
    ObjectNode,
    PathSegment,
    SchemaNode,
    TreeValidatorFn,
    UnknownPolicy,
    ValidatorSpec,
    is_tree_validator,
    tree_validator,
    validate_tree,
)
from .schema import FieldHandle, SchemaPath, ValidationSchema

__all__ = [
    "Condition",
    "FieldContext",
    "FieldHandle",
    "FieldNode",
    "FieldPath",
    "ListNode",
    "NavlAdapter",
    "NormalizedKey",
    "ObjectNode",
    "PathSegment",
    "SchemaAdapter",
    "SchemaAdapterError",
    "SchemaKey",
    "SchemaNode",
    "SchemaPath",
    "TreeValidatorFn",
    "UnknownPolicy",
    "UnknownSchema",
    "ValidationSchema",
    "ValidatorSpec",
    "adapt_node",
    "adapt_schema",
    "clear_schemas_cache",
    "get_schema",
    "get_schema_adapters",
    "is_tree_validator",
    "tree_validator",
    "validate_tree",
    "validator_args",
    "schemas",
]


SchemaKey: TypeAlias = str | tuple[str, str | None]
NormalizedKey: TypeAlias = tuple[str, str | None]


class UnknownSchema(KeyError):
    """Validation schema cannot be found."""


def validator_args(fn: types.ComplexSchemaFunc) -> types.PlainSchemaFunc:
    """Collect validator names from argument names and pass them to wrapped
    function.

    Example::

        @validator_args
        def schema_function(not_empty, ignore):
            return not_empty, ignore

        ne, ig = schema_function()
        assert ne is get_validator("not_empty")
        assert ig is get_validator("ignore")
    """
    from ckan.logic import get_validator

    args = inspect.signature(fn).parameters

    @wraps(fn)
    def wrapper():
        kwargs = {arg: get_validator(arg) for arg in args}
        return fn(**kwargs)

    return wrapper


def clear_schemas_cache() -> None:
    schemas.reset()


def _normalize_schema_key(key: SchemaKey) -> NormalizedKey:
    """Transform a schema key into a normalized tuple of (name, variant)."""
    if isinstance(key, tuple):
        name, variant = key
        return (name, variant or None)
    if ":" in key:
        name, variant = key.split(":", 1)
        return (name, variant or None)
    return (key, None)


def get_schema(
    name: str,
    variant: str | None = None,
    context: types.Context | None = None,
) -> ValidationSchema:
    """Resolve a named validation schema, optionally for a specific ``variant``.

    After instantiation and adaptation into a ``ValidationSchema``, all plugins
    implementing ``IValidationSchema.modify_validation_schema()`` are invoked
    in plugin order.
    """
    if not schemas:
        schemas.collect()

    if variant is None:
        name, variant = _normalize_schema_key(name)

    entry = schemas.get((name, variant))
    if not entry:
        raise UnknownSchema(f"Validation schema {name} (variant={variant}) not found")

    if isinstance(entry, ValidationSchema):
        schema = entry

    elif callable(entry) and all(
        not adapter.can_adapt(entry) for adapter in get_schema_adapters()
    ):
        schema = adapt_schema(entry())

    else:
        schema = adapt_schema(entry)

    for plugin in p.PluginImplementations(p.IValidationSchema):
        updated = plugin.modify_validation_schema(
            name, schema, variant=variant, context=context
        )
        if updated is not None:
            schema = adapt_schema(updated)

    return schema


def collect_schemas() -> dict[SchemaKey, Any]:
    import ckan.logic.schema as base_schemas
    import ckan.logic.schema.file as file_schemas

    from ckan.logic import NameConflict

    result = {}
    for name, fn in authz.get_local_functions(base_schemas):
        result[(name, None)] = fn

    for name, fn in authz.get_local_functions(file_schemas):
        result[(name, None)] = fn

    resolved_plugins: dict[NormalizedKey, str] = {}
    for plugin in p.PluginImplementations(p.IValidationSchema):
        for raw_key, entry in plugin.get_validation_schemas().items():
            key = _normalize_schema_key(raw_key)
            if key in resolved_plugins:
                raise NameConflict(
                    f"The validation schema {key!r} is already implemented "
                    f"in {resolved_plugins[key]!r}"
                )
            resolved_plugins[key] = plugin.name
            result[key] = entry
    return result


schemas = Registry(collector=collect_schemas)
