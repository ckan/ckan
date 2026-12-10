from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import or_

import ckan.plugins.toolkit as tk
from ckan import model
from ckan.types import ActionResult, Context, DataDict

from ..model import PackageRelationship
from . import schema as schema_


def _reindex_packages(context: Context, package_ids: Iterable[str]) -> None:
    for pkg_id in dict.fromkeys(pid for pid in package_ids if pid):
        try:
            tk.get_action("package_reindex")(
                tk.fresh_context(context, ignore_auth=True), {"id": pkg_id}
            )
        except tk.ObjectNotFound:
            pass


def _update_package_relationship(
    relationship: PackageRelationship, comment: str, context: Context
) -> dict[str, Any]:
    is_changed = relationship.comment != comment
    if is_changed:
        relationship.comment = comment
    subject_id = relationship.subject_package_id
    object_id = relationship.object_package_id
    rel_dict = relationship.as_dict(package=relationship.subject)
    if is_changed and not context.get("defer_commit"):
        model.repo.commit_and_remove()
        _reindex_packages(context, (subject_id, object_id))
    return rel_dict


def package_relationship_create(
    context: Context, data_dict: DataDict
) -> dict[str, Any]:
    """Create a relationship between two packages.

    You must be authorized to edit both the subject and the object packages.

    :param subject: the id or name of the package that is the subject of the
        relationship
    :type subject: string
    :param object: the id or name of the package that is the object of the
        relationship
    :type object: string
    :param type: the type of the relationship, one of ``'depends_on'``,
        ``'dependency_of'``, ``'derives_from'``, ``'has_derivation'``,
        ``'links_to'``, ``'linked_from'``, ``'child_of'`` or ``'parent_of'``
    :type type: string
    :param comment: a comment about the relationship (optional)
    :type comment: string

    :returns: the newly created package relationship
    :rtype: dictionary

    """
    schema = context.get("schema") or schema_.default_create_relationship_schema()

    id, id2, rel_type = tk.get_or_bust(data_dict, ["subject", "object", "type"])
    comment = data_dict.get("comment", "")

    pkg1 = model.Package.get(id)
    pkg2 = model.Package.get(id2)
    if not pkg1:
        raise tk.ObjectNotFound("Subject package %r was not found." % id)
    if not pkg2:
        raise tk.ObjectNotFound("Object package %r was not found." % id2)

    _data, errors = tk.navl_validate(data_dict, schema, context)
    if errors:
        model.Session.rollback()
        raise tk.ValidationError(errors)

    if pkg1.id == pkg2.id:
        raise tk.ValidationError(
            {
                "object": [
                    tk._("Cannot create a relationship between a package and itself.")
                ]
            }
        )

    tk.check_access("package_relationship_create", context, data_dict)

    existing_rels = PackageRelationship.get_relationships(pkg1, pkg2, rel_type)
    if existing_rels:
        raise tk.ValidationError(
            {"type": [tk._("This relationship between the packages already exists.")]}
        )

    rel = PackageRelationship.add_relationship(pkg1, rel_type, pkg2, comment=comment)
    subject_id = pkg1.id
    object_id = pkg2.id
    rel_dict = rel.as_dict()
    if not context.get("defer_commit"):
        model.repo.commit_and_remove()
        _reindex_packages(context, (subject_id, object_id))
    context["relationship"] = rel

    return rel_dict


@tk.side_effect_free
def package_relationships_list(
    context: Context, data_dict: DataDict
) -> list[dict[str, Any]]:
    """Return a package's relationships.

    :param id: the id or name of the first package
    :type id: string
    :param id2: the id or name of the second package
    :type id2: string
    :param rel: relationship as string see
        :py:func:`~ckanext.relationships.logic.action.package_relationship_create`
        for the relationship types (optional)

    :rtype: list of dictionaries

    """
    schema = context.get("schema") or schema_.default_list_relationships_schema()

    id = tk.get_or_bust(data_dict, "id")
    id2 = data_dict.get("id2")
    rel = data_dict.get("rel")
    pkg1 = model.Package.get(id)
    pkg2 = None
    if not pkg1:
        raise tk.ObjectNotFound("First package named in request was not found.")
    if id2:
        pkg2 = model.Package.get(id2)
        if not pkg2:
            raise tk.ObjectNotFound("Second package named in address was not found.")

    if rel == "relationships":
        rel = None

    validate_dict = dict(data_dict, rel=rel) if rel is None else data_dict
    _data, errors = tk.navl_validate(validate_dict, schema, context)
    if errors:
        raise tk.ValidationError(errors)

    tk.check_access("package_relationships_list", context, data_dict)

    relationships = PackageRelationship.get_relationships(
        pkg1, with_package=pkg2, type=rel
    )

    if rel and not relationships:
        raise tk.ObjectNotFound('Relationship "%s %s %s" not found.' % (id, rel, id2))

    return [r.as_dict(pkg1) for r in relationships]


