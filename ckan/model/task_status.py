from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import UniqueConstraint, types
from sqlalchemy.orm import Mapped, mapped_column
from typing_extensions import Annotated, ClassVar

import ckan.model.domain_object as domain_object
import ckan.model.meta as meta
import ckan.model.types as _types

__all__ = ["TaskStatus", "task_status_table"]

text = Annotated[str, mapped_column(types.UnicodeText)]


@meta.registry.mapped_as_dataclass(eq=False)
class TaskStatus(domain_object.DomainObject):
    __table__: ClassVar[sa.Table]
    __tablename__ = "task_status"
    __table_args__ = (UniqueConstraint("entity_id", "task_type", "key"),)

    id: Mapped[text] = mapped_column(
        primary_key=True, default_factory=_types.make_uuid
    )
    entity_id: Mapped[text] = mapped_column(nullable=False, default=None)
    entity_type: Mapped[text] = mapped_column(nullable=False, default=None)
    task_type: Mapped[text] = mapped_column(nullable=False, default=None)
    key: Mapped[text] = mapped_column(nullable=False, default=None)
    value: Mapped[text] = mapped_column(nullable=False, default=None)
    state: Mapped[text | None] = mapped_column(default=None)
    error: Mapped[text | None] = mapped_column(default=None)
    last_updated: Mapped[datetime] = mapped_column(
        types.DateTime, nullable=True, default=None, insert_default=datetime.now
    )

    @classmethod
    def get(cls, reference: str):
        """Returns a task status object referenced by its id."""
        if not reference:
            return None

        task = meta.Session.get(cls, reference)
        return task


task_status_table = TaskStatus.__table__
