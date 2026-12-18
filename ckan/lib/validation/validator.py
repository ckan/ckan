from __future__ import annotations

import importlib
import inspect
import logging
from functools import wraps
from types import ModuleType
from typing import Any, Callable

from file_keeper import Registry

import ckan.plugins as p
from ckan import types

from .exc import UnknownValidator

log = logging.getLogger(__name__)


def _get_local_functions(module: ModuleType) -> list[tuple[str, Callable[..., Any]]]:
    """Collect all functions defined in the given module, excluding private ones."""
    return inspect.getmembers(
        module,
        lambda fn: (
            inspect.isfunction(fn)
            and inspect.getmodule(fn) is module
            and not fn.__name__.startswith("_")
        ),
    )


def _import_module_functions(module_path: str) -> dict[str, Callable[..., Any]]:
    """Import a module by its path and return a dictionary of its local functions."""
    module = importlib.import_module(module_path)
    return dict(_get_local_functions(module))


def collect_validators() -> dict[str, types.Validator | types.ValidatorFactory]:
    """Collect all validator functions from specified modules and plugins."""
    result: dict[str, types.Validator | types.ValidatorFactory] = {}
    for module_path in (
        "ckan.lib.navl.validators",
        "ckan.logic.validators",
        "ckan.logic.converters",
    ):
        result.update(_import_module_functions(module_path))

    result["OneOf"] = result["one_of"]

    for plugin in p.PluginImplementations(p.IValidators):
        result.update(plugin.get_validators())

    return result


validators: Registry[types.Validator | types.ValidatorFactory, str] = Registry(
    collector=collect_validators
)


def get_validator(validator: str) -> types.Validator | types.ValidatorFactory:
    """Return a validator function by name.

    :param validator: the name of the validator function to return,
        eg. ``'package_name_exists'``
    :type validator: string

    :raises: :py:exc:`~ckan.plugins.toolkit.UnknownValidator` if the named
        validator is not found

    :returns: the named validator function
    :rtype: ``types.FunctionType``
    """
    if not validators:
        validators.collect()

    try:
        return validators[validator]
    except KeyError:
        raise UnknownValidator(f"Validator `{validator}` does not exist")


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
    args = inspect.signature(fn).parameters

    @wraps(fn)
    def wrapper():
        kwargs = {arg: get_validator(arg) for arg in args}
        return fn(**kwargs)

    return wrapper
