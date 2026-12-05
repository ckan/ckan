from __future__ import annotations

from typing import Any, Annotated, ClassVar
from collections.abc import Collection
import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column


import ckan.model.domain_object as domain_object
import ckan.model.meta as meta
import ckan.model.types as _types

__all__ = ["ResourceView", "resource_view_table"]

text = Annotated[str, mapped_column(sa.types.UnicodeText)]


@meta.registry.mapped_as_dataclass(eq=False)
class ResourceView(domain_object.DomainObject):
    __table__: ClassVar[sa.Table]
    __tablename__ = "resource_view"
    __table_args__ = (sa.Index("idx_view_resource_id", "resource_id"),)

    id: Mapped[text] = mapped_column(
        primary_key=True, default_factory=_types.make_uuid
    )
    resource_id: Mapped[text] = mapped_column(
        sa.ForeignKey("resource.id", onupdate="CASCADE", ondelete="CASCADE"),
        nullable=True,
        default=None,
    )
    title: Mapped[text | None] = mapped_column(nullable=True, default=None)
    description: Mapped[text | None] = mapped_column(
        nullable=True, default=None
    )
    view_type: Mapped[text] = mapped_column(nullable=False, default=None)
    order: Mapped[int] = mapped_column(
        sa.types.Integer, nullable=False, default=0
    )
    config: Mapped[dict[str, Any]] = mapped_column(
        _types.JsonDictType, nullable=True, default_factory=dict
    )

    @classmethod
    def get(cls, reference: str):
        """Returns a ResourceView object referenced by its id."""
        if not reference:
            return None

        view = meta.Session.get(cls, reference)
        return view

    @classmethod
    def get_columns(cls) -> list[str]:
        return list(cls.__table__.columns.keys())

    @classmethod
    def get_count_not_in_view_types(
        cls, view_types: Collection[str]
    ) -> list[sa.Row[tuple[str, int]]]:
        """Returns the count of ResourceView not in the view types list"""
        view_type = cls.view_type
        query = (
            meta.Session.query(view_type, sa.func.count(cls.id))
            .group_by(view_type)
            .filter(sa.not_(view_type.in_(view_types)))
        )

        return query.all()

    @classmethod
    def delete_not_in_view_types(cls, view_types: Collection[str]) -> int:
        """Delete the Resource Views not in the received view types list"""
        query = meta.Session.query(cls).filter(
            sa.not_(cls.view_type.in_(view_types))
        )

        return query.delete(synchronize_session="fetch")

    @classmethod
    def delete_all(cls, view_types: Collection[str] | None = None) -> int:
        """Delete all Resource Views, or all of a particular type"""
        query = meta.Session.query(cls)

        if view_types:
            query = query.filter(cls.view_type.in_(view_types))

        return query.delete(synchronize_session="fetch")


resource_view_table = ResourceView.__table__
