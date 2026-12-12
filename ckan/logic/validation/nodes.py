from __future__ import annotations

import copy
import inspect
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, TypeAlias

from ckan.common import _
from ckan.lib.navl.dictization_functions import Invalid, StopOnError, missing
from ckan.types import Context, DataDict, ErrorDict, FlattenKey, Validator

UnknownPolicy: TypeAlias = Literal["ignore", "keep", "forbid", "collect"]
PathSegment: TypeAlias = str | int
FieldPath: TypeAlias = tuple[PathSegment, ...]
TreeValidatorFn: TypeAlias = Callable[["FieldContext"], Any]
ValidatorSpec: TypeAlias = Validator | TreeValidatorFn | str
Condition: TypeAlias = bool | Callable[["FieldContext"], bool]


def _eval_condition(condition: Condition, field_ctx: FieldContext) -> bool:
    return condition(field_ctx) if callable(condition) else condition


UNSET = object()


def tree_validator(
    fn: TreeValidatorFn | None = None,
    *,
    on_missing: bool = False,
) -> Any:
    """Mark a callable as a tree-aware validator receiving a ``FieldContext``.

    Return a non-``None`` value to update ``field.value``, or mutate
    ``field.value`` directly (for instance, ``field.value = None``).
    Set ``on_missing=True`` to run even when the field is absent from input.
    """

    def decorator(func: TreeValidatorFn) -> TreeValidatorFn:
        setattr(func, "_is_tree_validator", True)
        setattr(func, "_tree_on_missing", on_missing)
        return func

    if fn is not None:
        return decorator(fn)
    return decorator


def is_tree_validator(fn: Any) -> bool:
    return bool(getattr(fn, "_is_tree_validator", False))


def _resolve_validator(spec: ValidatorSpec) -> Callable[..., Any]:
    if isinstance(spec, str):
        from ckan.logic import get_validator

        return get_validator(spec)
    return spec


def _parse_path(path: str | Sequence[PathSegment]) -> FieldPath:
    if isinstance(path, str):
        if not path:
            return ()
        parts: list[PathSegment] = []
        for part in path.split("."):
            parts.append(int(part) if part.isdigit() else part)
        return tuple(parts)
    return tuple(path)


def _record_error_at(
    root_errors: dict[str, Any],
    path: FieldPath,
    message: str,
) -> None:
    if not path:
        root_errors.setdefault("__schema", []).append(message)
        return

    current: Any = root_errors
    for idx, segment in enumerate(path[:-1]):
        next_seg = path[idx + 1]
        if isinstance(segment, int):
            while len(current) <= segment:
                current.append([] if isinstance(next_seg, int) else {})
            current = current[segment]
        else:
            if segment not in current:
                current[segment] = [] if isinstance(next_seg, int) else {}
            current = current[segment]

    leaf = path[-1]
    if isinstance(leaf, int):
        while len(current) <= leaf:
            current.append([])
        if isinstance(current[leaf], list):
            current[leaf].append(message)
        else:
            current[leaf] = [message]
    else:
        bucket = current.setdefault(leaf, [])
        if isinstance(bucket, list):
            bucket.append(message)


def _read_path(root: Any, path: FieldPath, default: Any = missing) -> Any:
    current: Any = root
    for segment in path:
        if isinstance(segment, int):
            if isinstance(current, list) and 0 <= segment < len(current):
                current = current[segment]
            else:
                return default
        elif isinstance(current, Mapping) and segment in current:
            current = current[segment]
        else:
            return default
    return current


def _write_path(root: Any, path: FieldPath, value: Any) -> None:
    if not path:
        return
    current: Any = root
    for idx, segment in enumerate(path[:-1]):
        next_seg = path[idx + 1]
        if isinstance(segment, int):
            while len(current) <= segment:
                current.append([] if isinstance(next_seg, int) else {})
            current = current[segment]
        else:
            if segment not in current or not isinstance(current[segment], (dict, list)):
                current[segment] = [] if isinstance(next_seg, int) else {}
            current = current[segment]

    leaf = path[-1]
    if isinstance(leaf, int):
        while len(current) <= leaf:
            current.append(None)
        current[leaf] = value
    elif isinstance(current, MutableMapping):
        current[leaf] = value


