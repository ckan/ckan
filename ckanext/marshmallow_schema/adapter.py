# type: ignore
from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from typing_extensions import override
import marshmallow as ma
from marshmallow import fields
from marshmallow.exceptions import SCHEMA as MA_SCHEMA

import ckan.lib.validation as v

_UNKNOWN_MAP: dict[str, Any] = {
    ma.EXCLUDE: "ignore",
    ma.INCLUDE: "keep",
    ma.RAISE: "forbid",
}


class MarshmallowAdapter(v.SchemaAdapter):
    """Adapt Marshmallow ``Schema`` and ``Field`` definitions."""

    name = "marshmallow"

    @override
    def can_adapt(self, raw_schema: Any) -> bool:
        return isinstance(raw_schema, ma.Schema) or (
            isinstance(raw_schema, type) and issubclass(raw_schema, ma.Schema)
        )

    @override
    def can_adapt_field(self, raw_field: Any) -> bool:
        return self.can_adapt(raw_field) or isinstance(raw_field, fields.Field)

    @override
    def to_node(self, raw_schema: Any) -> v.SchemaNode:
        if self.can_adapt(raw_schema):
            return self._adapt_schema(raw_schema)

        if isinstance(raw_schema, fields.Field):
            return self._adapt_field(raw_schema)

        raise v.SchemaAdapterError(
            f"MarshmallowAdapter cannot adapt {type(raw_schema).__name__}"
        )

    def _adapt_schema(self, raw: Any) -> v.ObjectNode:
        inst: ma.Schema = raw() if isinstance(raw, type) else raw
        unknown_policy = _UNKNOWN_MAP.get(inst.unknown, "forbid")
        obj = v.ObjectNode(unknown=unknown_policy)

        for field_name, field_obj in inst.load_fields.items():
            key = field_obj.data_key or field_name
            obj.fields[key] = self._adapt_field(field_obj, attr_name=field_name)

        for method_name, _kw in _iter_hooks(inst, "pre_load"):
            obj.before_validators.append(_make_pre_load_hook(inst, method_name))

        for method_name, kw in _iter_hooks(inst, "validates_schema"):
            obj.core_validators.append(
                _make_schema_validator_hook(
                    inst,
                    method_name,
                    skip_on_field_errors=bool(kw.get("skip_on_field_errors", True)),
                )
            )

        for method_name, _kw in _iter_hooks(inst, "post_load"):
            obj.core_validators.append(_make_post_load_hook(inst, method_name))

        return obj

    def _adapt_field(
        self,
        field_obj: fields.Field[Any],
        attr_name: str | None = None,
    ) -> v.SchemaNode:
        if isinstance(field_obj, fields.Nested):
            sub_node = self._adapt_schema(field_obj.schema)
            node: v.SchemaNode = (
                v.ListNode(item=sub_node) if field_obj.many else sub_node
            )
            return _apply_field_options(node, field_obj)

        if isinstance(field_obj, fields.List):
            inner_node = self._adapt_field(field_obj.inner)
            list_node = v.ListNode(
                item=inner_node,
                core_validators=_make_list_validators(field_obj),
            )
            return _apply_field_options(list_node, field_obj)

        leaf = v.FieldNode(
            core_validators=[_make_field_validator(field_obj, attr_name)]
        )
        return _apply_field_options(leaf, field_obj)


def _iter_hooks(
    schema_inst: ma.Schema, tag: str
) -> Iterable[tuple[str, dict[str, Any]]]:
    hooks = getattr(schema_inst, "_hooks", {})
    for hook_key, entries in hooks.items():
        if hook_key == tag or (isinstance(hook_key, tuple) and hook_key[0] == tag):
            for entry in entries:
                method_name = entry[0]
                if len(entry) >= 3 and isinstance(entry[2], dict):
                    kwargs = entry[2]
                else:
                    kwargs = {}
                yield method_name, kwargs


