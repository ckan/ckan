from __future__ import annotations

import abc
import datetime as _datetime
from typing import Generic, Optional, Type, TypeVar

import sqlalchemy
import sqlalchemy.orm
from sqlalchemy.orm import Mapped, mapped_column
from typing_extensions import Annotated, ClassVar, Self

import ckan.model
import ckan.model.core as core
import ckan.model.domain_object as domain_object
import ckan.model.meta as meta
from ckan.types import Query


Follower = TypeVar("Follower", bound="ckan.model.User")
Followed = TypeVar(
    "Followed", "ckan.model.User", "ckan.model.Package", "ckan.model.Group"
)

text = Annotated[str, mapped_column(sqlalchemy.types.UnicodeText)]


@meta.registry.mapped_as_dataclass(eq=False)
class ModelFollowingModel(
        domain_object.DomainObject, Generic[Follower, Followed],
        abc.ABC,
):
    __abstract__ = True

    follower_id: Mapped[text] = mapped_column(default="")
    object_id: Mapped[str] = mapped_column(default="")
    datetime: Mapped[_datetime.datetime] = mapped_column(
        default_factory=_datetime.datetime.utcnow
    )

    @classmethod
    def _follower_class(cls) -> Type[Follower]:
        raise NotImplementedError()

    @classmethod
    def _object_class(cls) -> Type[Followed]:
        raise NotImplementedError()

    @classmethod
    def get(
        cls, follower_id: Optional[str], object_id: Optional[str]
    ) -> Optional[Self]:
        """Return a ModelFollowingModel object for the given follower_id and
        object_id, or None if no such follower exists.

        """
        query = cls._get(follower_id, object_id)
        following = cls._filter_following_objects(query)
        if len(following) == 1:
            return following[0]
        return None

    @classmethod
    def is_following(
        cls, follower_id: Optional[str], object_id: Optional[str]
    ) -> bool:
        """Return True if follower_id is currently following object_id, False
        otherwise.

        """
        return cls.get(follower_id, object_id) is not None

    @classmethod
    def followee_count(cls, follower_id: str) -> int:
        """Return the number of objects followed by the follower."""
        return cls._get_followees(follower_id).count()

    @classmethod
    def followee_list(cls, follower_id: Optional[str]) -> list[Self]:
        """Return a list of objects followed by the follower."""
        query = cls._get_followees(follower_id)
        followees = cls._filter_following_objects(query)
        return followees

    @classmethod
    def follower_count(cls, object_id: str) -> int:
        """Return the number of followers of the object."""
        return cls._get_followers(object_id).count()

    @classmethod
    def follower_list(cls, object_id: Optional[str]) -> list[Self]:
        """Return a list of followers of the object."""
        query = cls._get_followers(object_id)
        followers = cls._filter_following_objects(query)
        return followers

    @classmethod
    def _filter_following_objects(
        cls,
        query: Query[sqlalchemy.Row[tuple[Self, Follower, Followed]]],
    ) -> list[Self]:
        return [q[0] for q in query]

    @classmethod
    def _get_followees(
        cls, follower_id: Optional[str]
    ) -> Query[sqlalchemy.Row[tuple[Self, Follower, Followed]]]:
        return cls._get(follower_id)

    @classmethod
    def _get_followers(
        cls,
        object_id: Optional[str],
    ) -> Query[sqlalchemy.Row[tuple[Self, Follower, Followed]]]:
        return cls._get(None, object_id)

    @classmethod
    def _get(
        cls,
        follower_id: Optional[str] = None,
        object_id: Optional[str] = None,
    ) -> Query[sqlalchemy.Row[tuple[Self, Follower, Followed]]]:
        follower_alias = sqlalchemy.orm.aliased(cls._follower_class())
        object_alias = sqlalchemy.orm.aliased(cls._object_class())

        fid = follower_id or cls.follower_id
        oid = object_id or cls.object_id

        query = meta.Session.query(cls, follower_alias, object_alias).filter(
            sqlalchemy.and_(
                follower_alias.id == fid,
                cls.follower_id == follower_alias.id,
                cls.object_id == object_alias.id,
                follower_alias.state != core.State.DELETED,
                object_alias.state != core.State.DELETED,
                object_alias.id == oid,
            )
        )

        return query


