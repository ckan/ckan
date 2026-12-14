from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, ClassVar

import sqlalchemy as sa
from sqlalchemy import types
from sqlalchemy.orm import Mapped, mapped_column

import ckan.model.domain_object as domain_object
import ckan.model.meta as meta
import ckan.model.types as _types
from ckan.types import Query

if TYPE_CHECKING:
    from ckan.model import Tag

VOCABULARY_NAME_MIN_LENGTH = 2
VOCABULARY_NAME_MAX_LENGTH = 100

text = Annotated[str, mapped_column(types.UnicodeText)]


@meta.registry.mapped_as_dataclass(eq=False)
class Vocabulary(domain_object.DomainObject):
    __table__: ClassVar[sa.Table]
    __tablename__ = "vocabulary"

    name: Mapped[str] = mapped_column(
        types.Unicode(VOCABULARY_NAME_MAX_LENGTH),
        nullable=False,
        unique=True,
        default=None,
    )
    id: Mapped[text] = mapped_column(
        primary_key=True, default_factory=_types.make_uuid
    )

    @classmethod
    def get(cls, id_or_name: str):
        """Return a Vocabulary object referenced by its id or name, or
        None if there is no vocabulary with the given id or name."""
        query = meta.Session.query(Vocabulary)
        query = query.filter(Vocabulary.id == id_or_name)
        vocab = query.first()
        if vocab is None:
            vocab = Vocabulary.by_name(id_or_name)
        return vocab

    @property
    def tags(self) -> Query[Tag]:
        from ckan.model import tag

        query = meta.Session.query(tag.Tag)
        return query.filter(tag.Tag.vocabulary_id == self.id)


vocabulary_table = Vocabulary.__table__
