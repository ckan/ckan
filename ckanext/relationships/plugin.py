from __future__ import annotations

import collections
from typing import Any

import sqlalchemy as sa
from typing_extensions import override

import ckan.plugins as p
import ckan.plugins.toolkit as tk
from ckan import model, types

from .model import PackageRelationship


@tk.blanket.actions
@tk.blanket.auth_functions
class RelationshipsPlugin(p.IPackageController, p.SingletonPlugin):
    @override
    def after_dataset_show(
        self, context: types.Context, pkg_dict: dict[str, Any]
    ) -> dict[str, Any]:
        """Add relationship details.

        Do this only if the dataset is being shown in for the search-index
        cache(`use_cache=False`) and if the relationships are not already
        present in the package dictionary. This is to avoid unnecessary
        database queries when the dataset is being shown in other contexts.
        """
        if "id" in pkg_dict and (
            context.get("use_cache") is False
            or "relationships_as_subject" not in pkg_dict
        ):
            subjects, objects = PackageRelationship.dictize_for_package(
                pkg_dict["id"], context
            )
            pkg_dict["relationships_as_subject"] = subjects
            pkg_dict["relationships_as_object"] = objects

        return pkg_dict

    @override
    def before_dataset_index(self, pkg_dict: dict[str, Any]) -> dict[str, Any]:
        subjects, objects = PackageRelationship.dictize_for_package(pkg_dict["id"])

        related_ids = {rel["subject_package_id"] for rel in objects} | {
            rel["object_package_id"] for rel in subjects
        }
        if related_ids:
            stmt = sa.select(model.Package.id, model.Package.name).where(
                model.Package.id.in_(related_ids)
            )
            pkg_names = {
                pkg_id: pkg_name for pkg_id, pkg_name in model.Session.execute(stmt)
            }

            rel_dict: dict[str, list[Any]] = collections.defaultdict(list)
            for rel in objects or []:
                pkg_name = pkg_names.get(rel["subject_package_id"])
                if pkg_name:
                    rel_type = PackageRelationship.forward_to_reverse_type(rel["type"])
                    rel_dict[rel_type].append(pkg_name)
            for rel in subjects or []:
                pkg_name = pkg_names.get(rel["object_package_id"])
                if pkg_name:
                    rel_dict[rel["type"]].append(pkg_name)
            for key, value in rel_dict.items():
                if key not in pkg_dict:
                    pkg_dict[key] = value

        return pkg_dict
