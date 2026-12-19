# type: ignore
from __future__ import annotations

import types
from collections.abc import Callable
from typing import Annotated, Any, Union, cast, get_args, get_origin
from typing_extensions import override
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    PlainValidator,
    TypeAdapter,
    ValidationError as PydanticValidationError,
    WrapValidator,
)
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

import ckan.lib.validation as v

_EXTRA_MAP: dict[str, Any] = {
    "ignore": "ignore",
    "allow": "keep",
    "forbid": "forbid",
}

_VALIDATOR_WRAPPERS = {
    "before": BeforeValidator,
    "after": AfterValidator,
    "wrap": WrapValidator,
    "plain": PlainValidator,
}


class PydanticAdapter(v.SchemaAdapter):
    """Adapt Pydantic v2 ``BaseModel`` and ``TypeAdapter`` definitions."""

    name = "pydantic"

    @override
    def can_adapt(self, raw_schema: Any) -> bool:
        return _is_model_class(raw_schema)

    @override
    def can_adapt_field(self, raw_field: Any) -> bool:
        return (
            _is_model_class(raw_field)
            or isinstance(raw_field, TypeAdapter)
            or _is_annotated(raw_field)
        )

    @override
    def to_node(self, raw_schema: Any) -> v.SchemaNode:
        if _is_model_class(raw_schema):
            return self._adapt_model(raw_schema)
        if isinstance(raw_schema, TypeAdapter):
            return v.FieldNode(
                core_validators=[_make_type_adapter_validator(raw_schema)]
            )
        if _is_annotated(raw_schema):
            return self._adapt_annotation(raw_schema, metadata=[], validators=[])
        raise v.SchemaAdapterError(
            f"PydanticAdapter cannot adapt {type(raw_schema).__name__}"
        )

    def _adapt_model(self, model_cls: type[BaseModel]) -> v.ObjectNode:
        extra = model_cls.model_config.get("extra", "ignore")
        obj = v.ObjectNode(unknown=_EXTRA_MAP.get(str(extra), "ignore"))

        for field_name, field_info in model_cls.model_fields.items():
            key = field_info.alias or field_name
            field_validators = _collect_field_validators(model_cls, field_name)
            obj.fields[key] = self._adapt_field_info(field_info, field_validators)

        decorators = getattr(model_cls, "__pydantic_decorators__", None)
        if decorators is not None:
            for dec in decorators.model_validators.values():
                if dec.info.mode == "before":
                    obj.before_validators.append(_make_model_before_hook(dec.func))
                elif dec.info.mode == "after":
                    obj.core_validators.append(
                        _make_model_after_hook(model_cls, dec.func)
                    )

        return obj

    def _adapt_field_info(
        self,
        field_info: FieldInfo,
        field_validators: list[Any],
    ) -> v.SchemaNode:
        annotation = field_info.annotation if field_info.annotation is not None else Any
        inner, nullable = _unwrap_optional(annotation)
        node = self._adapt_annotation(
            inner,
            metadata=list(field_info.metadata),
            validators=field_validators,
        )
        return _apply_field_info_options(node, field_info, nullable=nullable)

    def _adapt_annotation(
        self,
        annotation: Any,
        *,
        metadata: list[Any],
        validators: list[Any],
    ) -> v.SchemaNode:
        if _is_model_class(annotation) and not validators:
            return self._adapt_model(annotation)

        origin = get_origin(annotation)
        args = get_args(annotation)
        if origin is list and len(args) == 1:
            item_inner, item_nullable = _unwrap_optional(args[0])
            item_node = self._adapt_annotation(item_inner, metadata=[], validators=[])
            if item_nullable:
                item_node.allow_none(True)
            list_node = v.ListNode(item=item_node)
            if metadata or validators:
                list_type = _build_annotated_type(list[Any], metadata, validators)
                list_adapter: TypeAdapter[Any] = TypeAdapter(list_type)
                list_node.core_validators.append(
                    _make_type_adapter_validator(list_adapter)
                )
            return list_node

        annotated = _build_annotated_type(annotation, metadata, validators)
        adapter: TypeAdapter[Any] = TypeAdapter(annotated)
        return v.FieldNode(core_validators=[_make_type_adapter_validator(adapter)])


def _is_model_class(obj: Any) -> bool:
    return isinstance(obj, type) and issubclass(obj, BaseModel)


def _is_annotated(obj: Any) -> bool:
    return get_origin(obj) is Annotated


def _unwrap_optional(annotation: Any) -> tuple[Any, bool]:
    origin = get_origin(annotation)
    if origin is Union or origin is types.UnionType:
        args = get_args(annotation)
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1 and len(non_none) < len(args):
            return non_none[0], True
    return annotation, False


