""" Tracking models

Tracking functionality used to be implemented in core CKAN and it was
later moved to an extension during the development of CKAN 2.11.

Even when tracking models are defined here, the tables are still
being created in the database by core CKAN db migrations. This is not
ideal but it has been done this way to avoid breaking existing
installations.

If you are looking for the database migrations, you can find them in
the core CKAN folder:
ckan/migrations/versions/057_660a5aae527e_tracking.py
"""
from __future__ import annotations

import datetime
import sqlalchemy as sa
from typing import Any
from sqlalchemy import types, text, Index
from sqlalchemy.orm import Mapped, mapped_column

import ckan.model.meta as meta
import ckan.model.domain_object as domain_object


__all__ = ['TrackingSummary', 'TrackingRaw']


@meta.registry.mapped_as_dataclass(eq=False)
class TrackingRaw(domain_object.DomainObject):
    __tablename__ = "tracking_raw"

    __table_args__ = (
        Index('tracking_raw_access_timestamp', 'access_timestamp'),
        Index('tracking_raw_user_key', 'user_key'),
        Index('tracking_raw_url', 'url'),
    )

    user_key: Mapped[str] = mapped_column(
        types.Unicode(100), nullable=False, primary_key=True
    )
    url: Mapped[str] = mapped_column(
        types.UnicodeText, nullable=False, primary_key=True
    )
    tracking_type: Mapped[str] = mapped_column(types.Unicode(10), nullable=False)
    access_timestamp: Mapped[datetime.datetime] = mapped_column(
        primary_key=True,
        default_factory=datetime.datetime.now
    )


    @classmethod
    def get(cls, **kw: Any) -> TrackingRaw | None:
        """Get tracking raw entry."""
        query = meta.Session.query(cls).autoflush(False)
        return query.filter_by(**kw).first()

    @classmethod
    def create(cls, **kw: Any) -> TrackingRaw:
        """Create a new tracking raw entry."""
        obj = cls(**kw)
        meta.Session.add(obj)
        meta.Session.commit()
        return obj


@meta.registry.mapped_as_dataclass(eq=False)
class TrackingSummary(domain_object.DomainObject):
    __tablename__ = "tracking_summary"
    __table_args__ = (
        Index('tracking_summary_url', 'url'),
        Index('tracking_summary_package_id', "package_id"),
        Index('tracking_summary_date', 'tracking_date'),
        Index(
            'tracking_summary_package_id_date',
            'package_id',
            sa.column('tracking_date').desc(),
        )

    )

    url: Mapped[str] = mapped_column(
        types.UnicodeText, nullable=False, primary_key=True
    )
    package_id: Mapped[str | None] = mapped_column(types.UnicodeText)
    tracking_type: Mapped[str] = mapped_column(types.Unicode(10), nullable=False)
    count: Mapped[int] = mapped_column(types.Integer, nullable=False)
    running_total: Mapped[int] = mapped_column(
        types.Integer, nullable=False, server_default="0"
    )
    recent_views: Mapped[int] = mapped_column(
        types.Integer, nullable=False, server_default="0"
    )
    tracking_date: Mapped[datetime.date] = mapped_column(
        types.Date,
        nullable=True,
        default_factory=datetime.date.today
    )

    @classmethod
    def get(cls, **kw: Any) -> TrackingSummary | None:
        obj = meta.Session.query(cls).autoflush(False)
        return obj.filter_by(**kw).first()

    @classmethod
    def create(cls, **kwargs: Any) -> TrackingSummary:
        obj = cls(**kwargs)
        meta.Session.add(obj)
        meta.Session.commit()
        return obj

    @classmethod
    def update(cls, filters: dict[str, Any],
               **kwargs: Any) -> TrackingSummary | None:
        obj = meta.Session.query(cls).filter_by(**filters).first()
        if obj:
            for key, value in kwargs.items():
                setattr(obj, key, value)
            meta.Session.commit()
        return obj

    @classmethod
    def get_for_package(cls, package_id: str) -> dict[str, int]:
        obj = meta.Session.query(cls).autoflush(False)
        obj = obj.filter_by(package_id=package_id)
        data = obj.order_by(text('tracking_date desc')).first()
        if data:
            return {'total': data.running_total, 'recent': data.recent_views}

        return {'total': 0, 'recent': 0}

    @classmethod
    def get_for_resource(cls, url: str) -> dict[str, int]:
        obj = meta.Session.query(cls).autoflush(False)
        data = obj.filter_by(url=url).\
            order_by(text('tracking_date desc')).\
            first()
        if data:
            return {'total': data.running_total, 'recent': data.recent_views}

        return {'total': 0, 'recent': 0}
