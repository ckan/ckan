from __future__ import annotations

from collections.abc import Iterable
from typing_extensions import override
import ckan.lib.validation as v
import ckan.plugins as p

from .adapter import MarshmallowAdapter


class MarshmallowSchemaPlugin(p.IValidationSchema, p.SingletonPlugin):
    """Registers the Marshmallow schema adapter with CKAN's validation engine."""
    @override
    def get_validation_schema_adapters(self) -> Iterable[v.SchemaAdapter]:
        return (MarshmallowAdapter(),)
