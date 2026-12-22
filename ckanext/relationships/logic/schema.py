from __future__ import annotations

import ckan.plugins.toolkit as tk
from ckan.types import Schema, Validator, ValidatorFactory

from ..model import PackageRelationship


@tk.validator_args
def default_relationship_schema(
    ignore_missing: Validator,
    unicode_safe: Validator,
    not_empty: Validator,
    one_of: ValidatorFactory,
    ignore: Validator,
) -> Schema:
    return {
        "id": [ignore_missing, unicode_safe],
        "subject": [ignore_missing, unicode_safe],
        "object": [ignore_missing, unicode_safe],
        "type": [not_empty, one_of(PackageRelationship.get_all_types())],
        "comment": [ignore_missing, unicode_safe],
        "state": [ignore],
    }


@tk.validator_args
def default_create_relationship_schema(
    empty: Validator,
    not_empty: Validator,
    unicode_safe: Validator,
    package_id_or_name_exists: Validator,
) -> Schema:
    schema = default_relationship_schema()
    schema["id"] = [empty]
    schema["subject"] = [not_empty, unicode_safe, package_id_or_name_exists]
    schema["object"] = [not_empty, unicode_safe, package_id_or_name_exists]
    return schema


@tk.validator_args
def default_update_relationship_schema(
    ignore_missing: Validator,
    package_id_not_changed: Validator,
    not_empty: Validator,
    one_of: ValidatorFactory,
) -> Schema:
    schema = default_relationship_schema()
    schema["id"] = [ignore_missing, package_id_not_changed]
    schema["subject"] = [ignore_missing]
    schema["object"] = [ignore_missing]
    schema["type"] = [not_empty, one_of(PackageRelationship.get_all_types())]
    return schema


@tk.validator_args
def default_delete_relationship_schema(
    not_empty: Validator,
    unicode_safe: Validator,
    one_of: ValidatorFactory,
) -> Schema:
    return {
        "subject": [not_empty, unicode_safe],
        "object": [not_empty, unicode_safe],
        "type": [not_empty, one_of(PackageRelationship.get_all_types())],
    }


@tk.validator_args
def default_list_relationships_schema(
    not_empty: Validator,
    ignore_missing: Validator,
    ignore_empty: Validator,
    unicode_safe: Validator,
    one_of: ValidatorFactory,
) -> Schema:
    return {
        "id": [not_empty, unicode_safe],
        "id2": [ignore_missing, unicode_safe],
        "rel": [
            ignore_missing,
            ignore_empty,
            unicode_safe,
            one_of(PackageRelationship.get_all_types()),
        ],
    }
