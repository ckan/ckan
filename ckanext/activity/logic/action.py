# -*- coding: utf-8 -*-

from __future__ import annotations

import logging
import datetime
import json
from typing import Any, Optional

import sqlalchemy as sa
import ckan.plugins.toolkit as tk
from ckan import authz, model
from ckan.logic import validate
from ckan.types import Context, DataDict, ActionResult
import ckanext.activity.email_notifications as email_notifications
from ckan.lib.plugins import get_permission_labels

from . import schema
from ..model import activity as model_activity, activity_dict_save

log = logging.getLogger(__name__)


def _get_user_permission_labels(context: Context):
    if not authz.is_sysadmin(context.get("user")):
        return get_permission_labels().get_user_dataset_labels(
            context["auth_user_obj"]
        )
    else:
        return None


def _pop_activity_type_filters(
    data_dict: DataDict,
) -> tuple[Optional[list[str]], Optional[list[str]]]:
    """Remove the ``activity_types`` and ``exclude_activity_types`` filters
    from the data_dict and return them.

    Only one of them can be used in the same request.
    """
    activity_types = data_dict.pop("activity_types", None)
    exclude_activity_types = data_dict.pop("exclude_activity_types", None)

    if activity_types is not None and exclude_activity_types is not None:
        raise tk.ValidationError(
            {
                "activity_types": [
                    "Cannot be used together with `exclude_activity_types"
                ]
            }
        )

    return activity_types, exclude_activity_types


def send_email_notifications(
    context: Context, data_dict: DataDict
) -> ActionResult.SendEmailNotifications:
    """Send any pending activity stream notification emails to users.

    You must provide a sysadmin's API key/token in the Authorization header of
    the request, or call this action from the command-line via a `ckan notify
    send_emails ...` command.

    """
    tk.check_access("send_email_notifications", context, data_dict)

    if not tk.config.get("ckan.activity_streams_email_notifications"):
        raise tk.ValidationError(
            {
                "message": (
                    "ckan.activity_streams_email_notifications"
                    " is not enabled in config"
                )
            }
        )

    email_notifications.get_and_send_notifications_for_all_users()


def dashboard_mark_activities_old(
    context: Context, data_dict: DataDict
) -> ActionResult.DashboardMarkActivitiesOld:
    """Mark all the authorized user's new dashboard activities as old.

    This will reset
    :py:func:`~ckanext.activity.logic.action.dashboard_new_activities_count` to 0.

    """
    tk.check_access("dashboard_mark_activities_old", context, data_dict)
    user_obj = model.User.get(context["user"])
    assert user_obj
    user_id = user_obj.id
    dashboard = model.Dashboard.get(user_id)
    if dashboard:
        dashboard.activity_stream_last_viewed = datetime.datetime.utcnow()
    if not context.get("defer_commit"):
        model.repo.commit()


def activity_create(
    context: Context, data_dict: DataDict
) -> Optional[dict[str, Any]]:
    """Create a new activity stream activity.

    You must be a sysadmin to create new activities.

    :param user_id: the name or id of the user who carried out the activity,
        e.g. ``'seanh'``
    :type user_id: string
    :param object_id: the name or id of the object of the activity, e.g.
        ``'my_dataset'``
    :param activity_type: the type of the activity, this must be an activity
        type that CKAN knows how to render, e.g. ``'new package'``,
        ``'changed user'``, ``'deleted group'`` etc.
    :type activity_type: string
    :param data: any additional data about the activity
    :type data: dictionary

    :returns: the newly created activity
    :rtype: dictionary

    """

    tk.check_access("activity_create", context, data_dict)

    if not tk.config.get("ckan.activity_streams_enabled"):
        return

    # Any revision_id that the caller attempts to pass in the activity_dict is
    # ignored and removed here.
    if "revision_id" in data_dict:
        del data_dict["revision_id"]

    sch = context.get("schema") or schema.default_create_activity_schema()

    data, errors = tk.navl_validate(data_dict, sch, context)
    if errors:
        raise tk.ValidationError(errors)

    activity = activity_dict_save(data, context)

    if not context.get("defer_commit"):
        model.repo.commit()

    log.debug("Created '%s' activity", activity.activity_type)
    return model_activity.activity_dictize(activity, context)


