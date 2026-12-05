from __future__ import annotations

from typing import Any, cast, Annotated, ClassVar

import sqlalchemy as sa
from sqlalchemy import ForeignKey, orm, types
from sqlalchemy.orm import Mapped, mapped_column
from typing_extensions import Self, override

import ckan.model.core as core
import ckan.model.domain_object as domain_object
import ckan.model.meta as meta
import ckan.model.package as _package
import ckan.model.types as _types
from ckan.types import Query

# i18n only works when this is run as part of pylons,
# which isn't the case for paster commands.
try:
    from ckan.common import _

    _()
except Exception:

    def _(*args: Any, **kwargs: Any) -> str:
        return args[0]


__all__ = ["PackageRelationship", "package_relationship_table"]

text = Annotated[str, mapped_column(types.UnicodeText)]


@meta.registry.mapped_as_dataclass(eq=False)
class PackageRelationship(
    core.StatefulObjectMixin, domain_object.DomainObject
):
    """The rule with PackageRelationships is that they are stored in the model
    always as the "forward" relationship - i.e. "child_of" but never
    as "parent_of". However, the model functions provide the relationships
    from both packages in the relationship and the type is swapped from
    forward to reverse accordingly, for meaningful display to the user."""

    __table__: ClassVar[sa.Table]
    __tablename__ = "package_relationship"

    subject: Mapped[_package.Package] = orm.relationship(
        _package.Package,
        foreign_keys="[PackageRelationship.subject_package_id]",
        back_populates="relationships_as_subject",
        cascade_backrefs=False,
        default=None,
    )
    object: Mapped[_package.Package] = orm.relationship(
        _package.Package,
        foreign_keys="[PackageRelationship.object_package_id]",
        back_populates="relationships_as_object",
        cascade_backrefs=False,
        default=None,
    )
    type: Mapped[text] = mapped_column(nullable=True, default=None)
    comment: Mapped[text] = mapped_column(nullable=True, default=None)
    state: Mapped[text] = mapped_column(
        nullable=True, default=core.State.ACTIVE
    )
    id: Mapped[text] = mapped_column(
        primary_key=True, default_factory=_types.make_uuid
    )
    subject_package_id: Mapped[text | None] = mapped_column(
        ForeignKey("package.id"), default=None
    )
    object_package_id: Mapped[text | None] = mapped_column(
        ForeignKey("package.id"), default=None
    )

    all_types: ClassVar[list[str] | None]
    fwd_types: ClassVar[list[str] | None]
    rev_types: ClassVar[list[str] | None]

    # List of (type, corresponding_reverse_type)
    # e.g. (A "depends_on" B, B has a "dependency_of" A)
    # don't forget to add specs to Solr's schema.xml
    types: ClassVar[list[tuple[str, str]]] = [
        ("depends_on", "dependency_of"),
        ("derives_from", "has_derivation"),
        ("links_to", "linked_from"),
        ("child_of", "parent_of"),
    ]

    types_printable: ClassVar[list[tuple[str, str]]] = [
        (_("depends on %s"), _("is a dependency of %s")),
        (_("derives from %s"), _("has derivation %s")),
        (_("links to %s"), _("is linked from %s")),
        (_("is a child of %s"), _("is a parent of %s")),
    ]

    inferred_types_printable: ClassVar[dict[str, str]] = {
        "sibling": _("has sibling %s")
    }

    @override
    def __repr__(self):
        return "<%sPackageRelationship %s %s %s>" % (
            "*" if cast(str, self.active) != core.State.ACTIVE else "",
            self.subject.name,
            self.type,
            self.object.name,
        )

    @override
    def as_dict(self, package: _package.Package|None=None, ref_package_by: str='id'):
        """Returns full relationship info as a dict from the point of view
        of the given package if specified.
        e.g. {'subject':u'annakarenina',
              'type':u'depends_on',
              'object':u'warandpeace',
              'comment':u'Since 1843'}"""
        subject_pkg = self.subject
        object_pkg = self.object
        relationship_type = self.type
        if package and package == object_pkg:
            subject_pkg = self.object
            object_pkg = self.subject
            relationship_type = self.forward_to_reverse_type(self.type)
        subject_ref: str = getattr(subject_pkg, ref_package_by)
        object_ref: str = getattr(object_pkg, ref_package_by)
        return {'subject':subject_ref,
                'type':relationship_type,
                'object':object_ref,
                'comment':self.comment}

    def as_tuple(self, package: _package.Package) -> tuple[str, _package.Package]:
        '''Returns basic relationship info as a tuple from the point of view
        of the given package with the object package object.
        e.g. rel.as_tuple(warandpeace) gives (u'depends_on', annakarenina)
        meaning warandpeace depends_on annakarenina.'''
        assert isinstance(package, _package.Package), package
        if self.subject == package:
            type_str = self.type
            other_package = self.object
        elif self.object == package:
            type_str = self.forward_to_reverse_type(self.type)
            other_package = self.subject
        else:
            # FIXME do we want a more specific error
            raise Exception('Package %s is not in this relationship: %s' % \
                             (package, self))
        return (type_str, other_package)

    @classmethod
    def by_subject(cls, package: _package.Package) -> Query[Self]:
        return meta.Session.query(cls).filter(cls.subject_package_id==package.id)

    @classmethod
    def by_object(cls, package: _package.Package) -> Query[Self]:
        return meta.Session.query(cls).filter(cls.object_package_id==package.id)

    @classmethod
    def get_forward_types(cls) -> list[str]:
        if not hasattr(cls, 'fwd_types'):
            cls.fwd_types = [fwd for fwd, _rev in cls.types]
        assert cls.fwd_types is not None
        return cls.fwd_types

    @classmethod
    def get_reverse_types(cls) -> list[str]:
        if not hasattr(cls, 'rev_types'):
            cls.rev_types = [rev for _fwd, rev in cls.types]
        assert cls.rev_types is not None
        return cls.rev_types

    @classmethod
    def get_all_types(cls) -> list[str]:
        if not hasattr(cls, 'all_types'):
            cls.all_types = []
            for fwd, rev in cls.types:
                cls.all_types.append(fwd)
                cls.all_types.append(rev)
        assert cls.all_types is not None
        return cls.all_types

    @classmethod
    def reverse_to_forward_type(cls, reverse_type: str) -> str:
        for fwd, rev in cls.types:
            if rev == reverse_type:
                return fwd
        assert False, f'Relationship {reverse_type} is not registered'

    @classmethod
    def forward_to_reverse_type(cls, forward_type: str) -> str:
        for fwd, rev in cls.types:
            if fwd == forward_type:
                return rev
        assert False, f'Relationship {forward_type} is not registered'

    @classmethod
    def reverse_type(cls, forward_or_reverse_type: str) -> str:
        for fwd, rev in cls.types:
            if fwd == forward_or_reverse_type:
                return rev
            if rev == forward_or_reverse_type:
                return fwd
        assert False, f'Relationship {forward_or_reverse_type} is not registered'

    @classmethod
    def make_type_printable(cls, type_: str) -> str:
        for i, types in enumerate(cls.types):
            for j in range(2):
                if type_ == types[j]:
                    return cls.types_printable[i][j]
        raise TypeError(type_)


package_relationship_table = PackageRelationship.__table__
