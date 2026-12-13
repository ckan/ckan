from __future__ import annotations

import inspect
from functools import wraps

from ckan import types

from .adapters import (
    SchemaAdapter,
    SchemaAdapterError,
    adapt_schema,
)
from .nodes import (
    FieldContext,
    FieldNode,
    ListNode,
    ObjectNode,
    SchemaNode,
    tree_validator,
)
from .schema import ValidationSchema, get_schema, schemas, SchemaKey, UnknownSchema

__all__ = [
    "FieldContext",
    "FieldNode",
    "ListNode",
    "ObjectNode",
    "SchemaAdapter",
    "SchemaAdapterError",
    "SchemaKey",
    "SchemaNode",
    "UnknownSchema",
    "ValidationSchema",
    "adapt_schema",
    "get_schema",
    "tree_validator",
    "validator_args",
    "schemas",
]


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