@validate(schema.default_activity_list_schema)
@tk.side_effect_free
def user_activity_list(
    context: Context, data_dict: DataDict
) -> list[dict[str, Any]]:
    """Return a user's public activity stream.

    You must be authorized to view the user's profile.


    :param id: the id or name of the user
    :type id: string
    :param offset: where to start getting activity items from
        (optional, default: ``0``)
    :type offset: int
    :param limit: the maximum number of activities to return
        (optional, default: ``31`` unless set in site's configuration
        ``ckan.activity_list_limit``, upper limit: ``100`` unless set in
        site's configuration ``ckan.activity_list_limit_max``)
    :type limit: int
    :param after: After timestamp
        (optional, default: ``None``)
    :type after: int, str
    :param before: Before timestamp
        (optional, default: ``None``)
    :type before: int, str
    :param activity_types: A list of activity types to include in the response
    :type activity_types: list
    :param exclude_activity_types: A list of activity types to exclude from the
        response. Cannot be used together with ``activity_types``
    :type exclude_activity_types: list

    :rtype: list of dictionaries

    """
    # FIXME: Filter out activities whose subject or object the user is not
    # authorized to read.
    activity_types, exclude_activity_types = _pop_activity_type_filters(
        data_dict
    )
    tk.check_access("user_activity_list", context, data_dict)

    user_ref = data_dict.get("id")  # May be user name or id.
    user = model.User.get(user_ref)
    if user is None:
        raise tk.ObjectNotFound()

    offset = data_dict.get("offset", 0)
    limit = data_dict["limit"]  # defaulted, limited & made an int by schema
    after = data_dict.get("after")
    before = data_dict.get("before")

    activity_objects = model_activity.user_activity_list(
        user.id,
        limit=limit,
        offset=offset,
        after=after,
        before=before,
        activity_types=activity_types,
        exclude_activity_types=exclude_activity_types,
        user_permission_labels=_get_user_permission_labels(context),
    )

    return model_activity.activity_list_dictize(activity_objects, context)


@validate(schema.default_activity_list_schema)
@tk.side_effect_free
def package_activity_list(
    context: Context, data_dict: DataDict
) -> list[dict[str, Any]]:
    """Return a package's activity stream (not including detail)

    You must be authorized to view the package.

    :param id: the id or name of the package
    :type id: string
    :param offset: where to start getting activity items from
        (optional, default: ``0``)
    :type offset: int
    :param limit: the maximum number of activities to return
        (optional, default: ``31`` unless set in site's configuration
        ``ckan.activity_list_limit``, upper limit: ``100`` unless set in
        site's configuration ``ckan.activity_list_limit_max``)
    :type limit: int
    :param after: After timestamp
        (optional, default: ``None``)
    :type after: int, str
    :param before: Before timestamp
        (optional, default: ``None``)
    :type before: int, str
    :param include_hidden_activity: whether to include 'hidden' activity, which
        is not shown in the Activity Stream page. Hidden activity includes
        activity done by the site_user, such as harvests, which are not shown
        in the activity stream because they can be too numerous, or activity by
        other users specified in config option `ckan.hide_activity_from_users`.
        NB Only sysadmins may set include_hidden_activity to true.
        (default: false)
    :type include_hidden_activity: bool
    :param activity_types: A list of activity types to include in the response
    :type activity_types: list

    :param exclude_activity_types: A list of activity types to exclude from the
        response
    :type exclude_activity_types: list

    :rtype: list of dictionaries

    """
    # FIXME: Filter out activities whose subject or object the user is not
    # authorized to read.
    include_hidden_activity = data_dict.get("include_hidden_activity", False)
    activity_types, exclude_activity_types = _pop_activity_type_filters(
        data_dict
    )

    tk.check_access("package_activity_list", context, data_dict)

    package_ref = data_dict.get("id")  # May be name or ID.
    package = model.Package.get(package_ref)
    if package is None:
        raise tk.ObjectNotFound()

    offset = int(data_dict.get("offset", 0))
    limit = data_dict["limit"]  # defaulted, limited & made an int by schema
    after = data_dict.get("after")
    before = data_dict.get("before")

    activity_objects = model_activity.package_activity_list(
        package.id,
        limit=limit,
        offset=offset,
        after=after,
        before=before,
        include_hidden_activity=include_hidden_activity,
        activity_types=activity_types,
        exclude_activity_types=exclude_activity_types,
        user_permission_labels=_get_user_permission_labels(context),
    )

    return model_activity.activity_list_dictize(activity_objects, context)


