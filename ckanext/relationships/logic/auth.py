from __future__ import annotations

import ckan.plugins.toolkit as tk
from ckan import authz
from ckan.types import AuthResult, Context, DataDict


@tk.auth_allow_anonymous_access
def package_relationships_list(context: Context, data_dict: DataDict) -> AuthResult:
    user = context.get("user")

    id = data_dict["id"]
    id2 = data_dict.get("id2")

    authorized1 = authz.is_authorized_boolean("package_show", context, {"id": id})
    authorized2 = (
        authz.is_authorized_boolean("package_show", context, {"id": id2})
        if id2
        else True
    )

    if not authorized1 or not authorized2:
        return {
            "success": False,
            "msg": tk._("User %s not authorized to read these packages") % user,
        }
    return {"success": True}


def package_relationship_create(context: Context, data_dict: DataDict) -> AuthResult:
    user = context["user"]

    id = data_dict["subject"]
    id2 = data_dict["object"]

    authorized1 = authz.is_authorized_boolean("package_update", context, {"id": id})
    authorized2 = authz.is_authorized_boolean("package_update", context, {"id": id2})

    if not authorized1 or not authorized2:
        return {
            "success": False,
            "msg": tk._("User %s not authorized to edit these packages") % user,
        }
    return {"success": True}


def package_relationship_update(context: Context, data_dict: DataDict) -> AuthResult:
    return authz.is_authorized("package_relationship_create", context, data_dict)


def package_relationship_delete(context: Context, data_dict: DataDict) -> AuthResult:
    user = context["user"]
    relationship = context["relationship"]

    authorized = authz.is_authorized_boolean(
        "package_relationship_create", context, data_dict
    )
    if not authorized:
        return {
            "success": False,
            "msg": tk._("User %s not authorized to delete relationship %s")
            % (user, relationship.id),
        }
    return {"success": True}