def _record_pydantic_error(
    field_ctx: v.FieldContext,
    exc: PydanticValidationError,
) -> None:
    for err in exc.errors():
        loc = err.get("loc", ())
        msg = err.get("msg", "Invalid value")
        if loc:
            field_ctx.add_error(msg, path=field_ctx.path + tuple(loc))
        else:
            field_ctx.add_error(msg)


def _build_annotated_type(
    annotation: Any,
    metadata: list[Any],
    extra_validators: list[Any],
) -> Any:
    items = list(metadata) + list(extra_validators)
    if not items:
        return annotation
    return Annotated[(annotation, *items)]


def _make_type_adapter_validator(adapter: TypeAdapter[Any]) -> Any:
    @v.tree_validator
    def _validate_pydantic_field(field_ctx: v.FieldContext) -> Any:
        try:
            result = adapter.validate_python(field_ctx.value, context=field_ctx.context)
        except PydanticValidationError as exc:
            _record_pydantic_error(field_ctx, exc)
            return None
        if isinstance(result, BaseModel):
            result = result.model_dump()
        field_ctx.value = result
        return result

    return _validate_pydantic_field


def _collect_field_validators(model_cls: type[BaseModel], field_name: str) -> list[Any]:
    decorators = getattr(model_cls, "__pydantic_decorators__", None)
    if decorators is None:
        return []
    result: list[Any] = []
    for dec in decorators.field_validators.values():
        target_fields = dec.info.fields
        if "*" in target_fields or field_name in target_fields:
            wrapper_cls = _VALIDATOR_WRAPPERS.get(dec.info.mode)
            if wrapper_cls is not None:
                result.append(wrapper_cls(dec.func))
    return result


def _construct_model_instance(
    model_cls: type[BaseModel], data: dict[str, Any]
) -> BaseModel:
    constructed: dict[str, Any] = {}
    for name, value in data.items():
        field_info = model_cls.model_fields.get(name)
        if field_info is None:
            constructed[name] = value
            continue
        inner, _ = _unwrap_optional(field_info.annotation)
        if _is_model_class(inner) and isinstance(value, dict):
            constructed[name] = _construct_model_instance(inner, value)
        elif (
            get_origin(inner) is list
            and get_args(inner)
            and _is_model_class(get_args(inner)[0])
            and isinstance(value, list)
        ):
            item_cls = get_args(inner)[0]
            constructed[name] = [
                _construct_model_instance(item_cls, item)
                if isinstance(item, dict)
                else item
                for item in value
            ]
        else:
            constructed[name] = value
    return model_cls.model_construct(**constructed)


def _make_model_before_hook(func: Any) -> Any:
    @v.tree_validator
    def _run_model_before(field_ctx: v.FieldContext) -> Any:
        try:
            result = func(field_ctx.value)
        except PydanticValidationError as exc:
            _record_pydantic_error(field_ctx, exc)
            return field_ctx.value
        except ValueError as exc:
            field_ctx.add_error(str(exc))
            return field_ctx.value
        field_ctx.value = result
        return result

    return _run_model_before


def _unwrap_models(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return {k: _unwrap_models(v) for k, v in value.__dict__.items()}
    if isinstance(value, list):
        return [_unwrap_models(item) for item in value]
    return value


def _make_model_after_hook(model_cls: type[BaseModel], func: Any) -> Any:
    @v.tree_validator
    def _run_model_after(field_ctx: v.FieldContext) -> Any:
        if field_ctx.has_errors or not isinstance(field_ctx.value, dict):
            return field_ctx.value
        instance = _construct_model_instance(model_cls, field_ctx.value)
        try:
            updated = func(instance)
        except PydanticValidationError as exc:
            _record_pydantic_error(field_ctx, exc)
            return field_ctx.value
        except ValueError as exc:
            field_ctx.add_error(str(exc))
            return field_ctx.value
        if isinstance(updated, BaseModel):
            for key in list(field_ctx.value.keys()):
                if key in updated.__dict__:
                    field_ctx.value[key] = _unwrap_models(updated.__dict__[key])
        return field_ctx.value

    return _run_model_after


def _apply_field_info_options(
    node: v.SchemaNode,
    field_info: FieldInfo,
    nullable: bool,
) -> v.SchemaNode:
    if field_info.is_required():
        node.require()
    elif field_info.default_factory is not None:
        node.optional(
            default_factory=cast(Callable[[], Any], field_info.default_factory)
        )
    elif field_info.default is not PydanticUndefined:
        node.optional(default=field_info.default)
    else:
        node.optional()

    if nullable:
        node.allow_none(True)
    return node