@validate(schema.default_activity_list_schema)
@tk.side_effect_free
def group_activity_list(
    context: Context, data_dict: DataDict
) -> list[dict[str, Any]]:
    """Return a group's activity stream.

    You must be authorized to view the group.

    :param id: the id or name of the group
    :type id: string
    :param offset: where to start getting activity items from
        (optional, default: ``0``)
    :type offset: int
    :param limit: the maximum number of activities to return
        (optional, default: ``31`` unless set in site's configuration
        ``ckan.activity_list_limit``, upper limit: ``100`` unless set in
        site's configuration ``ckan.activity_list_limit_max``)
    :type limit: int
    :param include_hidden_activity: whether to include 'hidden' activity, which
        is not shown in the Activity Stream page. Hidden activity includes
        activity done by the site_user, such as harvests, which are not shown
        in the activity stream because they can be too numerous, or activity by
        other users specified in config option `ckan.hide_activity_from_users`.
        NB Only sysadmins may set include_hidden_activity to true.
        (default: false)
    :type include_hidden_activity: bool
    :param activity_types: A list of activity types to include in the response
    :type activity_types: list
    :param exclude_activity_types: A list of activity types to exclude from the
        response. Cannot be used together with ``activity_types``
    :type exclude_activity_types: list

    :rtype: list of dictionaries

    """
    # FIXME: Filter out activities whose subject or object the user is not
    # authorized to read.
    data_dict = dict(data_dict, include_data=False)
    include_hidden_activity = data_dict.get("include_hidden_activity", False)
    activity_types, exclude_activity_types = _pop_activity_type_filters(
        data_dict
    )
    tk.check_access("group_activity_list", context, data_dict)

    group_id = data_dict.get("id")
    offset = data_dict.get("offset", 0)
    limit = data_dict["limit"]  # defaulted, limited & made an int by schema

    # Convert group_id (could be id or name) into id.
    group_show = tk.get_action("group_show")
    group_id = group_show(context, {"id": group_id})["id"]

    after = data_dict.get("after")
    before = data_dict.get("before")

    activity_objects = model_activity.group_activity_list(
        group_id,
        limit=limit,
        offset=offset,
        after=after,
        before=before,
        include_hidden_activity=include_hidden_activity,
        activity_types=activity_types,
        exclude_activity_types=exclude_activity_types,
        user_permission_labels=_get_user_permission_labels(context),
    )

    return model_activity.activity_list_dictize(activity_objects, context)


