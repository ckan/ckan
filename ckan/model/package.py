# encoding: utf-8
from __future__ import annotations

from typing import (
    ClassVar, Iterable,
    Optional,
    TYPE_CHECKING,
    Any,
)

import datetime
import logging
from typing_extensions import Self

import sqlalchemy as sa
from sqlalchemy.sql import and_
from sqlalchemy import (orm, types, Column, Table, ForeignKey, Index,
                        CheckConstraint)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.mutable import MutableDict

from ckan.common import config

import ckan.model.meta as meta
import ckan.model.core as core
import ckan.model.license as _license
import ckan.model.types as _types
import ckan.model.domain_object as domain_object

from ckan.types import Query

if TYPE_CHECKING:
    from ckan.model import (
     Resource,
     PackageTag, Tag, Vocabulary,
     Group,
    )

Mapped = orm.Mapped

logger = logging.getLogger(__name__)

__all__ = ['Package', 'package_table', 'PackageMember', 'package_member_table',
           'PACKAGE_NAME_MAX_LENGTH', 'PACKAGE_NAME_MIN_LENGTH',
           'PACKAGE_VERSION_MAX_LENGTH',
           ]


PACKAGE_NAME_MAX_LENGTH: int = 100
PACKAGE_NAME_MIN_LENGTH: int = 2
PACKAGE_VERSION_MAX_LENGTH: int = 100


# Our Domain Object Tables
package_table = Table('package', meta.metadata,
    Column('id', types.UnicodeText, primary_key=True, default=_types.make_uuid),
    Column('name', types.Unicode(PACKAGE_NAME_MAX_LENGTH),
           nullable=False, unique=True),
    Column('title', types.UnicodeText, doc='remove_if_not_provided'),
    Column('version', types.Unicode(PACKAGE_VERSION_MAX_LENGTH),
           doc='remove_if_not_provided'),
    Column('url', types.UnicodeText, doc='remove_if_not_provided'),
    Column('author', types.UnicodeText, doc='remove_if_not_provided'),
    Column('author_email', types.UnicodeText, doc='remove_if_not_provided'),
    Column('maintainer', types.UnicodeText, doc='remove_if_not_provided'),
    Column('maintainer_email', types.UnicodeText, doc='remove_if_not_provided'),
    Column('notes', types.UnicodeText, doc='remove_if_not_provided'),
    Column('license_id', types.UnicodeText, doc='remove_if_not_provided'),
    Column('type', types.UnicodeText, default=u'dataset'),
    Column('owner_org', types.UnicodeText),
    Column('creator_user_id', types.UnicodeText),
    Column('metadata_created', types.DateTime, default=datetime.datetime.utcnow),
    Column('metadata_modified', types.DateTime, default=datetime.datetime.utcnow),
    Column('private', types.Boolean, default=False),
    Column('state', types.UnicodeText, default=core.State.ACTIVE),
    Column('plugin_data', MutableDict.as_mutable(JSONB)),
    Column('extras', MutableDict.as_mutable(JSONB), CheckConstraint(
        """
        jsonb_typeof(extras) = 'object' and
        not jsonb_path_exists(extras, '$.* ? (@.type() <> "string")')
        """,
        name='package_flat_extras',
    )),
    Index('idx_pkg_sid', 'id', 'state'),
    Index('idx_pkg_sname', 'name', 'state'),
    Index('idx_pkg_slname', sa.func.lower(sa.text("name::text")), 'state'),
    Index('idx_pkg_lname', sa.func.lower(sa.text("name::text"))),
    Index('idx_pkg_suname', sa.func.upper(sa.text("name::text")), 'state'),
    Index('idx_pkg_uname', sa.func.upper(sa.text("name::text"))),
    Index('idx_pkg_stitle', 'title', 'state'),
    Index('idx_package_creator_user_id', 'creator_user_id'),
)


package_member_table = Table(
    'package_member',
    meta.metadata,
    Column('package_id', ForeignKey('package.id'), primary_key=True),
    Column('user_id', ForeignKey('user.id'), primary_key = True),
    Column('capacity', types.UnicodeText, nullable=False),
    Column('modified', types.DateTime, default=datetime.datetime.utcnow,
           nullable=False),
)


## -------------------
## Mapped classes

