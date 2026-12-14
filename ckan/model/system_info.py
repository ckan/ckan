"""
The system_info table and SystemInfo mapped class store runtime-editable
configuration options.

For more details, check :doc:`maintaining/configuration`.
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import types
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Mapped, mapped_column
from typing_extensions import Annotated, ClassVar

import ckan.model.core as core
import ckan.model.domain_object as domain_object
import ckan.model.meta as meta

__all__ = [
    "system_info_table",
    "SystemInfo",
    "get_system_info",
    "set_system_info",
    "delete_system_info",
]

text = Annotated[str, mapped_column(types.UnicodeText)]


@meta.registry.mapped_as_dataclass(eq=False)
class SystemInfo(core.StatefulObjectMixin, domain_object.DomainObject):
    __table__: ClassVar[sa.Table]
    __tablename__ = "system_info"

    key: Mapped[str] = mapped_column(
        types.Unicode(100), unique=True, nullable=False, default=""
    )
    value: Mapped[text | None] = mapped_column(default=None)
    state: Mapped[text] = mapped_column(
        default=core.State.ACTIVE, nullable=False
    )
    id: Mapped[int] = mapped_column(
        types.Integer(), primary_key=True, nullable=False, init=False
    )

    def __post_init__(self) -> None:
        if self.value is not None:
            self.value = str(self.value)


system_info_table = SystemInfo.__table__


def get_system_info(key: str, default: str | None = None):
    """ get data from system_info table """
    try:
        obj = meta.Session.query(SystemInfo).filter_by(key=key).first()
        meta.Session.commit()
        if obj:
            return obj.value
    except ProgrammingError:
        meta.Session.rollback()
    return default


def delete_system_info(key: str) -> None:
    """ delete data from system_info table """
    obj = meta.Session.query(SystemInfo).filter_by(key=key).first()
    if obj:
        meta.Session.delete(obj)
        meta.Session.commit()


def set_system_info(key: str, value: str) -> bool:
    """ save data in the system_info table """
    obj = None
    obj = meta.Session.query(SystemInfo).filter_by(key=key).first()
    if obj and obj.value == str(value):
        return False
    if not obj:
        obj = SystemInfo(key, value)
    else:
        obj.value = str(value)

    meta.Session.add(obj)
    meta.Session.commit()
    return True