@validate(schema.default_activity_list_schema)
@tk.side_effect_free
def organization_activity_list(
    context: Context, data_dict: DataDict
) -> list[dict[str, Any]]:
    """Return a organization's activity stream.

    :param id: the id or name of the organization
    :type id: string
    :param offset: where to start getting activity items from
        (optional, default: ``0``)
    :type offset: int
    :param limit: the maximum number of activities to return
        (optional, default: ``31`` unless set in site's configuration
        ``ckan.activity_list_limit``, upper limit: ``100`` unless set in
        site's configuration ``ckan.activity_list_limit_max``)
    :type limit: int
    :param include_hidden_activity: whether to include 'hidden' activity, which
        is not shown in the Activity Stream page. Hidden activity includes
        activity done by the site_user, such as harvests, which are not shown
        in the activity stream because they can be too numerous, or activity by
        other users specified in config option `ckan.hide_activity_from_users`.
        NB Only sysadmins may set include_hidden_activity to true.
        (default: false)
    :type include_hidden_activity: bool
    :param activity_types: A list of activity types to include in the response
    :type activity_types: list
    :param exclude_activity_types: A list of activity types to exclude from the
        response. Cannot be used together with ``activity_types``
    :type exclude_activity_types: list

    :rtype: list of dictionaries

    """
    # FIXME: Filter out activities whose subject or object the user is not
    # authorized to read.
    include_hidden_activity = data_dict.get("include_hidden_activity", False)
    activity_types, exclude_activity_types = _pop_activity_type_filters(
        data_dict
    )
    tk.check_access("organization_activity_list", context, data_dict)

    org_id = data_dict.get("id")
    offset = data_dict.get("offset", 0)
    limit = data_dict["limit"]  # defaulted, limited & made an int by schema

    # Convert org_id (could be id or name) into id.
    org_show = tk.get_action("organization_show")
    org_id = org_show(context, {"id": org_id})["id"]

    after = data_dict.get("after")
    before = data_dict.get("before")

    activity_objects = model_activity.organization_activity_list(
        org_id,
        limit=limit,
        offset=offset,
        after=after,
        before=before,
        include_hidden_activity=include_hidden_activity,
        activity_types=activity_types,
        exclude_activity_types=exclude_activity_types,
        user_permission_labels=_get_user_permission_labels(context),
    )

    return model_activity.activity_list_dictize(activity_objects, context)


@validate(schema.default_dashboard_activity_list_schema)
@tk.side_effect_free
def recently_changed_packages_activity_list(
    context: Context, data_dict: DataDict
) -> list[dict[str, Any]]:
    """Return the activity stream of all recently added or changed packages.

    :param offset: where to start getting activity items from
        (optional, default: ``0``)
    :type offset: int
    :param limit: the maximum number of activities to return
        (optional, default: ``31`` unless set in site's configuration
        ``ckan.activity_list_limit``, upper limit: ``100`` unless set in
        site's configuration ``ckan.activity_list_limit_max``)
    :type limit: int
    :param activity_types: A list of activity types to include in the response
    :type activity_types: list
    :param exclude_activity_types: A list of activity types to exclude from the
        response. Cannot be used together with ``activity_types``
    :type exclude_activity_types: list

    :rtype: list of dictionaries

    """
    # FIXME: Filter out activities whose subject or object the user is not
    # authorized to read.
    activity_types, exclude_activity_types = _pop_activity_type_filters(
        data_dict
    )

    tk.check_access(
        "recently_changed_packages_activity_list", context, data_dict
    )

    offset = data_dict.get("offset", 0)
    limit = data_dict["limit"]  # defaulted, limited & made an int by schema

    activity_objects = model_activity.recently_changed_packages_activity_list(
        limit=limit,
        offset=offset,
        activity_types=activity_types,
        exclude_activity_types=exclude_activity_types,
        user_permission_labels=_get_user_permission_labels(context),
    )

    return model_activity.activity_list_dictize(activity_objects, context)


