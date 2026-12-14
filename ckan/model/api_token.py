from __future__ import annotations

import copy
import datetime
from secrets import token_urlsafe
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.mutable import MutableDict
from sqlalchemy.orm import Mapped, mapped_column, relationship
from typing_extensions import Annotated, ClassVar

from ckan.common import config
from ckan.model import DomainObject, User, meta

__all__ = ["ApiToken", "api_token_table"]

text = Annotated[str, mapped_column(sa.UnicodeText)]


def _make_token() -> str:
    nbytes = config.get("api_token.nbytes")
    return token_urlsafe(nbytes)


@meta.registry.mapped_as_dataclass(eq=False)
class ApiToken(DomainObject):
    __table__: ClassVar[sa.Table]
    __tablename__ = "api_token"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name="api_token_user_id_fkey"
        ),
    )

    user_id: Mapped[text | None] = mapped_column(default=None)
    name: Mapped[text | None] = mapped_column(default="Unnamed")
    id: Mapped[text] = mapped_column(primary_key=True, default_factory=_make_token)
    created_at: Mapped[datetime.datetime] = mapped_column(
        default=None,
        insert_default=datetime.datetime.utcnow, nullable=True
    )
    last_access: Mapped[datetime.datetime | None] = mapped_column(
        nullable=True, default=None
    )
    plugin_extras: Mapped[dict[str, Any] | None] = mapped_column(
        MutableDict.as_mutable(JSONB), default=None
    )

    owner: Mapped[User | None] = relationship(
        back_populates="api_tokens",
        init=False,
        compare=False,
    )

    @classmethod
    def get(cls, id: str | None):
        if not id:
            return None

        return meta.Session.get(cls, id)

    @classmethod
    def revoke(cls, id: str | None) -> bool:
        token = cls.get(id)
        if token:
            meta.Session.delete(token)
            meta.Session.commit()
            return True
        return False

    def touch(self, commit: bool = False) -> None:
        self.last_access = datetime.datetime.utcnow()
        if commit:
            meta.Session.commit()

    def set_extra(self, key: str, value: Any, commit: bool = False) -> None:
        extras = self.plugin_extras or {}
        extras[key] = value
        self.plugin_extras = copy.deepcopy(extras)
        if commit:
            meta.Session.commit()


api_token_table = ApiToken.__table__
