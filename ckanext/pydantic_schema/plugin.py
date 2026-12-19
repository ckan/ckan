from __future__ import annotations

from collections.abc import Iterable
from typing_extensions import override
import ckan.lib.validation as v
import ckan.plugins as p

from .adapter import PydanticAdapter


class PydanticSchemaPlugin(p.IValidationSchema, p.SingletonPlugin):
    """Registers the Pydantic v2 schema adapter with CKAN's validation engine."""
    @override
    def get_validation_schema_adapters(self) -> Iterable[v.SchemaAdapter]:
        return (PydanticAdapter(),)