def _delete_path(root: Any, path: FieldPath) -> Any:
    if not path:
        return missing
    parent = _read_path(root, path[:-1], default=UNSET)
    if parent is UNSET:
        return missing
    leaf = path[-1]
    if isinstance(leaf, int):
        if isinstance(parent, list) and 0 <= leaf < len(parent):
            return parent.pop(leaf)
        return missing
    if isinstance(parent, MutableMapping):
        return parent.pop(leaf, missing)
    return missing


@dataclass
class _RunState:
    root_schema: ObjectNode | None = None
    deleted_paths: set[FieldPath] = field(default_factory=set)
    extras_expanded_paths: set[FieldPath] = field(default_factory=set)


@dataclass
class FieldContext:
    """Context passed to tree-aware validators."""

    path: FieldPath
    value: Any
    parent: dict[str, Any] | list[Any]
    root: dict[str, Any]
    errors: list[str]
    all_errors: dict[str, Any]
    context: Context
    dropped: bool = False
    child_errors: dict[str, Any] = field(default_factory=dict)
    _halt_on_drop: bool = False
    _state: _RunState | None = None

    @property
    def has_errors(self) -> bool:
        return bool(self.errors or self.child_errors or self.all_errors)

    @property
    def name(self) -> PathSegment | None:
        return self.path[-1] if self.path else None

    def drop(self) -> None:
        self.dropped = True
        self._halt_on_drop = True

    def add_error(
        self,
        message: str,
        path: str | Sequence[PathSegment] | None = None,
    ) -> None:
        if path is None:
            self.errors.append(message)
        else:
            _record_error_at(self.all_errors, _parse_path(path), message)

    def get_sibling(self, field_name: str, default: Any = missing) -> Any:
        if isinstance(self.parent, Mapping):
            return self.parent.get(field_name, default)
        return default

    def set_sibling(self, field_name: str, value: Any) -> None:
        if isinstance(self.parent, MutableMapping):
            self.parent[field_name] = value

    def get_path(
        self,
        path: str | Sequence[PathSegment],
        default: Any = missing,
    ) -> Any:
        return _read_path(self.root, _parse_path(path), default=default)


class _FlatDataProxy(MutableMapping[FlattenKey, Any]):
    """Navl-compatible flat-dict view over a tree for legacy 4-arg validators."""

    def __init__(self, field_ctx: FieldContext) -> None:
        self._ctx = field_ctx

    def __getitem__(self, key: FlattenKey) -> Any:
        if key == self._ctx.path:
            if self._ctx.dropped:
                raise KeyError(key)
            return self._ctx.value
        val = _read_path(self._ctx.root, key, default=UNSET)
        if val is UNSET:
            flat = self._flatten_keys()
            if key in flat:
                return flat[key]
            raise KeyError(key)
        return val

    def __setitem__(self, key: FlattenKey, value: Any) -> None:
        if key == self._ctx.path:
            self._ctx.value = value
            self._ctx.dropped = False
            if self._ctx.path:
                _write_path(self._ctx.root, self._ctx.path, value)
            return
        if self._ctx._state is not None:
            self._ctx._state.deleted_paths.discard(key)
        _write_path(self._ctx.root, key, value)

    def __delitem__(self, key: FlattenKey) -> None:
        if key == self._ctx.path:
            self._ctx.dropped = True
            self._ctx.value = missing
            _delete_path(self._ctx.root, key)
            if (
                self._ctx._state is not None
                and key
                and key[-1] == "__extras"
            ):
                self._ctx._state.extras_expanded_paths.add(key[:-1])
            return
        removed = _delete_path(self._ctx.root, key)
        if removed is missing:
            raise KeyError(key)
        if self._ctx._state is not None:
            self._ctx._state.deleted_paths.add(key)

    def _flatten_keys(self) -> dict[FlattenKey, Any]:
        flat: dict[FlattenKey, Any] = {}
        state = self._ctx._state
        root_schema = state.root_schema if state is not None else None
        expanded = state.extras_expanded_paths if state is not None else set()

        def _walk(
            obj: Any, prefix: FieldPath, node: SchemaNode | None
        ) -> None:
            if not isinstance(obj, dict):
                return
            if (
                isinstance(node, ObjectNode)
                and prefix
                and not node.fields
                and prefix not in expanded
                and "__extras" not in obj
                and obj
            ):
                flat[prefix + ("__extras",)] = dict(obj)
                return
            for k, v in obj.items():
                next_p = prefix + (k,)
                child_node = (
                    node.fields.get(k) if isinstance(node, ObjectNode) else None
                )
                if isinstance(v, list) and v and isinstance(v[0], dict):
                    item_node = (
                        child_node.item if isinstance(child_node, ListNode) else None
                    )
                    for idx, item in enumerate(v):
                        _walk(item, next_p + (idx,), item_node)
                else:
                    flat[next_p] = v

        _walk(self._ctx.root, (), root_schema)
        if not self._ctx.dropped and self._ctx.path:
            flat[self._ctx.path] = self._ctx.value
        return flat

    def __iter__(self):
        return iter(self._flatten_keys())

    def __len__(self) -> int:
        return len(self._flatten_keys())


