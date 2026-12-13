from __future__ import annotations

from typing import Any

from ckan.common import _


class Missing:
    def __str__(self) -> str:
        raise Invalid(_("Missing value"))

    def __int__(self) -> int:
        raise Invalid(_("Missing value"))

    def __complex__(self) -> complex:
        raise Invalid(_("Missing value"))

    def __long__(self) -> int:
        raise Invalid(_("Missing value"))

    def __float__(self) -> float:
        raise Invalid(_("Missing value"))

    def __oct__(self) -> str:
        raise Invalid(_("Missing value"))

    def __hex__(self) -> str:
        raise Invalid(_("Missing value"))

    def __len__(self) -> int:
        return 0


missing = Missing()


class DictizationError(Exception):
    error: str | None

    def __str__(self) -> str:
        if hasattr(self, "error") and self.error:
            return f"{self.__class__.__name__}: {self.error!r}"
        return self.__class__.__name__

    def __repr__(self) -> str:
        if hasattr(self, "error") and self.error:
            return f"<{self.__class__.__name__} {self.error!r}>"
        return f"<{self.__class__.__name__}>"


class Invalid(DictizationError):
    """Exception raised by some validator, converter and dictization functions
    when the given value is invalid.
    """

    error: str

    def __init__(self, error: str, key: Any = None) -> None:
        self.error = error


class DataError(DictizationError):
    error: str

    def __init__(self, error: str) -> None:
        self.error = error


class StopOnError(DictizationError):
    """Error to stop validations for a particular key."""


class SchemaAdapterError(TypeError):
    """Raised when a raw schema object cannot be adapted into Tree IR."""


class UnknownSchema(KeyError):
    """Validation schema cannot be found."""


class UnknownValidator(Exception):
    """Exception raised when a requested validator function cannot be found."""
