from __future__ import annotations

from typing import Annotated, ClassVar

import sqlalchemy as sa
from sqlalchemy import (
    ForeignKey,
    Index,
    UniqueConstraint,
    types,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from typing_extensions import Self, override

import ckan  # this import is needed
import ckan.logic
import ckan.model
import ckan.model.core as core
import ckan.model.domain_object as domain_object
import ckan.model.meta as meta
import ckan.model.types as _types
import ckan.model.vocabulary as vocabulary
from ckan.types import Query

__all__ = [
    "tag_table",
    "package_tag_table",
    "Tag",
    "PackageTag",
    "MAX_TAG_LENGTH",
    "MIN_TAG_LENGTH",
]

MAX_TAG_LENGTH = 100
MIN_TAG_LENGTH = 2

text = Annotated[str, mapped_column(types.UnicodeText)]


@meta.registry.mapped_as_dataclass(eq=False)
class Tag(domain_object.DomainObject):
    __table__: ClassVar[sa.Table]
    __tablename__ = "tag"
    __table_args__ = (
        UniqueConstraint("name", "vocabulary_id"),
        Index("idx_tag_id", "id"),
        Index("idx_tag_name", "name"),
    )

    name: Mapped[str] = mapped_column(
        types.Unicode(MAX_TAG_LENGTH), nullable=False, default=""
    )
    vocabulary_id: Mapped[str | None] = mapped_column(
        types.Unicode(vocabulary.VOCABULARY_NAME_MAX_LENGTH),
        ForeignKey("vocabulary.id"),
        default=None,
    )
    id: Mapped[text] = mapped_column(
        primary_key=True, default_factory=_types.make_uuid
    )

    package_tags: Mapped[list["PackageTag"]] = relationship(
        "PackageTag",
        back_populates="tag",
        cascade="all, delete, delete-orphan",
        cascade_backrefs=False,
        init=False,
        compare=False,
    )
    vocabulary: Mapped[ckan.model.Vocabulary | None] = relationship(
        vocabulary.Vocabulary,
        order_by="Tag.name",
        init=False,
        compare=False,
    )

    # not stateful so same as purge
    @override
    def delete(self) -> None:
        self.purge()

    @classmethod
    def by_id(cls, tag_id: str, autoflush: bool = True):
        """Return the tag with the given id, or None.

        :param tag_id: the id of the tag to return
        :type tag_id: string

        :returns: the tag with the given id, or None if there is no tag with
            that id
        :rtype: ckan.model.tag.Tag

        """
        query = meta.Session.query(cls).filter(cls.id == tag_id)
        query = query.autoflush(autoflush)
        tag = query.first()
        return tag

    @classmethod
    @override
    def by_name(
        cls,
        name: str | None,
        autoflush: bool = True,
        for_update: bool = False,
        vocab: ckan.model.Vocabulary | None = None,
    ):
        """Return the tag with the given name, or None.

        By default only free tags (tags which do not belong to any vocabulary)
        are returned.

        If the optional argument ``vocab`` is given then only tags from that
        vocabulary are returned, or ``None`` if there is no tag with that name
        in that vocabulary.

        :param name: the name of the tag to return
        :type name: string
        :param vocab: the vocabulary to look in (optional, default: None)
        :type vocab: ckan.model.vocabulary.Vocabulary

        :returns: the tag object with the given id or name, or None if there is
            no tag with that id or name
        :rtype: ckan.model.tag.Tag

        """
        if vocab:
            query = (
                meta.Session.query(cls)
                .filter(cls.name == name)
                .filter(cls.vocabulary_id == vocab.id)
            )
        else:
            query = (
                meta.Session.query(cls)
                .filter(cls.name == name)
                .filter(cls.vocabulary_id.is_(None))
            )
        query = query.autoflush(autoflush)
        tag = query.first()
        return tag

    @classmethod
    def get(
        cls, tag_id_or_name: str, vocab_id_or_name: str | None = None
    ):
        """Return the tag with the given id or name, or None.

        By default only free tags (tags which do not belong to any vocabulary)
        are returned.

        If the optional argument ``vocab_id_or_name`` is given then only tags
        that belong to that vocabulary will be returned, and ``None`` will be
        returned if there is no vocabulary with that vocabulary id or name or
        if there is no tag with that tag id or name in that vocabulary.

        :param tag_id_or_name: the id or name of the tag to return
        :type tag_id_or_name: string
        :param vocab_id_or_name: the id or name of the vocabulary to look for
            the tag in
        :type vocab_id_or_name: string

        :returns: the tag object with the given id or name, or None if there is
            no tag with that id or name
        :rtype: ckan.model.tag.Tag

        """
        vocab = None
        if vocab_id_or_name:
            vocab = vocabulary.Vocabulary.get(vocab_id_or_name)
            if vocab is None:
                # The user specified an invalid vocab.
                return None

        tag = Tag.by_id(tag_id_or_name)
        if not tag:
            return Tag.by_name(tag_id_or_name, vocab=vocab)
        elif vocab and tag.vocabulary_id != vocab.id:
            return None
        return tag

    @classmethod
    def all(cls, vocab_id_or_name: str | None=None) -> Query[Self]:
        """Return all tags that are currently applied to any package.

        By default only free tags (tags which do not belong to any vocabulary)
        are returned. If the optional argument ``vocab_id_or_name`` is given
        then only tags from that vocabulary are returned.

        :param vocab_id_or_name: the id or name of the vocabulary to look in
            (optional, default: None)
        :type vocab_id_or_name: string

        :returns: a list of all tags that are currently applied to any package
        :rtype: list of ckan.model.tag.Tag objects

        """
        if vocab_id_or_name:
            vocab = vocabulary.Vocabulary.get(vocab_id_or_name)
            if vocab is None:
                # The user specified an invalid vocab.
                raise ckan.logic.NotFound(
                    "could not find vocabulary '%s'" % vocab_id_or_name
                )
            query = meta.Session.query(cls).filter(
                cls.vocabulary_id == vocab.id
            )
        else:
            subquery = (
                meta.Session.query(PackageTag)
                .filter(PackageTag.state == "active")
                .subquery()
            )

            query = (
                meta.Session.query(cls)
                .filter(cls.vocabulary_id.is_(None))
                .distinct()
                .join(subquery, cls.id == subquery.c.tag_id)
            )

        return query

    @property
    def packages(self) -> list["ckan.model.Package"]:
        """Return a list of all packages that have this tag, sorted by name.

        :rtype: list of ckan.model.package.Package objects

        """
        q: "Query[ckan.model.Package]" = meta.Session.query(ckan.model.Package)
        q = q.join(PackageTag)
        q = q.filter(ckan.model.PackageTag.tag_id == self.id)
        q = q.filter(ckan.model.Package.state == "active")
        q = q.order_by(ckan.model.Package.name)
        packages = q.all()
        return packages

    @override
    def __repr__(self) -> str:
        return "<Tag %s>" % self.name


@meta.registry.mapped_as_dataclass(eq=False)
class PackageTag(core.StatefulObjectMixin, domain_object.DomainObject):
    __table__: ClassVar[sa.Table]
    __tablename__ = "package_tag"
    __table_args__ = (
        Index("idx_package_tag_id", "id"),
        Index("idx_package_tag_pkg_id", "package_id"),
        Index("idx_package_tag_pkg_id_tag_id", "tag_id", "package_id"),
    )

    package: Mapped[ckan.model.Package | None] = relationship(
        "Package",
        back_populates="package_tags",
        cascade_backrefs=False,
        default=None,
    )
    tag: Mapped[Tag | None] = relationship(
        Tag,
        back_populates="package_tags",
        cascade_backrefs=False,
        default=None,
    )
    state: Mapped[text | None] = mapped_column(
        default=None, insert_default=core.State.ACTIVE
    )
    id: Mapped[text] = mapped_column(
        primary_key=True, default_factory=_types.make_uuid
    )
    package_id: Mapped[text | None] = mapped_column(
        ForeignKey("package.id"), default=None
    )
    tag_id: Mapped[text | None] = mapped_column(
        ForeignKey("tag.id"), default=None
    )

    @override
    def __repr__(self):
        assert self.package
        assert self.tag
        return "<PackageTag package=%s tag=%s>" % (
            self.package.name,
            self.tag.name,
        )

    def related_packages(self) -> list["ckan.model.Package"]:
        if self.package:
            return [self.package]
        return []


tag_table = Tag.__table__
package_tag_table = PackageTag.__table__