@validate(schema.default_dashboard_activity_list_schema)
@tk.side_effect_free
def dashboard_activity_list(
    context: Context, data_dict: DataDict
) -> list[dict[str, Any]]:
    """Return the authorized (via login or API key) user's dashboard activity
       stream.

    Unlike the activity dictionaries returned by other ``*_activity_list``
    actions, these activity dictionaries have an extra boolean value with key
    ``is_new`` that tells you whether the activity happened since the user last
    viewed her dashboard (``'is_new': True``) or not (``'is_new': False``).

    The user's own activities are always marked ``'is_new': False``.

    :param offset: where to start getting activity items from
        (optional, default: ``0``)
    :type offset: int
    :param limit: the maximum number of activities to return
        (optional, default: ``31`` unless set in site's configuration
        ``ckan.activity_list_limit``, upper limit: ``100`` unless set in
        site's configuration ``ckan.activity_list_limit_max``)
    :type limit: int
    :param activity_types: A list of activity types to include in the response
    :type activity_types: list
    :param exclude_activity_types: A list of activity types to exclude from the
        response. Cannot be used together with ``activity_types``
    :type exclude_activity_types: list

    :rtype: list of activity dictionaries

    """
    activity_types, exclude_activity_types = _pop_activity_type_filters(
        data_dict
    )
    tk.check_access("dashboard_activity_list", context, data_dict)

    user_obj = model.User.get(context["user"])
    assert user_obj
    user_id = user_obj.id
    offset = data_dict.get("offset", 0)
    limit = data_dict["limit"]  # defaulted, limited & made an int by schema
    before = data_dict.get("before")
    after = data_dict.get("after")
    # FIXME: Filter out activities whose subject or object the user is not
    # authorized to read.
    activity_objects = model_activity.dashboard_activity_list(
        user_id,
        limit=limit,
        offset=offset,
        before=before,
        after=after,
        activity_types=activity_types,
        exclude_activity_types=exclude_activity_types,
        user_permission_labels=_get_user_permission_labels(context),
    )

    activity_dicts = model_activity.activity_list_dictize(
        activity_objects, context
    )

    # Mark the new (not yet seen by user) activities.
    strptime = datetime.datetime.strptime
    fmt = "%Y-%m-%dT%H:%M:%S.%f"
    dashboard = model.Dashboard.get(user_id)
    last_viewed = None
    if dashboard:
        last_viewed = dashboard.activity_stream_last_viewed
    for activity in activity_dicts:
        if activity["user_id"] == user_id:
            # Never mark the user's own activities as new.
            activity["is_new"] = False
        elif last_viewed:
            activity["is_new"] = (
                strptime(activity["timestamp"], fmt) > last_viewed
            )

    return activity_dicts


@tk.side_effect_free
def dashboard_new_activities_count(
    context: Context, data_dict: DataDict
) -> ActionResult.DashboardNewActivitiesCount:
    """Return the number of new activities in the user's dashboard.

    Return the number of new activities in the authorized user's dashboard
    activity stream.

    Activities from the user herself are not counted by this function even
    though they appear in the dashboard (users don't want to be notified about
    things they did themselves).

    :rtype: int

    """
    tk.check_access("dashboard_new_activities_count", context, data_dict)
    activities = tk.get_action("dashboard_activity_list")(context, data_dict)
    return len([activity for activity in activities if activity["is_new"]])


@tk.side_effect_free
def activity_show(context: Context, data_dict: DataDict) -> dict[str, Any]:
    """Show details of an item of 'activity' (part of the activity stream).

    :param id: the id of the activity
    :type id: string

    :rtype: dictionary
    """
    activity_id = tk.get_or_bust(data_dict, "id")

    activity = model.Session.get(model_activity.Activity, activity_id)
    if activity is None:
        raise tk.ObjectNotFound()
    context["activity"] = activity

    tk.check_access("activity_show", context, data_dict)

    activity = model_activity.activity_dictize(activity, context)
    return activity


@tk.side_effect_free
def activity_data_show(
    context: Context, data_dict: DataDict
) -> dict[str, Any]:
    """Show the data from an item of 'activity' (part of the activity
    stream).

    For example for a package update this returns just the package dict but
    none of the activity stream info of who and when the version was created.

    :param id: the id of the activity
    :type id: string
    :param object_type: 'package', 'user', 'group' or 'organization'
    :type object_type: string

    :rtype: dictionary
    """
    activity_id = tk.get_or_bust(data_dict, "id")
    object_type = data_dict.get("object_type")

    activity = model.Session.get(model_activity.Activity, activity_id)
    if activity is None:
        raise tk.ObjectNotFound()
    context["activity"] = activity

    tk.check_access("activity_data_show", context, data_dict)

    activity = model_activity.activity_dictize(activity, context)
    try:
        activity_data = activity["data"]
    except KeyError:
        raise tk.ObjectNotFound("Could not find data in the activity")
    if object_type:
        try:
            activity_data = activity_data[object_type]
        except KeyError:
            raise tk.ObjectNotFound(
                "Could not find that object_type in the activity"
            )
    return activity_data