def package_relationship_update(
    context: Context, data_dict: DataDict
) -> dict[str, Any]:
    """Update a relationship between two packages.

    The subject, object and type parameters are required to identify the
    relationship. Only the comment can be updated.

    You must be authorized to edit both the subject and the object packages.

    :param subject: the name or id of the package that is the subject of the
        relationship
    :type subject: string
    :param object: the name or id of the package that is the object of the
        relationship
    :type object: string
    :param type: the type of the relationship, one of ``'depends_on'``,
        ``'dependency_of'``, ``'derives_from'``, ``'has_derivation'``,
        ``'links_to'``, ``'linked_from'``, ``'child_of'`` or ``'parent_of'``
    :type type: string
    :param comment: a comment about the relationship (optional)
    :type comment: string

    :returns: the updated relationship
    :rtype: dictionary

    """
    schema = context.get("schema") or schema_.default_update_relationship_schema()

    id, id2, rel = tk.get_or_bust(data_dict, ["subject", "object", "type"])

    pkg1 = model.Package.get(id)
    pkg2 = model.Package.get(id2)
    if not pkg1:
        raise tk.ObjectNotFound(tk._("Subject package %s was not found.") % repr(id))
    if not pkg2:
        raise tk.ObjectNotFound(tk._("Object package %s was not found.") % repr(id2))

    _data, errors = tk.navl_validate(data_dict, schema, context)
    if errors:
        model.Session.rollback()
        raise tk.ValidationError(errors)

    tk.check_access("package_relationship_update", context, data_dict)

    existing_rels = PackageRelationship.get_relationships(pkg1, pkg2, rel)
    if not existing_rels:
        raise tk.ObjectNotFound(
            tk._("This relationship between the packages was not found.")
        )
    entity = existing_rels[0]
    comment = data_dict.get("comment", "")
    context["relationship"] = entity
    return _update_package_relationship(entity, comment, context)


def package_relationship_delete(context: Context, data_dict: DataDict) -> None:
    """Delete a package relationship.

    You must be authorised to delete package relationships, and to edit both
    the subject and the object packages.

    :param subject: the id or name of the package that is the subject of the
        relationship
    :type subject: string
    :param object: the id or name of the package that is the object of the
        relationship
    :type object: string
    :param type: the type of the relationship
    :type type: string

    """
    schema = context.get("schema") or schema_.default_delete_relationship_schema()

    id, id2, rel = tk.get_or_bust(data_dict, ["subject", "object", "type"])

    pkg1 = model.Package.get(id)
    pkg2 = model.Package.get(id2)
    if not pkg1:
        raise tk.ObjectNotFound("Subject package %r was not found." % id)
    if not pkg2:
        raise tk.ObjectNotFound("Object package %r was not found." % id2)

    _data, errors = tk.navl_validate(data_dict, schema, context)
    if errors:
        model.Session.rollback()
        raise tk.ValidationError(errors)

    existing_rels = PackageRelationship.get_relationships(pkg1, pkg2, rel)
    if not existing_rels:
        raise tk.ObjectNotFound

    relationship = existing_rels[0]

    context["relationship"] = relationship
    tk.check_access("package_relationship_delete", context, data_dict)

    subject_id = relationship.subject_package_id
    object_id = relationship.object_package_id
    model.Session.delete(relationship)
    if not context.get("defer_commit"):
        model.repo.commit()
        _reindex_packages(context, (subject_id, object_id))


@tk.chained_action
def dataset_purge(
    next_action: Callable[[Context, DataDict], ActionResult.DatasetPurge],
    context: Context,
    data_dict: DataDict,
) -> ActionResult.DatasetPurge:
    id = tk.get_or_bust(data_dict, "id")
    pkg = model.Package.get(id)
    related_ids: set[str] = set()
    if pkg is not None:
        context["package"] = pkg
        tk.check_access("dataset_purge", context, data_dict)
        rels = (
            model.Session.query(
                PackageRelationship.subject_package_id,
                PackageRelationship.object_package_id,
            )
            .filter(
                or_(
                    PackageRelationship.subject_package_id == pkg.id,
                    PackageRelationship.object_package_id == pkg.id,
                )
            )
            .all()
        )
        for subject_id, object_id in rels:
            if subject_id != pkg.id:
                related_ids.add(subject_id)
            if object_id != pkg.id:
                related_ids.add(object_id)

    result = next_action(context, data_dict)
    if related_ids:
        _reindex_packages(context, related_ids)
    return result
