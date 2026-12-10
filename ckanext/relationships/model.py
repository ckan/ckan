"""Package relationship model.

Relationship functionality used to be implemented in core CKAN and was later
moved to an extension.

Historical core migrations create the original table. The relationships
extension migrations also support databases initialized without the plugin.
"""

from __future__ import annotations

from typing import Any, ClassVar, TypeAlias, Literal

import sqlalchemy as sa
from sqlalchemy import Column, ForeignKey, Table, orm, types
from typing_extensions import Self, override

import ckan.lib.dictization as d
import ckan.model.types as _types
from ckan import model
from ckan.model import core, domain_object, meta
from ckan.plugins import toolkit as tk
from ckan.types import Context


__all__ = ["PackageRelationship", "package_relationship_table"]

Mapped = orm.Mapped
PrintableRelationship: TypeAlias = "tuple[model.Package, str, str | None]"


class PackageRelationship(
    core.StatefulObjectMixin, domain_object.DomainObject, tk.BaseModel
):
    """The rule with PackageRelationships is that they are stored in the model
    always as the "forward" relationship - i.e. "child_of" but never
    as "parent_of". However, the model functions provide the relationships
    from both packages in the relationship and the type is swapped from
    forward to reverse accordingly, for meaningful display to the user.
    """

    __table__ = Table(
        "package_relationship",
        tk.BaseModel.metadata,
        Column("id", types.UnicodeText, primary_key=True, default=_types.make_uuid),
        Column(
            "subject_package_id",
            types.UnicodeText,
            ForeignKey("package.id", ondelete="CASCADE"),
        ),
        Column(
            "object_package_id",
            types.UnicodeText,
            ForeignKey("package.id", ondelete="CASCADE"),
        ),
        Column("type", types.UnicodeText),
        Column("comment", types.UnicodeText),
        Column("state", types.UnicodeText, default=core.State.ACTIVE),
        extend_existing=True,
    )

    id: Mapped[str]
    subject_package_id: Mapped[str]
    object_package_id: Mapped[str]
    type: Mapped[str]
    comment: Mapped[str]
    state: Mapped[str]

    subject: Mapped[model.Package] = orm.relationship(
        model.Package,
        primaryjoin=__table__.c["subject_package_id"] == model.Package.id,
    )
    object: Mapped[model.Package] = orm.relationship(
        model.Package,
        primaryjoin=__table__.c["object_package_id"] == model.Package.id,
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

    @override
    def as_dict(
        self,
        package: model.Package | None = None,
        ref_package_by: str = "name",
    ) -> dict[str, str]:
        """Returns full relationship info as a dict from the point of view
        of the given package if specified.
        e.g. {'subject': 'annakarenina',
              'type': 'depends_on',
              'object': 'warandpeace',
              'comment': 'Since 1843'}
        """
        subject_pkg = self.subject
        object_pkg = self.object
        relationship_type = self.type
        if package and package == object_pkg:
            subject_pkg = self.object
            object_pkg = self.subject
            relationship_type = self.forward_to_reverse_type(self.type)
        subject_ref: str = getattr(subject_pkg, ref_package_by)
        object_ref: str = getattr(object_pkg, ref_package_by)
        return {
            "subject": subject_ref,
            "type": relationship_type,
            "object": object_ref,
            "comment": self.comment,
        }

    @classmethod
    def get_forward_types(cls) -> list[str]:
        if not hasattr(cls, "fwd_types"):
            cls.fwd_types = [fwd for fwd, _rev in cls.types]
        assert cls.fwd_types is not None
        return cls.fwd_types

    @classmethod
    def get_reverse_types(cls) -> list[str]:
        if not hasattr(cls, "rev_types"):
            cls.rev_types = [rev for _fwd, rev in cls.types]
        assert cls.rev_types is not None
        return cls.rev_types

    @classmethod
    def get_all_types(cls) -> list[str]:
        if not hasattr(cls, "all_types"):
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
        assert False, f"Relationship {reverse_type} is not registered"

    @classmethod
    def forward_to_reverse_type(cls, forward_type: str) -> str:
        for fwd, rev in cls.types:
            if fwd == forward_type:
                return rev
        assert False, f"Relationship {forward_type} is not registered"

    @classmethod
    def reverse_type(cls, forward_or_reverse_type: str) -> str:
        for fwd, rev in cls.types:
            if fwd == forward_or_reverse_type:
                return rev
            if rev == forward_or_reverse_type:
                return fwd
        assert False, f"Relationship {forward_or_reverse_type} is not registered"

    @classmethod
    def _type_translations(cls):
        return [
            (tk._("depends on %s"), tk._("is a dependency of %s")),
            (tk._("derives from %s"), tk._("has derivation %s")),
            (tk._("links to %s"), tk._("is linked from %s")),
            (tk._("is a child of %s"), tk._("is a parent of %s")),
        ]

    @classmethod
    def make_type_printable(cls, type_: str) -> str:
        for i, rel_types in enumerate(cls.types):
            for j in range(2):
                if type_ == rel_types[j]:
                    return cls._type_translations()[i][j]
        raise TypeError(type_)

    @classmethod
    def add_relationship(
        cls,
        package: model.Package,
        type_: str,
        related_package: model.Package,
        comment: str = "",
    ) -> Self:
        """Creates a new relationship between package and related_package.
        It leaves the caller to commit the change.

        Raises KeyError if the type_ is invalid, or ValueError if the
        relationship is a self-relationship or already exists.
        """
        if package == related_package:
            raise ValueError(
                "Cannot create a relationship between a package and itself."
            )

        if type_ in cls.get_forward_types():
            subject = package
            object_ = related_package
        elif type_ in cls.get_reverse_types():
            rev_type = cls.reverse_to_forward_type(type_)
            assert rev_type
            type_ = rev_type
            subject = related_package
            object_ = package
        else:
            raise KeyError("Package relationship type: %r" % type_)

        rel = meta.Session.scalar(
            sa.select(cls)
            .where(cls.subject_package_id == subject.id)
            .where(
                cls.object_package_id == object_.id,
                cls.type == type_,
                cls.state == core.State.ACTIVE,
            )
        )
        if rel:
            rel.comment = comment

        else:
            rel = cls(
                subject=subject,
                object=object_,
                type=type_,
                comment=comment,
            )
            meta.Session.add(rel)

        return rel

    @classmethod
    def get_relationships(
        cls,
        package: model.Package,
        with_package: model.Package | None = None,
        type: str | None = None,
        active: bool = True,
        direction: Literal["both", "forward", "reverse"] = "both",
    ) -> list[Self]:
        """Returns relationships the given package has.
        Keeps stored type/ordering (not from pov of package).
        """
        forward_filters: list[Any] = [cls.subject == package]
        reverse_filters: list[Any] = [cls.object == package]
        if with_package:
            forward_filters.append(cls.object == with_package)
            reverse_filters.append(cls.subject == with_package)
        if active:
            forward_filters.append(cls.state == core.State.ACTIVE)
            reverse_filters.append(cls.state == core.State.ACTIVE)
        if type:
            forward_filters.append(cls.type == type)
            reverse_type = cls.reverse_type(type)
            reverse_filters.append(cls.type == reverse_type)
        q = meta.Session.query(cls)
        if direction == "both":
            q = q.filter(
                sa.or_(
                    sa.and_(*forward_filters),
                    sa.and_(*reverse_filters),
                )
            )
        elif direction == "forward":
            q = q.filter(sa.and_(*forward_filters))
        elif direction == "reverse":
            q = q.filter(sa.and_(*reverse_filters))
        return q.all()

    @classmethod
    def get_relationships_printable(
        cls, package: model.Package
    ) -> list[PrintableRelationship]:
        """Returns a list of tuples describing related packages, including
        non-direct relationships (such as siblings).
        """
        rel_list: list[PrintableRelationship] = []
        for rel in cls.get_relationships(package):
            if rel.subject == package:
                type_printable = cls.make_type_printable(rel.type)
                rel_list.append((rel.object, type_printable, rel.comment))
            else:
                type_ = cls.forward_to_reverse_type(rel.type)
                assert type_
                type_printable = cls.make_type_printable(type_)
                rel_list.append((rel.subject, type_printable, rel.comment))
        for rel_as_subject in cls.get_relationships(package, direction="forward"):
            if rel_as_subject.state != core.State.ACTIVE:
                continue
            parent_pkg = rel_as_subject.object
            for parent_rel_as_object in cls.get_relationships(
                parent_pkg, direction="reverse"
            ):
                if parent_rel_as_object.state != core.State.ACTIVE:
                    continue
                child_pkg = parent_rel_as_object.subject
                if (
                    child_pkg != package
                    and parent_rel_as_object.type == rel_as_subject.type
                    and child_pkg.state == core.State.ACTIVE
                ):
                    type_printable = tk._("has sibling %s")
                    rel_list.append((child_pkg, type_printable, None))
        return sorted(list(set(rel_list)))

    @classmethod
    def dictize_for_package(
        cls, package_id: str, context: Context | None = None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:

        ctx = context or Context()
        session = ctx.get("session") or meta.Session
        q = sa.select(cls).where(
            sa.or_(
                cls.subject_package_id == package_id,
                cls.object_package_id == package_id,
            )
        )
        if ctx.get("active", True):
            q = q.where(cls.state == core.State.ACTIVE)

        by_subject = []
        by_object = []
        for row in session.scalars(q):
            if row.subject_package_id == package_id:
                by_subject.append(row)
            if row.object_package_id == package_id:
                by_object.append(row)

        return (d.obj_list_dictize(by_subject, ctx), d.obj_list_dictize(by_object, ctx))


package_relationship_table = PackageRelationship.__table__