class Package(core.StatefulObjectMixin,
              domain_object.DomainObject):
    id: Mapped[str]
    name: Mapped[str]
    title: Mapped[str]
    version: Mapped[str]
    url: Mapped[str]
    author: Mapped[str]
    author_email: Mapped[str]
    maintainer: Mapped[str]
    maintainer_email: Mapped[str]
    notes: Mapped[str]
    license_id: Mapped[str]
    type: Mapped[str]
    owner_org: Mapped[Optional[str]]
    creator_user_id: Mapped[str]
    metadata_created: Mapped[datetime.datetime]
    metadata_modified: Mapped[datetime.datetime]
    private: Mapped[bool]
    state: Mapped[str]
    plugin_data: Mapped[dict[str, Any]]
    extras: Mapped[dict[str, str]]

    package_tags: Mapped[list["PackageTag"]]

    resources_all: Mapped[list["Resource"]]

    _license_register: ClassVar['_license.LicenseRegister']

    text_search_fields: list[str] = ['name', 'title']

    @classmethod
    def search_by_name(cls, text_query: str) -> Query[Self]:
        return meta.Session.query(cls).filter(
            cls.name.contains(text_query.lower())
        )

    @classmethod
    def get(cls,
            reference: Optional[str],
            for_update: bool = False) -> Optional[Self]:
        '''Returns a package object referenced by its id or name.'''
        if not reference:
            return None

        pkg = meta.Session.get(
            cls,
            reference,
            with_for_update=for_update or None,
        )
        if not pkg:
            pkg = cls.by_name(reference, for_update=for_update)
        return pkg
    # Todo: Make sure package names can't be changed to look like package IDs?

    @property
    def resources(self) -> list["Resource"]:
        return [resource for resource in
                self.resources_all
                if resource.state != 'deleted']

    def related_packages(self) -> list[Self]:
        return [self]

    def add_resource(
            self, url: str, format: str=u'',
            description: str=u'', hash: str=u'', **kw: Any) -> None:
        from ckan.model import resource
        self.resources_all.append(resource.Resource(
            package_id=self.id,
            url=url,
            format=format,
            description=description,
            hash=hash,
            **kw)
        )

    def add_tag(self, tag: "Tag") -> None:
        import ckan.model as model
        if tag in self.get_tags(tag.vocabulary):
            return
        else:
            package_tag = model.PackageTag(self, tag)
            meta.Session.add(package_tag)


    def add_tags(self, tags: Iterable["Tag"]) -> None:
        for tag in tags:
            self.add_tag(tag)

    def add_tag_by_name(
            self, tag_name: str,
            vocab: Optional["Vocabulary"] = None, autoflush: bool=True):
        """Add a tag with the given name to this package's tags.

        By default the given tag_name will be searched for among the free tags
        (tags which do not belong to any vocabulary) only. If the optional
        argument `vocab` is given then the named vocab will be searched for the
        tag name instead.

        If no tag with the given name is found, one will be created. If the
        optional argument vocab is given and there is no tag with the given
        name in the given vocabulary, then a new tag will be created and added
        to the vocabulary.

        """
        from ckan.model.tag import Tag
        if not tag_name:
            return
        # Get the named tag.
        tag = Tag.by_name(tag_name, vocab=vocab, autoflush=autoflush)
        if not tag:
            # Tag doesn't exist yet, make a new one.
            if vocab:
                tag = Tag(name=tag_name, vocabulary_id=vocab.id)
            else:
                tag = Tag(name=tag_name)
        assert tag is not None
        self.add_tag(tag)

    def get_tags(self, vocab: Optional["Vocabulary"] = None) -> list["Tag"]:
        """Return a sorted list of this package's tags

        Tags are sorted by their names.

        """
        import ckan.model as model
        query: Query[model.Tag] = meta.Session.query(model.Tag)
        query: Query[model.Tag] = query.join(model.PackageTag)
        query = query.filter(model.PackageTag.tag_id == model.Tag.id)
        query = query.filter(model.PackageTag.package_id == self.id)
        query = query.filter(model.PackageTag.state == 'active')
        if vocab:
            query = query.filter(model.Tag.vocabulary_id == vocab.id)
        else:
            query = query.filter(model.Tag.vocabulary_id.is_(None))
        query = query.order_by(model.Tag.name)
        tags = query.all()
        return tags

    def remove_tag(self, tag: "Tag") -> None:
        import ckan.model as model
        query = meta.Session.query(model.PackageTag)
        query = query.filter(model.PackageTag.package_id == self.id)
        query = query.filter(model.PackageTag.tag_id == tag.id)
        package_tag = query.one()
        package_tag.delete()
        meta.Session.commit()

    def isopen(self) -> bool:
        if self.license and self.license.isopen():
            return True
        return False

    def as_dict(self, ref_package_by: str='name',
                ref_group_by: str='name') -> dict[str, Any]:
        _dict = domain_object.DomainObject.as_dict(self)
        # Set 'license' in _dict to cater for old clients.
        # Todo: Remove from Version 2?
        _dict['license'] = self.license.title if self.license else _dict.get('license_id', '')
        _dict['isopen'] = self.isopen()
        tags = [tag.name for tag in self.get_tags()]
        tags.sort() # so it is determinable
        _dict['tags'] = tags
        groups = [getattr(group, ref_group_by) for group in self.get_groups()]
        groups.sort()
        _dict['groups'] = groups
        _dict['extras'] = {key: value for key, value in self.extras.items()}
        _dict['resources'] = [res.as_dict(core_columns_only=False) \
                              for res in self.resources]
        site_url = config.get('ckan.site_url')
        if site_url:
            _dict['ckan_url'] = '%s/dataset/%s' % (site_url, self.name)
        _dict['metadata_modified'] = self.metadata_modified.isoformat() \
            if self.metadata_modified else None
        _dict['metadata_created'] = self.metadata_created.isoformat() \
            if self.metadata_created else None
        import ckan.lib.helpers as h
        _dict['notes_rendered'] = h.render_markdown(self.notes)
        _dict['type'] = self.type or u'dataset'
        return _dict

    #
    ## Licenses are currently integrated into the domain model here.

    @classmethod
    def get_license_register(cls) -> "_license.LicenseRegister":
        if not hasattr(cls, '_license_register'):
            cls._license_register = _license.LicenseRegister()
        return cls._license_register

    @classmethod
    def get_license_options(cls) -> list[tuple[str, str]]:
        register = cls.get_license_register()
        return [(l.title, l.id) for l in register.values()]

    def get_license(self) -> Optional["_license.License"]:
        if self.license_id:
            try:
                license: Optional['_license.License'] = self.get_license_register()[self.license_id]
            except KeyError:
                license = None
        else:
            license = None
        return license

    def set_license(self, license: Any) -> None:
        if isinstance(license, _license.License):
            self.license_id = license.id
        elif isinstance(license, dict):
            self.license_id = license['id']
        else:
            msg = "Value not a license object or entity: %s" % repr(license)
            raise Exception(msg)

    license = property(get_license, set_license)

    def is_in_group(self, group: "Group") -> bool:
        return group in self.get_groups()

    def get_groups(self, group_type: Optional[str]=None,
                   capacity: Optional[str]=None) -> list["Group"]:
        import ckan.model as model

        # Gets [ (group, capacity,) ...]
        pairs = model.Session.query(
            model.Group,model.Member.capacity
        ). join(
            model.Member,
            and_(
                model.Member.group_id == model.Group.id,
                model.Member.table_name == 'package'
            )
        ).join(
            model.Package, model.Package.id == model.Member.table_id
        ).filter(model.Member.state == 'active').filter(
            model.Member.table_id == self.id
        ).all()

        if group_type:
            pairs = [pair for pair in pairs if pair[0].type == group_type]

        groups = [group for (group, cap) in pairs if not capacity or cap == capacity]
        return groups


class PackageMember(domain_object.DomainObject):
    package_id: Mapped[str]
    user_id: Mapped[str]
    capacity: Mapped[str]
    modified: Mapped[datetime.datetime]


# import here to prevent circular import
from ckan.model import tag  # noqa: E402

meta.registry.map_imperatively(Package, package_table, properties={
    # delete-orphan on cascade does NOT work!
    # Why? Answer: because of way SQLAlchemy/our code works there are points
    # where PackageTag object is created *and* flushed but does not yet have
    # the package_id set (this cause us other problems ...). Some time later a
    # second commit happens in which the package_id is correctly set.
    # However after first commit PackageTag does not have Package and
    # delete-orphan kicks in to remove it!
    'package_tags':orm.relationship(
        tag.PackageTag, backref='package',
        cascade='all, delete', #, delete-orphan',
        cascade_backrefs=False
    )
})

meta.registry.map_imperatively(tag.PackageTag, tag.package_tag_table)

meta.registry.map_imperatively(PackageMember, package_member_table)