def _record_ma_error(field_ctx: v.FieldContext, messages: Any) -> None:
    if isinstance(messages, str):
        field_ctx.add_error(messages)
    elif isinstance(messages, list):
        for msg in messages:
            _record_ma_error(field_ctx, msg)
    elif isinstance(messages, dict):
        for sub_key, sub_msgs in messages.items():
            sub_path = field_ctx.path + (sub_key,)
            if isinstance(sub_msgs, list):
                for msg in sub_msgs:
                    field_ctx.add_error(str(msg), path=sub_path)
            else:
                field_ctx.add_error(str(sub_msgs), path=sub_path)
    else:
        field_ctx.add_error(str(messages))


def _make_field_validator(field_obj: fields.Field[Any], attr_name: str | None) -> Any:
    @v.tree_validator
    def _validate_ma_field(field_ctx: v.FieldContext) -> Any:
        parent_dict = field_ctx.parent if isinstance(field_ctx.parent, dict) else None
        try:
            result = field_obj.deserialize(
                field_ctx.value,
                attr=attr_name,
                data=parent_dict,
            )
        except ma.ValidationError as exc:
            _record_ma_error(field_ctx, exc.messages)
            return None
        field_ctx.value = result
        return result

    return _validate_ma_field


def _make_list_validators(field_obj: fields.List[Any]) -> list[Any]:
    validators: list[Any] = []
    for ma_validator in getattr(field_obj, "validators", ()):

        def _wrap(v: Any = ma_validator) -> Any:
            @v.tree_validator
            def _validate_list(field_ctx: v.FieldContext) -> Any:
                try:
                    v(field_ctx.value)
                except ma.ValidationError as exc:
                    _record_ma_error(field_ctx, exc.messages)
                return field_ctx.value

            return _validate_list

        validators.append(_wrap())
    return validators


def _make_pre_load_hook(schema_inst: ma.Schema, method_name: str) -> Any:
    method = getattr(schema_inst, method_name)

    @v.tree_validator
    def _run_pre_load(field_ctx: v.FieldContext) -> Any:
        try:
            result = method(field_ctx.value, many=False, partial=False)
        except ma.ValidationError as exc:
            _record_ma_error(field_ctx, exc.messages)
            return field_ctx.value
        field_ctx.value = result
        return result

    return _run_pre_load


def _make_schema_validator_hook(
    schema_inst: ma.Schema,
    method_name: str,
    skip_on_field_errors: bool,
) -> Any:
    method = getattr(schema_inst, method_name)

    @v.tree_validator
    def _run_validates_schema(field_ctx: v.FieldContext) -> Any:
        if skip_on_field_errors and field_ctx.has_errors:
            return field_ctx.value
        try:
            method(field_ctx.value, many=False, partial=False)
        except ma.ValidationError as exc:
            field_name = getattr(exc, "field_name", None)
            if field_name and field_name != MA_SCHEMA:
                target = field_ctx.path + (field_name,)
                msgs = (
                    exc.messages if isinstance(exc.messages, list) else [exc.messages]
                )
                for msg in msgs:
                    field_ctx.add_error(str(msg), path=target)
            else:
                _record_ma_error(field_ctx, exc.messages)
        return field_ctx.value

    return _run_validates_schema


def _make_post_load_hook(schema_inst: ma.Schema, method_name: str) -> Any:
    method = getattr(schema_inst, method_name)

    @v.tree_validator
    def _run_post_load(field_ctx: v.FieldContext) -> Any:
        if field_ctx.has_errors:
            return field_ctx.value
        try:
            result = method(field_ctx.value, many=False, partial=False)
        except ma.ValidationError as exc:
            _record_ma_error(field_ctx, exc.messages)
            return field_ctx.value
        field_ctx.value = result
        return result

    return _run_post_load


def _apply_field_options(
    node: v.SchemaNode, field_obj: fields.Field[Any]
) -> v.SchemaNode:
    if field_obj.required:
        node.require()
    elif field_obj.load_default is not ma.missing:
        if callable(field_obj.load_default):
            node.optional(default_factory=field_obj.load_default)
        else:
            node.optional(default=field_obj.load_default)
    else:
        node.optional()

    if field_obj.allow_none:
        node.allow_none(True)
    return node
