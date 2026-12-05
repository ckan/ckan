from __future__ import annotations

import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column
from typing_extensions import Annotated, ClassVar

import ckan.model.meta as meta

text = Annotated[str, mapped_column(sa.UnicodeText)]


@meta.registry.mapped_as_dataclass(eq=False)
class Dashboard:
    """Saved data used for the user's dashboard."""

    __table__: ClassVar[sa.Table]
    __tablename__ = "dashboard"

    user_id: Mapped[text] = mapped_column(
        sa.ForeignKey("user.id", onupdate="CASCADE", ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
        default="",
    )
    activity_stream_last_viewed: Mapped[datetime.datetime] = mapped_column(
        sa.DateTime, nullable=False, default_factory=datetime.datetime.utcnow
    )
    email_last_sent: Mapped[datetime.datetime] = mapped_column(
        sa.DateTime, nullable=False, default_factory=datetime.datetime.utcnow
    )

    @classmethod
    def get(cls, user_id: str):
        """Return the Dashboard object for the given user_id.

        If there's no dashboard row in the database for this user_id, a fresh
        one will be created and returned.

        """
        query = meta.Session.query(cls)
        query = query.filter(Dashboard.user_id == user_id)
        return query.first()


dashboard_table = Dashboard.__table__
