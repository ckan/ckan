from __future__ import annotations

import datetime
from dataclasses import field
from typing import Any, Annotated, Callable, ClassVar, cast


from collections import OrderedDict
import sqlalchemy as sa
from sqlalchemy import orm
from sqlalchemy.orm import Mapped, mapped_column
from ckan.common import config
from sqlalchemy import types, ForeignKey, Index
from typing_extensions import override

import ckan.model.meta as meta
import ckan.model.core as core
import ckan.model.types as _types
import ckan.model.domain_object as domain_object

from .package import Package


__all__ = ['Resource', 'resource_table']

text = Annotated[str, mapped_column(types.UnicodeText)]

CORE_RESOURCE_COLUMNS = ['url', 'format', 'description', 'hash', 'name',
                         'resource_type', 'mimetype', 'mimetype_inner',
                         'size', 'created', 'last_modified',
                         'metadata_modified', 'cache_url',
                         'cache_last_updated', 'url_type']


@meta.registry.mapped_as_dataclass(eq=False)
class Resource(core.StatefulObjectMixin, domain_object.DomainObject):
    __table__: ClassVar[sa.Table]
    __tablename__ = "resource"
    __table_args__ = (
        Index("idx_package_resource_id", "id"),
        Index("idx_package_resource_package_id", "package_id"),
        Index("idx_package_resource_url", "url"),
    )

    url: Mapped[text] = mapped_column(
        nullable=False, doc="remove_if_not_provided", default=""
    )
    # XXX: format doc='remove_if_not_provided' makes lots of tests fail, fix tests?
    format: Mapped[text | None] = mapped_column(default="")
    description: Mapped[text | None] = mapped_column(
        doc="remove_if_not_provided", default=""
    )
    hash: Mapped[text | None] = mapped_column(default="")
    extras: Mapped[dict[str, Any]] = mapped_column(
        _types.JsonDictType, nullable=True, default_factory=dict
    )
    package_id: Mapped[text | None] = mapped_column(
        ForeignKey("package.id"), nullable=False, default=None
    )
    id: Mapped[text] = mapped_column(
        primary_key=True, default_factory=_types.make_uuid
    )
    position: Mapped[int] = mapped_column(
        types.Integer, nullable=True, default=None
    )
    name: Mapped[text | None] = mapped_column(default=None)
    resource_type: Mapped[text | None] = mapped_column(
        doc="remove_if_not_provided", default=None
    )
    mimetype: Mapped[text | None] = mapped_column(
        doc="remove_if_not_provided", default=None
    )
    mimetype_inner: Mapped[text | None] = mapped_column(
        doc="remove_if_not_provided", default=None
    )
    size: Mapped[int | None] = mapped_column(types.BigInteger, default=None)
    created: Mapped[datetime.datetime] = mapped_column(
        types.DateTime,
        nullable=True,
        default=None,
        insert_default=datetime.datetime.utcnow,
    )
    last_modified: Mapped[datetime.datetime | None] = mapped_column(
        types.DateTime, default=None
    )
    metadata_modified: Mapped[datetime.datetime] = mapped_column(
        types.DateTime,
        nullable=True,
        default_factory=datetime.datetime.utcnow,
    )
    cache_url: Mapped[text | None] = mapped_column(default=None)
    cache_last_updated: Mapped[datetime.datetime | None] = mapped_column(
        types.DateTime, default=None
    )
    url_type: Mapped[text | None] = mapped_column(default=None)
    state: Mapped[text] = mapped_column(
        nullable=True, default=core.State.ACTIVE
    )

    package: Mapped[Package] = orm.relationship(
        Package,
        back_populates="resources_all",
        init=False,
        compare=False,
    )

    extra_columns: ClassVar[list[str] | None] = None
    url_changed: bool | None = field(init=False, default=None)

    def __init__(
        self,
        url: str = "",
        format: str = "",
        description: str = "",
        hash: str = "",
        extras: dict[str, Any] | None = None,
        package_id: str | None = None,
        **kwargs: Any,
    ) -> None:
        self.id = kwargs.pop("id", None) or _types.make_uuid()
        self.url = url
        self.format = format
        self.description = description
        self.hash = hash
        self.package_id = package_id
        self.position = kwargs.pop("position", None)
        self.state = kwargs.pop("state", core.State.ACTIVE)
        # The base columns historically defaulted to empty strings
        # not None (Null). This is why they are separate here.
        base_columns = ["url", "format", "description", "hash"]
        for key in set(CORE_RESOURCE_COLUMNS) - set(base_columns):
            setattr(self, key, kwargs.pop(key, None))
        self.extras = extras or {}
        extra_columns = self.get_extra_columns()
        for field in extra_columns:
            value = kwargs.pop(field, None)
            if value is not None:
                setattr(self, field, value)
        if kwargs:
            raise TypeError("unexpected keywords %s" % kwargs)

    @override
    def as_dict(self, core_columns_only: bool=False) -> dict[str, Any]:
        _dict: dict[str, Any] = OrderedDict()
        cols = self.get_columns()
        if not core_columns_only:
            cols = ['id'] + cols + ['position']
        for col in cols:
            value = getattr(self, col)
            if isinstance(value, datetime.datetime):
                value = value.isoformat()
            _dict[col] = value
        if self.extras:
            for k, v in self.extras.items():
                _dict[k] = v
        if self.package_id and not core_columns_only:
            _dict["package_id"] = self.package_id
        return _dict

    def get_package_id(self):
        '''Returns the package id for a resource. '''
        return self.package_id

    @classmethod
    def get(cls, reference: str):
        '''Returns a resource object referenced by its name or id.'''
        if not reference:
            return None

        resource = meta.Session.get(cls, reference)
        if resource is None:
            resource = cls.by_name(reference)
        return resource

    @classmethod
    def get_columns(cls, extra_columns: bool=True) -> list[str]:
        '''Returns the core editable columns of the resource.'''
        if extra_columns:
            return CORE_RESOURCE_COLUMNS + cls.get_extra_columns()
        else:
            return CORE_RESOURCE_COLUMNS

    @classmethod
    def get_extra_columns(cls) -> list[str]:
        if cls.extra_columns is None:
            cls.extra_columns = cast(
                "list[str]",
                config["ckan.extra_resource_fields"]
            )
            for field in cls.extra_columns:
                setattr(cls, field, DictProxy(field, 'extras'))
        assert cls.extra_columns is not None
        return cls.extra_columns

    def related_packages(self) -> list[Package]:
        return [self.package]


resource_table = Resource.__table__


def resource_identifier(obj: Resource) -> str:
    return obj.id


class DictProxy(object):

    def __init__(
            self,
            target_key: str, target_dict: Any,
            data_type: Callable[[Any], Any] = str):
        self.target_key = target_key
        self.target_dict = target_dict
        self.data_type = data_type

    def __get__(self, obj: Any, type: Any):

        if not obj:
            return self

        proxied_dict = getattr(obj, self.target_dict)
        if proxied_dict:
            return proxied_dict.get(self.target_key)

    def __set__(self, obj: Any, value: Any):

        proxied_dict = getattr(obj, self.target_dict)
        if proxied_dict is None:
            proxied_dict = {}
            setattr(obj, self.target_dict, proxied_dict)

        proxied_dict[self.target_key] = self.data_type(value)

    def __delete__(self, obj: Any):

        proxied_dict = getattr(obj, self.target_dict)
        proxied_dict.pop(self.target_key)