class _FlatErrorBucket(list[str]):
    def __init__(self, field_ctx: FieldContext, key: FlattenKey) -> None:
        super().__init__()
        self._ctx = field_ctx
        self._key = key

    def append(self, item: str) -> None:
        super().append(item)
        if self._key == self._ctx.path:
            self._ctx.errors.append(item)
        else:
            _record_error_at(self._ctx.all_errors, self._key, item)


class _FlatErrorProxy(dict[FlattenKey, list[str]]):
    def __init__(self, field_ctx: FieldContext) -> None:
        super().__init__()
        self._ctx = field_ctx

    def __missing__(self, key: FlattenKey) -> list[str]:
        bucket = _FlatErrorBucket(self._ctx, key)
        self[key] = bucket
        return bucket


def _callable_arity(fn: Callable[..., Any]) -> int:
    try:
        return fn.__code__.co_argcount
    except AttributeError:
        sig = inspect.signature(fn)
        return sum(
            1
            for p in sig.parameters.values()
            if p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
            and p.default is inspect.Parameter.empty
        )


def _invoke_validator(
    spec: ValidatorSpec,
    field_ctx: FieldContext,
) -> None:
    fn = _resolve_validator(spec)
    try:
        if is_tree_validator(fn):
            result = fn(field_ctx)
            if not field_ctx.dropped and result is not None:
                field_ctx.value = result
            elif not field_ctx.dropped and result is None:
                # Allow explicit None return only if value was set on ctx or returned
                pass
            return

        arity = _callable_arity(fn)
        if arity == 1:
            field_ctx.value = fn(field_ctx.value)
        elif arity == 2:
            field_ctx.value = fn(field_ctx.value, field_ctx.context)
        elif arity == 4:
            flat_data = _FlatDataProxy(field_ctx)
            flat_errors = _FlatErrorProxy(field_ctx)
            fn(field_ctx.path, flat_data, flat_errors, field_ctx.context)
        else:
            raise TypeError(
                f"Wrong number of arguments for {getattr(fn, '__name__', fn)!r} "
                f"(expected 1, 2, 4, or @tree_validator): {arity}"
            )
    except Invalid as exc:
        field_ctx.errors.append(exc.error)


def _run_pipeline(
    validators: Sequence[ValidatorSpec],
    field_ctx: FieldContext,
) -> bool:
    """Run validators on ``field_ctx``. Returns False if ``StopOnError`` halted it."""
    for spec in validators:
        try:
            _invoke_validator(spec, field_ctx)
        except StopOnError:
            return False
        if field_ctx.dropped and field_ctx._halt_on_drop:
            return False
    return True