@tk.side_effect_free
def activity_diff(context: Context, data_dict: DataDict) -> dict[str, Any]:
    """Returns a diff of the activity, compared to the previous version of the
    object

    :param id: the id of the activity
    :type id: string
    :param object_type: 'package', 'user', 'group' or 'organization'
    :type object_type: string
    :param diff_type: 'unified', 'context', 'html'
    :type diff_type: string
    """
    import difflib

    activity_id = tk.get_or_bust(data_dict, "id")
    object_type = tk.get_or_bust(data_dict, "object_type")
    diff_type = data_dict.get("diff_type", "unified")

    tk.check_access("activity_diff", context, data_dict)

    activity = model.Session.get(model_activity.Activity, activity_id)
    if activity is None:
        raise tk.ObjectNotFound()
    prev_activity = (
        model.Session.query(model_activity.Activity)
        .filter_by(object_id=activity.object_id)
        .filter(model_activity.Activity.timestamp < activity.timestamp)
        .order_by(
            # type_ignore_reason: incomplete SQLAlchemy types
            model_activity.Activity.timestamp.desc()
        )
        .first()
    )
    if prev_activity is None:
        raise tk.ObjectNotFound("Previous activity for this object not found")
    activity_objs = [prev_activity, activity]
    try:
        objs = [
            activity_obj.data[object_type] for activity_obj in activity_objs
        ]
    except KeyError:
        raise tk.ObjectNotFound("Could not find object in the activity data")
    # convert each object dict to 'pprint'-style
    # and split into lines to suit difflib
    obj_lines = [
        json.dumps(obj, indent=2, sort_keys=True).split("\n") for obj in objs
    ]

    # do the diff
    if diff_type == "unified":
        # type_ignore_reason: typechecker can't predict number of items
        diff_generator = difflib.unified_diff(*obj_lines)  # type: ignore
        diff = "\n".join(line for line in diff_generator)
    elif diff_type == "context":
        # type_ignore_reason: typechecker can't predict number of items
        diff_generator = difflib.context_diff(*obj_lines)  # type: ignore
        diff = "\n".join(line for line in diff_generator)
    elif diff_type == "html":
        # word-wrap lines. Otherwise you get scroll bars for most packages.
        import re

        for obj_index in (0, 1):
            wrapped_obj_lines = []
            for line in obj_lines[obj_index]:
                wrapped_obj_lines.extend(re.findall(r".{1,70}(?:\s+|$)", line))
            obj_lines[obj_index] = wrapped_obj_lines
        # type_ignore_reason: typechecker can't predict number of items
        diff = difflib.HtmlDiff().make_table(*obj_lines)  # type: ignore
    else:
        raise tk.ValidationError({"message": "diff_type not recognized"})

    activities = [
        model_activity.activity_dictize(activity_obj, context)
        for activity_obj in activity_objs
    ]

    return {
        "diff": diff,
        "activities": activities,
    }


def activity_delete_counts(context: Context, data_dict: DataDict) -> dict[str, Any]:
    """
    Returns counts of activities for the predefined delete options in the admin UI :
    older than 1 day, 30 days, 365 days, and total.
    """
    tk.check_access("activity_delete_counts", context, data_dict)
    session = context["session"]
    now = datetime.datetime.utcnow()
    t1 = now - datetime.timedelta(days=1)
    t30 = now - datetime.timedelta(days=30)
    t365 = now - datetime.timedelta(days=365)
    Activity = model_activity.Activity
    row = (
        session.query(
            sa.func.count(sa.case((Activity.timestamp < t1, 1))).label(
                "older_than_1_day"
            ),
            sa.func.count(sa.case((Activity.timestamp < t30, 1))).label(
                "older_than_30_days"
            ),
            sa.func.count(sa.case((Activity.timestamp < t365, 1))).label(
                "older_than_365_days"
            ),
            sa.func.count().label("total"),
        )
        .one()
    )
    return {
        "older_than_1_day": row.older_than_1_day or 0,
        "older_than_30_days": row.older_than_30_days or 0,
        "older_than_365_days": row.older_than_365_days or 0,
        "total": row.total or 0,
    }