@meta.registry.mapped_as_dataclass(eq=False)
class UserFollowingUser(
    ModelFollowingModel["ckan.model.User", "ckan.model.User"]
):
    """A many-many relationship between users.

    A relationship between one user (the follower) and another (the object),
    that means that the follower is currently following the object.

    """

    __table__: ClassVar[sqlalchemy.Table]
    __tablename__ = "user_following_user"

    follower_id: Mapped[text] = mapped_column(
        sqlalchemy.ForeignKey(
            "user.id", onupdate="CASCADE", ondelete="CASCADE"
        ),
        primary_key=True,
        nullable=False,
        default="",
    )
    object_id: Mapped[text] = mapped_column(
        sqlalchemy.ForeignKey(
            "user.id", onupdate="CASCADE", ondelete="CASCADE"
        ),
        primary_key=True,
        nullable=False,
        default="",
    )
    datetime: Mapped[_datetime.datetime] = mapped_column(
        nullable=False,
        default_factory=_datetime.datetime.utcnow,
    )

    @classmethod
    def _follower_class(cls):
        return ckan.model.User

    @classmethod
    def _object_class(cls):
        return ckan.model.User


user_following_user_table = UserFollowingUser.__table__


@meta.registry.mapped_as_dataclass(eq=False)
class UserFollowingDataset(
        ModelFollowingModel['ckan.model.User', 'ckan.model.Package']):
    """A many-many relationship between users and packages.

    A relationship between a user (the follower) and a package (the object),
    that means that the user is currently following the package.

    """

    __table__: ClassVar[sqlalchemy.Table]
    __tablename__ = "user_following_dataset"

    follower_id: Mapped[text] = mapped_column(
        sqlalchemy.ForeignKey(
            "user.id", onupdate="CASCADE", ondelete="CASCADE"
        ),
        primary_key=True,
        nullable=False,
        default="",
    )
    object_id: Mapped[text] = mapped_column(
        sqlalchemy.ForeignKey(
            "package.id", onupdate="CASCADE", ondelete="CASCADE"
        ),
        primary_key=True,
        nullable=False,
        default="",
    )
    datetime: Mapped[_datetime.datetime] = mapped_column(
        nullable=False,
        default_factory=_datetime.datetime.utcnow,
    )

    @classmethod
    def _follower_class(cls):
        return ckan.model.User

    @classmethod
    def _object_class(cls):
        return ckan.model.Package


user_following_dataset_table = UserFollowingDataset.__table__


@meta.registry.mapped_as_dataclass(eq=False)
class UserFollowingGroup(
    ModelFollowingModel["ckan.model.User", "ckan.model.Group"]
):
    """A many-many relationship between users and groups.

    A relationship between a user (the follower) and a group (the object),
    that means that the user is currently following the group.

    """

    __table__: ClassVar[sqlalchemy.Table]
    __tablename__ = "user_following_group"

    follower_id: Mapped[text] = mapped_column(
        sqlalchemy.ForeignKey(
            "user.id", onupdate="CASCADE", ondelete="CASCADE"
        ),
        primary_key=True,
        nullable=False,
        default="",
    )
    object_id: Mapped[text] = mapped_column(
        sqlalchemy.ForeignKey(
            "group.id", onupdate="CASCADE", ondelete="CASCADE"
        ),
        primary_key=True,
        nullable=False,
        default="",
    )
    datetime: Mapped[_datetime.datetime] = mapped_column(
        nullable=False,
        default_factory=_datetime.datetime.utcnow,
    )

    @classmethod
    def _follower_class(cls):
        return ckan.model.User

    @classmethod
    def _object_class(cls):
        return ckan.model.Group


user_following_group_table = UserFollowingGroup.__table__