def _merge_errors(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key, val in source.items():
        if key not in target:
            target[key] = val
        elif isinstance(target[key], list) and isinstance(val, list):
            if (
                target[key]
                and isinstance(target[key][0], dict)
                and val
                and isinstance(val[0], dict)
            ):
                while len(target[key]) < len(val):
                    target[key].append({})
                for idx, item in enumerate(val):
                    if isinstance(item, dict):
                        _merge_errors(target[key][idx], item)
            else:
                target[key].extend(val)
        elif isinstance(target[key], dict) and isinstance(val, dict):
            _merge_errors(target[key], val)
        else:
            target[key] = val


def _clean_errors(errors: Any) -> Any:
    if isinstance(errors, dict):
        cleaned: dict[str, Any] = {}
        for k, v in errors.items():
            c = _clean_errors(v)
            if c:
                cleaned[k] = c
        return cleaned
    if isinstance(errors, list):
        if not errors:
            return []
        if all(isinstance(item, dict) for item in errors):
            cleaned_list = [_clean_errors(item) for item in errors]
            return cleaned_list if any(cleaned_list) else []
        return [item for item in errors if item]
    return errors


@dataclass
class SchemaNode:
    """Base node in the CKAN validation tree."""

    before_validators: list[ValidatorSpec] = field(default_factory=list)
    core_validators: list[ValidatorSpec] = field(default_factory=list)
    after_validators: list[ValidatorSpec] = field(default_factory=list)
    required: Condition = False
    has_default: bool = False
    default: Any = UNSET
    default_factory: Callable[[], Any] | None = None
    nullable: Condition = False
    ignored: Condition = False
    forbidden: Condition = False
    pass_missing_to_validators: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def prepend(self, *validators: ValidatorSpec) -> SchemaNode:
        self.before_validators = list(validators) + self.before_validators
        return self

    def before(self, *validators: ValidatorSpec) -> SchemaNode:
        self.before_validators.extend(validators)
        return self

    def append(self, *validators: ValidatorSpec) -> SchemaNode:
        self.after_validators.extend(validators)
        return self

    def after(self, *validators: ValidatorSpec) -> SchemaNode:
        self.after_validators.extend(validators)
        return self

    def set_required(self, when: Condition = True) -> SchemaNode:
        self.required = when
        if when is True:
            self.has_default = False
            self.default = UNSET
            self.default_factory = None
            self.ignored = False
            self.forbidden = False
            self.pass_missing_to_validators = False
        elif callable(when):
            self.pass_missing_to_validators = False
        return self

    def set_optional(
        self,
        default: Any = UNSET,
        default_factory: Callable[[], Any] | None = None,
        *,
        when: Callable[[FieldContext], bool] | None = None,
    ) -> SchemaNode:
        if when is not None:
            prev_required = self.required
            self.required = lambda fc: (
                _eval_condition(prev_required, fc) and not when(fc)
            )
        else:
            self.required = False
            self.ignored = False
            self.forbidden = False
        self.pass_missing_to_validators = False
        if default_factory is not None:
            self.has_default = True
            self.default = UNSET
            self.default_factory = default_factory
        elif default is not UNSET:
            self.has_default = True
            self.default = default
            self.default_factory = None
        return self

    def set_nullable(self, when: Condition = True) -> SchemaNode:
        self.nullable = when
        return self

    def ignore(self, when: Condition = True) -> SchemaNode:
        self.ignored = when
        if when is True:
            self.required = False
            self.forbidden = False
            self.pass_missing_to_validators = False
        return self

    def forbid(self, when: Condition = True) -> SchemaNode:
        self.forbidden = when
        if when is True:
            self.required = False
            self.ignored = False
            self.pass_missing_to_validators = False
        return self

    def _make_check_ctx(
        self,
        value: Any,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
    ) -> FieldContext:
        return FieldContext(
            path=path,
            value=value,
            parent=parent,
            root=root,
            errors=[],
            all_errors=all_errors,
            context=context,
        )

    def _is_ignored(self, check_ctx: FieldContext) -> bool:
        return _eval_condition(self.ignored, check_ctx)

    def _is_forbidden(self, check_ctx: FieldContext) -> bool:
        return _eval_condition(self.forbidden, check_ctx)

    def _is_required(self, check_ctx: FieldContext) -> bool:
        return _eval_condition(self.required, check_ctx)

    def _is_nullable(self, check_ctx: FieldContext) -> bool:
        return _eval_condition(self.nullable, check_ctx)

    def clear_validators(self) -> SchemaNode:
        self.before_validators.clear()
        self.core_validators.clear()
        self.after_validators.clear()
        return self

    def resolve_default(self) -> Any:
        if self.default_factory is not None:
            return self.default_factory()
        return copy.deepcopy(self.default)

    def clone(self) -> SchemaNode:
        return SchemaNode(
            before_validators=list(self.before_validators),
            core_validators=list(self.core_validators),
            after_validators=list(self.after_validators),
            required=self.required,
            has_default=self.has_default,
            default=copy.deepcopy(self.default) if self.default is not UNSET else UNSET,
            default_factory=self.default_factory,
            nullable=self.nullable,
            ignored=self.ignored,
            forbidden=self.forbidden,
            pass_missing_to_validators=self.pass_missing_to_validators,
            metadata=copy.deepcopy(self.metadata),
        )

    def _has_on_missing_validators(self) -> bool:
        if self.pass_missing_to_validators:
            return True
        all_v = self.before_validators + self.core_validators + self.after_validators
        return any(
            getattr(_resolve_validator(v), "_tree_on_missing", False) for v in all_v
        )

    def validate_node(
        self,
        value: Any,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
        *,
        partial: bool = False,
        _state: _RunState | None = None,
    ) -> tuple[Any, bool, Any]:
        """Validate ``value`` and return ``(validated_value, keep, node_errors)``."""
        raise NotImplementedError


@dataclass
class FieldNode(SchemaNode):
    """Leaf node representing a single value."""

    def clone(self) -> FieldNode:
        base = super().clone()
        return FieldNode(**base.__dict__)

    def validate_node(
        self,
        value: Any,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
        *,
        partial: bool = False,
        _state: _RunState | None = None,
    ) -> tuple[Any, bool, Any]:
        check_ctx = self._make_check_ctx(value, path, parent, root, all_errors, context)
        if self._is_ignored(check_ctx):
            return missing, False, []

        if value is missing:
            if _state is not None and path in _state.deleted_paths:
                return self._handle_deleted(
                    path, parent, root, all_errors, context, _state
                )
            return self._handle_missing(
                check_ctx,
                path,
                parent,
                root,
                all_errors,
                context,
                partial=partial,
                _state=_state,
            )

        if self._is_forbidden(check_ctx):
            if value:
                key_name = path[-1] if path else ""
                msg = _("The input field %(name)s was not expected.") % {
                    "name": key_name
                }
                return missing, False, [msg]
            return missing, False, []

        errors: list[str] = []
        field_ctx = FieldContext(
            path=path,
            value=value,
            parent=parent,
            root=root,
            errors=errors,
            all_errors=all_errors,
            context=context,
            _state=_state,
        )

        if not _run_pipeline(self.before_validators, field_ctx):
            return field_ctx.value, not field_ctx.dropped, errors
        if not (field_ctx.value is None and self._is_nullable(field_ctx)):
            if not _run_pipeline(self.core_validators, field_ctx):
                return field_ctx.value, not field_ctx.dropped, errors
        _run_pipeline(self.after_validators, field_ctx)

        keep = not field_ctx.dropped and field_ctx.value is not missing
        return field_ctx.value, keep, errors

    def _handle_deleted(
        self,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
        _state: _RunState | None,
    ) -> tuple[Any, bool, Any]:
        errors: list[str] = []
        field_ctx = FieldContext(
            path=path,
            value=None,
            parent=parent,
            root=root,
            errors=errors,
            all_errors=all_errors,
            context=context,
            dropped=True,
            _state=_state,
        )
        _run_pipeline(self.core_validators, field_ctx)
        return missing, False, errors

    def _handle_missing(
        self,
        check_ctx: FieldContext,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
        *,
        partial: bool,
        _state: _RunState | None = None,
    ) -> tuple[Any, bool, Any]:
        if self._is_forbidden(check_ctx):
            return missing, False, []

        if not partial and self._is_required(check_ctx):
            return missing, False, [_("Missing value")]

        if self.has_default and not partial:
            default_val = self.resolve_default()
            errors: list[str] = []
            field_ctx = FieldContext(
                path=path,
                value=default_val,
                parent=parent,
                root=root,
                errors=errors,
                all_errors=all_errors,
                context=context,
                _state=_state,
            )
            _run_pipeline(self.after_validators, field_ctx)
            return field_ctx.value, not field_ctx.dropped, errors

        if self._has_on_missing_validators() and not partial:
            errors = []
            field_ctx = FieldContext(
                path=path,
                value=missing,
                parent=parent,
                root=root,
                errors=errors,
                all_errors=all_errors,
                context=context,
                _state=_state,
            )
            if _run_pipeline(self.before_validators, field_ctx):
                if _run_pipeline(self.core_validators, field_ctx):
                    _run_pipeline(self.after_validators, field_ctx)
            keep = not field_ctx.dropped and field_ctx.value is not missing
            return field_ctx.value, keep, errors

        return missing, False, []


@dataclass
class ObjectNode(SchemaNode):
    """Mapping node containing named child ``SchemaNode``s."""

    fields: dict[str, SchemaNode] = field(default_factory=dict)
    unknown: UnknownPolicy = "ignore"
    extras_validators: list[ValidatorSpec] = field(default_factory=list)
    junk_validators: list[ValidatorSpec] = field(default_factory=list)

    def clone(self) -> ObjectNode:
        base = super().clone()
        return ObjectNode(
            **base.__dict__,
            fields={k: v.clone() for k, v in self.fields.items()},
            unknown=self.unknown,
            extras_validators=list(self.extras_validators),
            junk_validators=list(self.junk_validators),
        )

    def validate_node(
        self,
        value: Any,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
        *,
        partial: bool = False,
        _state: _RunState | None = None,
    ) -> tuple[Any, bool, Any]:
        check_ctx = self._make_check_ctx(value, path, parent, root, all_errors, context)
        if self._is_ignored(check_ctx):
            return missing, False, {}

        if value is missing:
            if not partial and self._is_required(check_ctx):
                return missing, False, [_("Missing value")]
            if self.has_default and not partial:
                return self.resolve_default(), True, {}
            return missing, False, {}

        if self._is_forbidden(check_ctx):
            if value:
                key_name = path[-1] if path else ""
                msg = _("The input field %(name)s was not expected.") % {
                    "name": key_name
                }
                return missing, False, [msg]
            return missing, False, {}

        node_errors: dict[str, Any] = {}
        pre_errors: list[str] = []
        pre_val = dict(value) if isinstance(value, Mapping) else value
        pre_root = pre_val if (not path and isinstance(pre_val, dict)) else root
        pre_ctx = FieldContext(
            path=path,
            value=pre_val,
            parent=parent,
            root=pre_root,
            errors=pre_errors,
            all_errors=all_errors,
            context=context,
            _state=_state,
        )
        if not _run_pipeline(self.before_validators, pre_ctx):
            return pre_ctx.value, not pre_ctx.dropped, pre_errors or node_errors

        if pre_ctx.value is None and self._is_nullable(pre_ctx):
            return None, True, pre_errors

        if not isinstance(pre_ctx.value, Mapping):
            pre_errors.append(_("Must be a dictionary"))
            return pre_ctx.value, False, pre_errors

        return self._validate_mapping(
            dict(pre_ctx.value),
            path,
            parent,
            root,
            all_errors,
            node_errors,
            pre_errors,
            context,
            partial=partial,
            _state=_state,
        )

    def _validate_fields(
        self,
        raw_mapping: dict[str, Any],
        output: dict[str, Any],
        path: FieldPath,
        active_root: dict[str, Any],
        all_errors: dict[str, Any],
        node_errors: dict[str, Any],
        context: Context,
        *,
        partial: bool,
        _state: _RunState | None = None,
    ) -> None:
        initial_list_lens = {
            k: len(v)
            for k, v in raw_mapping.items()
            if isinstance(v, list) and isinstance(self.fields.get(k), ListNode)
        }
        ordered_fields = [
            (k, n) for k, n in self.fields.items() if isinstance(n, FieldNode)
        ] + [
            (k, n) for k, n in self.fields.items() if not isinstance(n, FieldNode)
        ]

        for field_name, child_node in ordered_fields:
            raw_val = output.get(field_name, missing)
            appended_tail: list[Any] = []
            if isinstance(child_node, ListNode) and isinstance(raw_val, list):
                orig_len = initial_list_lens.get(field_name, 0)
                if len(raw_val) > orig_len:
                    appended_tail = raw_val[orig_len:]
                    raw_val = raw_val[:orig_len] if orig_len > 0 else missing
            val, keep, err = child_node.validate_node(
                raw_val,
                path + (field_name,),
                output,
                active_root,
                all_errors,
                context,
                partial=partial,
                _state=_state,
            )
            if appended_tail:
                base_list = val if (keep and isinstance(val, list)) else []
                output[field_name] = base_list + appended_tail
            elif keep:
                output[field_name] = val
            elif raw_val is missing and err:
                output[field_name] = missing
            else:
                output.pop(field_name, None)
            if err:
                node_errors[field_name] = err

        for k in [k for k, v in output.items() if v is missing]:
            output.pop(k, None)

    def _validate_mapping(
        self,
        raw_mapping: dict[str, Any],
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        node_errors: dict[str, Any],
        pre_errors: list[str],
        context: Context,
        *,
        partial: bool,
        _state: _RunState | None = None,
    ) -> tuple[Any, bool, Any]:
        unknown_data = {k: v for k, v in raw_mapping.items() if k not in self.fields}
        output: dict[str, Any] = {
            k: v for k, v in raw_mapping.items() if k in self.fields
        }
        active_root = output if not path else root
        if path:
            _write_path(root, path, output)

        self._validate_fields(
            raw_mapping,
            output,
            path,
            active_root,
            all_errors,
            node_errors,
            context,
            partial=partial,
            _state=_state,
        )

        self._apply_unknown_policy(
            unknown_data,
            output,
            path,
            active_root,
            all_errors,
            node_errors,
            context,
            _state=_state,
        )

        post_errors: list[str] = list(pre_errors)
        post_ctx = FieldContext(
            path=path,
            value=output,
            parent=parent,
            root=active_root,
            errors=post_errors,
            all_errors=all_errors,
            context=context,
            child_errors=node_errors,
            _state=_state,
        )
        if _run_pipeline(self.core_validators, post_ctx):
            _run_pipeline(self.after_validators, post_ctx)

        if self.junk_validators:
            self._run_junk_validators(
                output,
                path,
                active_root,
                all_errors,
                node_errors,
                context,
                _state=_state,
            )

        if post_errors:
            node_errors.setdefault("__after", []).extend(post_errors)

        if not path and all_errors:
            _merge_errors(node_errors, all_errors)

        return post_ctx.value, not post_ctx.dropped, node_errors

    def _run_extras_validators(
        self,
        unknown_data: dict[str, Any],
        output: dict[str, Any],
        path: FieldPath,
        root: dict[str, Any],
        all_errors: dict[str, Any],
        node_errors: dict[str, Any],
        context: Context,
        *,
        _state: _RunState | None = None,
    ) -> None:
        extras_val = unknown_data if unknown_data else missing
        extras_errors: list[str] = []
        extras_ctx = FieldContext(
            path=path + ("__extras",),
            value=extras_val,
            parent=output,
            root=root,
            errors=extras_errors,
            all_errors=all_errors,
            context=context,
            _state=_state,
        )
        if extras_val is not missing:
            output["__extras"] = extras_val
        _run_pipeline(self.extras_validators, extras_ctx)
        if extras_ctx.dropped or extras_ctx.value is missing:
            output.pop("__extras", None)
        else:
            output["__extras"] = extras_ctx.value
        if extras_errors:
            node_errors["__extras"] = extras_errors

    def _run_junk_validators(
        self,
        output: dict[str, Any],
        path: FieldPath,
        root: dict[str, Any],
        all_errors: dict[str, Any],
        node_errors: dict[str, Any],
        context: Context,
        *,
        _state: _RunState | None = None,
    ) -> None:
        junk_val = output.get("__junk", missing)
        junk_errors: list[str] = []
        junk_ctx = FieldContext(
            path=path + ("__junk",),
            value=junk_val,
            parent=output,
            root=root,
            errors=junk_errors,
            all_errors=all_errors,
            context=context,
            _state=_state,
        )
        _run_pipeline(self.junk_validators, junk_ctx)
        if junk_ctx.dropped or junk_ctx.value is missing:
            output.pop("__junk", None)
        else:
            output["__junk"] = junk_ctx.value
        if junk_errors:
            node_errors["__junk"] = junk_errors

    def _apply_unknown_policy(
        self,
        unknown_data: dict[str, Any],
        output: dict[str, Any],
        path: FieldPath,
        root: dict[str, Any],
        all_errors: dict[str, Any],
        node_errors: dict[str, Any],
        context: Context,
        *,
        _state: _RunState | None = None,
    ) -> None:
        if self.extras_validators:
            self._run_extras_validators(
                unknown_data,
                output,
                path,
                root,
                all_errors,
                node_errors,
                context,
                _state=_state,
            )
            return

        if not unknown_data:
            return
        if self.unknown == "keep":
            for k, v in unknown_data.items():
                output.setdefault(k, v)
        elif self.unknown == "collect":
            output["__extras"] = unknown_data
        elif self.unknown == "forbid":
            for k in unknown_data:
                node_errors[k] = [
                    _("The input field %(name)s was not expected.") % {"name": k}
                ]


@dataclass
class ListNode(SchemaNode):
    """Sequence node where each element is validated by ``item``."""

    item: SchemaNode = field(default_factory=FieldNode)

    def clone(self) -> ListNode:
        base = super().clone()
        return ListNode(**base.__dict__, item=self.item.clone())

    def validate_node(
        self,
        value: Any,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
        *,
        partial: bool = False,
        _state: _RunState | None = None,
    ) -> tuple[Any, bool, Any]:
        check_ctx = self._make_check_ctx(value, path, parent, root, all_errors, context)
        if self._is_ignored(check_ctx):
            return missing, False, []

        if value is missing:
            if not partial and self._is_required(check_ctx):
                return missing, False, [_("Missing value")]
            if self.has_default and not partial:
                return self.resolve_default(), True, []
            return missing, False, []

        if self._is_forbidden(check_ctx):
            if value:
                key_name = path[-1] if path else ""
                msg = _("The input field %(name)s was not expected.") % {
                    "name": key_name
                }
                return missing, False, [msg]
            return missing, False, []

        pre_errors: list[str] = []
        pre_ctx = FieldContext(
            path=path,
            value=value,
            parent=parent,
            root=root,
            errors=pre_errors,
            all_errors=all_errors,
            context=context,
            _state=_state,
        )
        if not _run_pipeline(self.before_validators, pre_ctx):
            return pre_ctx.value, not pre_ctx.dropped, pre_errors

        if pre_ctx.value is None and self._is_nullable(pre_ctx):
            return None, True, pre_errors

        if not isinstance(pre_ctx.value, list):
            pre_errors.append(_("Must be a list"))
            return pre_ctx.value, False, pre_errors

        return self._validate_items(
            pre_ctx.value,
            path,
            parent,
            root,
            all_errors,
            pre_errors,
            context,
            partial=partial,
            _state=_state,
        )

    @staticmethod
    def _record_item_error(
        item_errors: list[Any], err: Any, *, is_object_list: bool
    ) -> bool:
        if err:
            if is_object_list:
                item_errors.append(err if isinstance(err, dict) else {"__item": err})
            elif isinstance(err, list):
                item_errors.extend(err)
            else:
                item_errors.append(err)
            return True
        if is_object_list:
            item_errors.append({})
        return False

    def _validate_items(
        self,
        items: list[Any],
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        pre_errors: list[str],
        context: Context,
        *,
        partial: bool,
        _state: _RunState | None = None,
    ) -> tuple[Any, bool, Any]:
        validated: list[Any] = []
        kept: list[Any] = []
        item_errors: list[Any] = []
        has_item_error = False
        is_object_list = isinstance(self.item, ObjectNode)
        drop_empty = bool(self.metadata.get("drop_empty_items"))
        if path:
            _write_path(root, path, validated)

        for idx, raw_item in enumerate(items):
            val, keep, err = self.item.validate_node(
                raw_item,
                path + (idx,),
                validated,
                root,
                all_errors,
                context,
                partial=partial,
                _state=_state,
            )
            if self._record_item_error(item_errors, err, is_object_list=is_object_list):
                has_item_error = True
            if keep and not (drop_empty and is_object_list and val == {}):
                kept.append(val)

        validated[:] = kept

        post_errors: list[str] = list(pre_errors)
        post_ctx = FieldContext(
            path=path,
            value=validated,
            parent=parent,
            root=root,
            errors=post_errors,
            all_errors=all_errors,
            context=context,
            _state=_state,
        )
        if _run_pipeline(self.core_validators, post_ctx):
            _run_pipeline(self.after_validators, post_ctx)

        if post_errors:
            return post_ctx.value, not post_ctx.dropped, post_errors
        final_errors: Any = item_errors if has_item_error else []
        return post_ctx.value, not post_ctx.dropped, final_errors


def validate_tree(
    root_node: ObjectNode,
    data: DataDict,
    context: Context | None = None,
    *,
    partial: bool = False,
) -> tuple[DataDict, ErrorDict]:
    """Validate ``data`` against ``root_node`` into ``(data_dict, error_dict)``."""
    schema_keys = root_node.metadata.get("navl_schema_keys") or list(
        root_node.fields.keys()
    )
    ctx: Context = Context(context or {}, schema_keys=list(schema_keys))
    all_errors: dict[str, Any] = {}
    state = _RunState(root_schema=root_node)
    validated, _keep, raw_errors = root_node.validate_node(
        data,
        (),
        data,
        {},
        all_errors,
        ctx,
        partial=partial,
        _state=state,
    )
    cleaned_errors = _clean_errors(raw_errors)
    result_data = validated if isinstance(validated, dict) else {}
    return result_data, cleaned_errors