@tk.validate(schema.default_activity_delete_all_schema)
def activity_delete_all(context: Context, data_dict: DataDict) -> dict[str, Any]:
    """
    Delete all activities. Deletes in batches (default batch size 50000) to
    avoid timeouts on large tables.

    :param batch_size: Optional batch size for each delete round.
    """
    tk.check_access("activity_delete_all", context, data_dict)
    session = context["session"]
    query = session.query(model_activity.Activity)
    if not query.count():
        return {
            "message": tk._("No activities found matching the specified criteria.")
        }
    detail_table = model_activity.ActivityDetail.__table__
    batch_size = data_dict.get("batch_size") or 50000
    return _delete_activities_batched(
        session, query, batch_size, detail_table
    )


def _delete_activity_by_id(
    session: Any,
    activity_id: str,
    defer_commit: bool,
) -> dict[str, Any]:
    """Delete a single activity by id. Raises ObjectNotFound if not found."""
    activity = model_activity.Activity.get(activity_id)
    if activity is None:
        raise tk.ObjectNotFound("Activity not found")
    detail_table = model_activity.ActivityDetail.__table__
    session.query(model_activity.ActivityDetail).filter(
        detail_table.c.activity_id == activity_id
    ).delete(synchronize_session=False)
    session.query(model_activity.Activity).filter(
        model_activity.Activity.id == activity_id
    ).delete(synchronize_session=False)
    if not defer_commit:
        session.commit()
    return {"message": tk._("Activity purged")}


def _build_activity_delete_query(
    session: Any,
    start_date: Optional[datetime.datetime],
    end_date: Optional[datetime.datetime],
    offset_days: Optional[int],
):  # -> tuple[Query, None] | tuple[None, dict]
    """
    Build query for range/offset delete.
    Returns (query, None) or (None, error_dict).
    """
    if offset_days is not None:
        threshold_date = datetime.datetime.utcnow() - datetime.timedelta(
            days=offset_days
        )
        query = session.query(model_activity.Activity).filter(
            model_activity.Activity.timestamp < threshold_date
        )
        return (query, None)
    if start_date and end_date:
        if start_date > end_date:
            session.rollback()
            raise tk.ValidationError(
                tk._("start_date cannot be greater than end_date.")
            )
        query = session.query(model_activity.Activity).filter(
            model_activity.Activity.timestamp.between(start_date, end_date)
        )
        return (query, None)
    return (
        None,
        {
            "message": tk._(
                "No activities found matching the specified criteria. "
                "Please provide either start_date and end_date or offset_days."
            )
        },
    )


def _delete_activities_with_keep(
    session: Any,
    query: Any,
    keep: int,
    detail_table: Any,
    commit: bool,
) -> dict[str, Any]:
    """Delete activities in range but keep N most recent per object_id.
    """

    # 1. Order activities by timestamp within each object_id and rank them
    # 2. Delete activities where the ranked value is higher than the provided limit
    sql = sa.text("""
    with _windowed as (
       select id, row_number() over (
            partition by object_id order by timestamp desc
        ) as per_obj_order
       from activity
    )
    delete from activity
      using _windowed
      where activity.id = _windowed.id
      and per_obj_order > :keep_count
    """)

    result = session.execute(sql, {"keep_count": keep})
    count = result.rowcount

    if count == 0:
        return {
            "message": tk._("No activities found matching the specified criteria.")
        }

    if commit:
        session.commit()

    msg = tk._("Deleted {amount} rows from the activity table.").format(
        amount=result.rowcount
    )
    return {"message": msg}


def _delete_activities_batched(
    session: Any,
    query: Any,
    batch_size: int,
    detail_table: Any,
) -> dict[str, Any]:
    """Delete activities in batches, committing each batch."""
    total_deleted = 0
    while True:
        batch_ids = [
            row[0]
            for row in query.with_entities(
                model_activity.Activity.id
            ).limit(batch_size).all()
        ]
        if not batch_ids:
            break
        session.query(model_activity.ActivityDetail).filter(
            detail_table.c.activity_id.in_(batch_ids)
        ).delete(synchronize_session=False)
        session.query(model_activity.Activity).filter(
            model_activity.Activity.id.in_(batch_ids)
        ).delete(synchronize_session=False)
        total_deleted += len(batch_ids)
        session.commit()
    msg = tk._("Deleted {amount} rows from the activity table.").format(
        amount=total_deleted
    )
    return {"message": msg}


def _delete_activities_bulk(
    session: Any,
    query: Any,
    detail_table: Any,
    commit: bool,
) -> dict[str, Any]:
    """Delete all activities matching the query in one go."""
    activity_ids_subq = query.with_entities(model_activity.Activity.id)
    session.query(model_activity.ActivityDetail).filter(
        detail_table.c.activity_id.in_(activity_ids_subq)
    ).delete(synchronize_session=False)
    deleted_count = query.delete(synchronize_session=False)
    if commit:
        session.commit()
    msg = tk._("Deleted {amount} rows from the activity table.").format(
        amount=deleted_count
    )
    return {"message": msg}


@tk.validate(schema.default_activity_delete_schema)
def activity_delete(context: Context, data_dict: DataDict) -> dict[str, Any]:
    """
    Deletes activities from the database based on a specified id,
    date range or offset days.

    :param id: The id of the activity to delete.
    :type id: str
    :param start_date: Start of range (ISO 8601, e.g. YYYY-MM-DD or YYYY-MM-DDTHH:mm).
    :type start_date: str or datetime
    :param end_date: End of range (ISO 8601, e.g. YYYY-MM-DD or YYYY-MM-DDTHH:mm).
    :type end_date: str or datetime
    :param offset_days: Number of days from today. Activities older
        than this will be deleted.
    :type offset_days: int
    :param keep: Optional. When set, keep this many most recent activities
        per item; delete only older ones in the range.
    :type keep: int
    :param batch_size: Optional. When set, delete in batches of this size to
        avoid timeouts and long locks on large tables (e.g. millions of rows).
    :type batch_size: int

    Note: Either provide both start_date and end_date to specify a date range,
    or provide offset_days to delete activities older than a specified number
    of days. Use keep to retain the N most recent activities per item.
    Use batch_size to delete large numbers of activities in chunks.
    """
    tk.check_access("activity_delete", context, data_dict)

    session = context["session"]
    activity_id = data_dict.get("id")
    if activity_id:
        return _delete_activity_by_id(
            session,
            activity_id,
            context.get("defer_commit", False),
        )

    start_date = data_dict.get("start_date")
    end_date = data_dict.get("end_date")
    offset_days = data_dict.get("offset_days")
    keep = data_dict.get("keep")
    batch_size = data_dict.get("batch_size")

    query, error = _build_activity_delete_query(
        session, start_date, end_date, offset_days
    )
    if error is not None:
        return error
    assert query is not None

    if not query.count():
        return {
            "message": tk._("No activities found matching the specified criteria.")
        }

    detail_table = model_activity.ActivityDetail.__table__
    commit = not context.get("defer_commit", False)

    if keep and keep > 0:
        return _delete_activities_with_keep(
            session, query, keep, detail_table, commit
        )
    if batch_size and batch_size > 0:
        return _delete_activities_batched(
            session, query, batch_size, detail_table
        )
    return _delete_activities_bulk(session, query, detail_table, commit)
