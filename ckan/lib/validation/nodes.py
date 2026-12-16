from __future__ import annotations

import copy
import inspect
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from typing_extensions import override

from ckan.common import _
from ckan.types import Context, DataDict, ErrorDict, FlattenKey, Validator

from .exc import Invalid, StopOnError, missing
from .validator import get_validator

UnknownPolicy = Literal["ignore", "keep", "forbid", "collect"]
PathSegment = str | int
FieldPath = tuple[PathSegment, ...]
TreeValidatorFn = Callable[["FieldContext"], Any]
ValidatorSpec = Validator | TreeValidatorFn | str
Predicate = Callable[["FieldContext"], bool]
Condition = bool | Predicate


def _eval_condition(condition: Condition, field_ctx: FieldContext) -> bool:
    return condition(field_ctx) if callable(condition) else condition


@dataclass(frozen=True)
class _Unless:
    """Wrapper for combining a base condition with one or more guard conditions.

    This is used to implement the `unless` logic, where the base condition is
    evaluated only if none of the guard conditions are satisfied. For example,
    `field.forbid().optional(is_sysadmin)` will produce filed, which is
    forbidden for standard user and optional for sysadmin.

    For simple scenario above it would be easier to write
    `field.forbid(not_sysadmin)`, but when you are combining more than 2
    branches, it may be easier to use combination of calls to
    forbid/ignore/require/optional.
    """

    base: Condition
    guards: tuple[Predicate, ...]

    def __call__(self, fc: FieldContext) -> bool:
        if any(guard(fc) for guard in self.guards):
            return False
        return _eval_condition(self.base, fc)


def _unless(guard: Predicate, prev: Condition) -> Condition:
    """Rely on previous condition unless guard is truthy."""
    # this is pure logic. `_unless(is_admin, False)`. If user is admin, result
    # is `False` because of guard. If user is not an adming, result is `False`
    # because of static second argument of the `_unless`. So it's cheaper to
    # directly return constant result here.
    if prev is False:
        return False

    # when modifiers are chained,
    # i.e. `.optional(...).required(...).forbidden(...)`, `prev` will be
    # already wrapped into `_Unless`. For this scenario, keep existing guards,
    # so that new elements does not forget previously configured conditions.
    if isinstance(prev, _Unless):
        # in this way we avoid additional work when identical conditions are
        # added for the same
        # flag. I.e. `.optional(is_admin).optional(is_admin)` detects duplicate
        # condition and ignores second occurence. I cannot imagine situation
        # where we want to check the same thing multiple times, unless user
        # relies on some nasty side-effects of the condition. Still, if you
        # find that repeatingly calling the same condition may have sense, feel
        # free to drop this conditional block - it only exists for slight
        # performance improvements.
        if guard in prev.guards:
            return prev
        return _Unless(prev.base, (*prev.guards, guard))

    return _Unless(prev, (guard,))


# we'll have built-in sentinels in python v3.15 to replace this object.
UNSET = object()


@dataclass
class FieldContext:
    """Context passed to tree-aware validators.

    The field context provides access to the field's value, its location in the
    data structure, and the ability to record errors or modify the field's
    value during validation.

    Example::

        @tree_validator
        def validate_positive(field_ctx: FieldContext):
            if field_ctx.value < 0:
                field_ctx.add_error("Value must be positive")
                field_ctx.value = 0  # Optionally modify the value

    """

    path: FieldPath
    """Path to the field being validated, e.g. ``("parent", 0, "child")``."""

    # the value of the field itself.
    value: Any
    """Current value of the field being validated."""

    # the dictionary that contains the field. In case of nested structures,
    # such as list of resoruces, ``parent`` contains a dictionary with the
    # currently validated resource.
    parent: dict[str, Any] | list[Any]
    """Parent mapping containing the field being validated."""

    # the top-level dictionary with data. When validating top level vields,
    # this is the same as ``parent``.
    root: dict[str, Any]
    """Root dictionary of the entire data structure being validated."""

    errors: list[str]
    """List of error messages for this field."""

    # this is similar to ``root``, but for errors.
    all_errors: dict[str, Any]
    """Root dictionary with all errors."""

    context: Context
    """CKAN validation context."""

    dropped: bool = False
    """Whether the field is going to be removed from ``parent``."""

    child_errors: dict[str, Any] = field(default_factory=dict)
    """Container for object errors used during execution of before/after hooks."""

    # LEGACY(4-arg): distinguishes FieldContext.drop() (halts pipeline) from
    # 4-arg ``del data[key]`` which must continue (e.g. keep_extras + free_tags_only).
    _halt_on_drop: bool = False

    @property
    def has_errors(self) -> bool:
        """Any error has been recorded on the node, its children, or the root tree"""
        return bool(self.errors or self.child_errors or self.all_errors)

    @property
    def name(self) -> PathSegment | None:
        """Return the last segment of the field's path when it's not empty."""
        return self.path[-1] if self.path else None

    def drop(self) -> None:
        """Mark the field to be dropped from the parent dictionary or list."""
        self.dropped = True
        self._halt_on_drop = True

    def add_error(
        self,
        message: str,
        path: str | Sequence[PathSegment] | None = None,
    ) -> None:
        """Add an error message to the field context.

        If ``path`` is provided, the error will be recorded at that path in
        ``all_errors``. Otherwise, it will be added to the current field's
        ``errors`` list.
        """
        if path is None:
            self.errors.append(message)
        else:
            _record_error_at(self.all_errors, _parse_path(path), message)

    def get_sibling(self, field_name: str, default: Any = missing) -> Any:
        """Read sibling field from ``parent`` dictionary.


        Example::

            field_ctx.get_sibling("new_field")

            # the same can be written as
            field_ctx.parent["new_field"]

            # or
            field_ctx.get_path(field_ctx.path[:-1] + ("new_field",))

        """
        if isinstance(self.parent, dict):
            return self.parent.get(field_name, default)
        return default

    def set_sibling(self, field_name: str, value: Any) -> None:
        """Set sibling field in the ``parent`` dictionary."""
        if isinstance(self.parent, dict):
            self.parent[field_name] = value

    def get_path(
        self,
        path: str | Sequence[PathSegment],
        default: Any = missing,
    ) -> Any:
        """Read any value in the root dictionary.

        Path can be accessed either by dot-string (``"address.city"``,
        ``"resources.0.name"``) or tuple path(``("resources", 0, "name")``)."""
        return _read_path(self.root, _parse_path(path), default=default)


@dataclass
class SchemaNode:
    """Base node in the CKAN validation tree."""

    before_validators: list[ValidatorSpec] = field(default_factory=list)
    """Validators to run before the core validation logic.

    These can be used to preprocess or transform the input value before the
    main validation occurs.
    """

    core_validators: list[ValidatorSpec] = field(default_factory=list)
    """Validators that implement the main validation logic for the node.

    These are the primary validators that enforce the schema's rules and
    constraints on the input data.
    """

    after_validators: list[ValidatorSpec] = field(default_factory=list)
    """Validators to run after the core validation logic.

    These can be used to perform additional checks or transformations after the
    main validation has completed.
    """

    required: Condition = False
    """Whether the field is required.

    Can be a boolean or a callable that takes a FieldContext and returns a boolean.
    """

    default: Any = UNSET
    """Default value for the field if it is missing."""

    default_factory: Callable[[], Any] | None = None
    """Callable that returns a default value for the field if it is missing."""

    nullable: Condition = False
    """Whether the field can be None."""

    ignored: Condition = False
    """Whether the field should be ignored during validation."""

    forbidden: Condition = False
    """Whether the field is forbidden and should not be present in the input data."""

    # LEGACY(4-arg): navl validators (e.g. default, convert_from_extras) expect
    # to be called with ``missing`` when a field is absent.
    pass_missing_to_validators: bool = False
    """Whether to pass missing values to validators that support it.

    This option works as a bridge to 4-argument navl-validator and may be
    removed in future. The recommended alternative is to use
    ``@tree_validator(on_missing=True)``.

    """

    metadata: dict[str, Any] = field(default_factory=dict)
    """Additional metadata for the node, used to store arbitrary information."""

    def before(self, *validators: ValidatorSpec, prepend: bool = False) -> SchemaNode:
        """Add validators to run before the core validation logic."""
        if prepend:
            self.before_validators = list(validators) + self.before_validators
        else:
            self.before_validators.extend(validators)
        return self

    def after(self, *validators: ValidatorSpec, prepend: bool = False) -> SchemaNode:
        """Add validators to run after the core validation logic."""
        if prepend:
            self.after_validators = list(validators) + self.after_validators
        else:
            self.after_validators.extend(validators)
        return self

    def require(self, when: Predicate | None = None) -> SchemaNode:
        """Mark the field as required.

        When ``when`` is omitted, the field is unconditionally required.
        When ``when`` is a callable, it is evaluated during validation with
        the field context to determine if the field is required.
        """
        if when is None:
            self.required = True
            self.ignored = False
            self.forbidden = False

        else:
            self.required = when
            self.ignored = _unless(when, self.ignored)
            self.forbidden = _unless(when, self.forbidden)

        self.pass_missing_to_validators = False
        return self

    def optional(
        self,
        when: Predicate | None = None,
        *,
        default: Any = UNSET,
        default_factory: Callable[[], Any] | None = None,
    ) -> SchemaNode:
        """Mark the field as non-required, with an optional default value."""
        if when is None:
            self.required = False
            self.ignored = False
            self.forbidden = False

        else:
            self.required = _unless(when, self.required)
            self.ignored = _unless(when, self.ignored)
            self.forbidden = _unless(when, self.forbidden)

        self.pass_missing_to_validators = False
        if default_factory is not None:
            self.default = UNSET
            self.default_factory = default_factory

        elif default is not UNSET:
            self.default = default
            self.default_factory = None

        return self

    def allow_none(self, when: Condition = True) -> SchemaNode:
        """Mark the field as nullable, allowing None values."""
        self.nullable = when
        return self

    def ignore(self, when: Predicate | None = None) -> SchemaNode:
        """Mark the field as ignored during validation."""
        if when is None:
            self.ignored = True
            self.required = False
            self.forbidden = False
            self.pass_missing_to_validators = False

        else:
            self.ignored = when
            self.required = _unless(when, self.required)
            self.forbidden = _unless(when, self.forbidden)
        return self

    def forbid(self, when: Predicate | None = None) -> SchemaNode:
        """Mark the field as forbidden, indicating that it should not be present."""
        if when is None:
            self.forbidden = True
            self.required = False
            self.ignored = False
            self.pass_missing_to_validators = False

        else:
            self.forbidden = when
            self.required = _unless(when, self.required)
            self.ignored = _unless(when, self.ignored)
        return self

    def clear_validators(self) -> SchemaNode:
        """Clear all validators from the node."""
        self.before_validators.clear()
        self.core_validators.clear()
        self.after_validators.clear()
        return self

    @property
    def has_default(self) -> bool:
        """Whether the field will be populated with a default value when missing."""
        return self.default is not UNSET or self.default_factory is not None

    def resolve_default(self) -> Any:
        if self.default_factory is not None:
            return self.default_factory()
        return copy.deepcopy(self.default)

    def _clone_kwargs(self) -> dict[str, Any]:
        """Return a keyword arguments for creating exactly the same node."""
        return {
            "before_validators": list(self.before_validators),
            "core_validators": list(self.core_validators),
            "after_validators": list(self.after_validators),
            "required": self.required,
            "default": copy.deepcopy(self.default)
            if self.default is not UNSET
            else UNSET,
            "default_factory": self.default_factory,
            "nullable": self.nullable,
            "ignored": self.ignored,
            "forbidden": self.forbidden,
            "pass_missing_to_validators": self.pass_missing_to_validators,
            "metadata": copy.deepcopy(self.metadata),
        }

    def clone(self) -> SchemaNode:
        """Return a new instance of the same node type with the same configuration."""
        return type(self)(**self._clone_kwargs())

    def _empty_error(self) -> Any:
        """Return the default empty error structure for this node type.

        For field/list nodes, this is a list of errors, but for object node
        it's a dict with mapping of error fields.

        """
        return []

    def _has_on_missing_validators(self) -> bool:
        """Check if any of the validators are configured to run on missing values."""

        # before and after validators exist for data preparation and
        # post-verification. They are not applied to missing values by default,
        # unless the validator itself is a tree-validator with enabled
        # on-missing flag. Node's ``pass_missing_to_validators`` is ignored for
        # such validators.
        if any(
            _runs_on_missing(_resolve_validator(v), pass_missing=False)
            for v in self.before_validators + self.after_validators
        ):
            return True

        # core validators are applied to missing according to the node's
        # ``pass_missing_to_validators`` flag. Note this applies for 1-, 2-,
        # and 3-argument validators only; tree-validators still can skip if
        # they have ``on_missing=False``. Basically, tree-validdators have full
        # control in their hands; other validators are controlled by node.
        return any(
            _runs_on_missing(
                _resolve_validator(v),
                pass_missing=self.pass_missing_to_validators,
            )
            for v in self.core_validators
        )

    @staticmethod
    def _eval_flag(condition: Condition, get_ctx: Callable[[], FieldContext]) -> bool:
        """Check the state of the ignored/forbidden/required using its condition."""
        if isinstance(condition, bool):
            return condition
        return bool(condition(get_ctx()))

    def _check_presence(
        self,
        value: Any,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
        *,
        partial: bool,
    ) -> tuple[Any, bool, Any] | None:
        """Check presence of field and handle missing, ignored, or forbidden cases.

        Returns a tuple of (validated_value, keep, node_errors) if the field is
        missing, ignored, or forbidden; otherwise returns None to continue
        validation.
        """
        # continue validation if field allowed, not ignored and has value
        if self.ignored is False and self.forbidden is False and value is not missing:
            return None

        # If the field is ignored, return missing value and no errors.
        if self.ignored is True:
            return missing, False, self._empty_error()

        check_ctx: FieldContext | None = None
        # If the ignored condition is a callable, evaluate it with the field context.
        if callable(self.ignored):
            check_ctx = FieldContext(
                path=path,
                value=value,
                parent=parent,
                root=root,
                errors=[],
                all_errors=all_errors,
                context=context,
            )
            if self.ignored(check_ctx):
                return missing, False, self._empty_error()

        if value is missing:
            return self._handle_missing(
                check_ctx,
                path,
                parent,
                root,
                all_errors,
                context,
                partial=partial,
            )

        return self._check_forbidden(
            value, path, parent, root, all_errors, context, check_ctx
        )

    def _check_forbidden(
        self,
        value: Any,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
        check_ctx: FieldContext | None,
    ) -> tuple[Any, bool, Any] | None:
        if self.forbidden is False:
            return None
        if callable(self.forbidden):
            if check_ctx is None:
                check_ctx = FieldContext(
                    path=path,
                    value=value,
                    parent=parent,
                    root=root,
                    errors=[],
                    all_errors=all_errors,
                    context=context,
                )
            if not self.forbidden(check_ctx):
                return None
        if value:
            key_name = path[-1] if path else ""
            msg = _("The input field %(name)s was not expected.") % {"name": key_name}
            return missing, False, [msg]
        return missing, False, self._empty_error()

    def _handle_missing(
        self,
        check_ctx: FieldContext | None,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
        *,
        partial: bool,
    ) -> tuple[Any, bool, Any]:
        empty_err = self._empty_error()

        def get_ctx() -> FieldContext:
            nonlocal check_ctx
            if check_ctx is None:
                check_ctx = FieldContext(
                    path=path,
                    value=missing,
                    parent=parent,
                    root=root,
                    errors=[],
                    all_errors=all_errors,
                    context=context,
                )
            return check_ctx

        if self._eval_flag(self.forbidden, get_ctx):
            return missing, False, empty_err

        if not partial and self._eval_flag(self.required, get_ctx):
            return missing, False, [_("Missing value")]

        if self.has_default and not partial:
            default_val = self.resolve_default()
            if not self.after_validators or (
                default_val is None and self._eval_flag(self.nullable, get_ctx)
            ):
                return default_val, True, empty_err
            errors: list[str] = []
            field_ctx = FieldContext(
                path=path,
                value=default_val,
                parent=parent,
                root=root,
                errors=errors,
                all_errors=all_errors,
                context=context,
            )
            _run_pipeline(self.after_validators, field_ctx)
            return field_ctx.value, not field_ctx.dropped, errors or empty_err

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
            )
            if _run_pipeline(self.before_validators, field_ctx, pass_missing=False):
                if _run_pipeline(
                    self.core_validators,
                    field_ctx,
                    pass_missing=self.pass_missing_to_validators,
                ):
                    _run_pipeline(self.after_validators, field_ctx, pass_missing=False)
            keep = not field_ctx.dropped and field_ctx.value is not missing
            return field_ctx.value, keep, errors or empty_err

        return missing, False, empty_err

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
    ) -> tuple[Any, bool, Any]:
        """Validate ``value`` and return ``(validated_value, keep, node_errors)``."""
        raise NotImplementedError


@dataclass
class FieldNode(SchemaNode):
    """Leaf node representing a single value."""

    @override
    def clone(self) -> FieldNode:
        return FieldNode(**self._clone_kwargs())

    @override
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
    ) -> tuple[Any, bool, Any]:
        """Validate the value and return (validated_value, keep, node_errors)."""
        if early := self._check_presence(
            value, path, parent, root, all_errors, context, partial=partial
        ):
            return early

        errors: list[str] = []
        field_ctx = FieldContext(
            path=path,
            value=value,
            parent=parent,
            root=root,
            errors=errors,
            all_errors=all_errors,
            context=context,
        )

        if not _run_pipeline(self.before_validators, field_ctx):
            return field_ctx.value, not field_ctx.dropped, errors
        if not (field_ctx.value is None and _eval_condition(self.nullable, field_ctx)):
            if not _run_pipeline(self.core_validators, field_ctx):
                return field_ctx.value, not field_ctx.dropped, errors
        _run_pipeline(self.after_validators, field_ctx)

        keep = not field_ctx.dropped and field_ctx.value is not missing
        return field_ctx.value, keep, errors


@dataclass
class ObjectNode(SchemaNode):
    """Mapping node containing named child ``SchemaNode`` instances."""

    fields: dict[str, SchemaNode] = field(default_factory=dict)
    unknown: UnknownPolicy | list[ValidatorSpec] = "ignore"
    # LEGACY(4-arg): navl ``__junk`` hook validators (e.g. empty, ignore_empty).
    junk_validators: list[ValidatorSpec] = field(default_factory=list)

    @override
    def _empty_error(self) -> Any:
        return {}

    @override
    def clone(self) -> ObjectNode:
        return ObjectNode(
            **self._clone_kwargs(),
            fields={k: v.clone() for k, v in self.fields.items()},
            unknown=list(self.unknown)
            if isinstance(self.unknown, list)
            else self.unknown,
            junk_validators=list(self.junk_validators),
        )

    @override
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
    ) -> tuple[Any, bool, Any]:
        if early := self._check_presence(
            value, path, parent, root, all_errors, context, partial=partial
        ):
            return early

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
        )
        if not _run_pipeline(self.before_validators, pre_ctx):
            return pre_ctx.value, not pre_ctx.dropped, pre_errors or node_errors

        if pre_ctx.value is None and _eval_condition(self.nullable, pre_ctx):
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
    ) -> None:
        # LEGACY(4-arg): 4-arg field converters (e.g. convert_to_extras/tags)
        # run during leaf validation and append items into sibling lists; record
        # initial lengths so newly appended items are preserved unvalidated, and
        # run leaf FieldNodes before nested ListNode/ObjectNode fields.
        initial_list_lens = {
            k: len(v)
            for k, v in raw_mapping.items()
            if isinstance(v, list) and isinstance(self.fields.get(k), ListNode)
        }
        ordered_fields = [
            (k, n) for k, n in self.fields.items() if isinstance(n, FieldNode)
        ] + [(k, n) for k, n in self.fields.items() if not isinstance(n, FieldNode)]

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
            )
            if appended_tail:
                base_list = val if (keep and isinstance(val, list)) else []
                output[field_name] = base_list + appended_tail
            elif keep:
                output[field_name] = val
            elif raw_val is missing and err:
                # LEGACY(4-arg): keep ``missing`` visible to subsequent sibling
                # 4-arg validators (e.g. tag_not_in_vocabulary), then strip below.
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
        )

        self._apply_unknown_policy(
            unknown_data,
            output,
            path,
            active_root,
            all_errors,
            node_errors,
            context,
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
            )

        if post_errors:
            node_errors.setdefault("__after", []).extend(post_errors)

        if not path and all_errors:
            _merge_errors(node_errors, all_errors)

        return post_ctx.value, not post_ctx.dropped, node_errors

    # LEGACY(4-arg): runs navl ``__extras`` validator lists (e.g. keep_extras,
    # extras_valid_json) against unknown keys.
    def _run_extras_validators(
        self,
        extras_validators: Sequence[ValidatorSpec],
        unknown_data: dict[str, Any],
        output: dict[str, Any],
        path: FieldPath,
        root: dict[str, Any],
        all_errors: dict[str, Any],
        node_errors: dict[str, Any],
        context: Context,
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
        )
        if extras_val is not missing:
            output["__extras"] = extras_val
        _run_pipeline(extras_validators, extras_ctx, pass_missing=True)
        if extras_ctx.dropped or extras_ctx.value is missing:
            output.pop("__extras", None)
        else:
            output["__extras"] = extras_ctx.value
        if extras_errors:
            node_errors["__extras"] = extras_errors

    # LEGACY(4-arg): runs navl ``__junk`` validator lists.
    def _run_junk_validators(
        self,
        output: dict[str, Any],
        path: FieldPath,
        root: dict[str, Any],
        all_errors: dict[str, Any],
        node_errors: dict[str, Any],
        context: Context,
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
        )
        _run_pipeline(self.junk_validators, junk_ctx, pass_missing=True)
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
    ) -> None:
        if isinstance(self.unknown, list):
            self._run_extras_validators(
                self.unknown,
                unknown_data,
                output,
                path,
                root,
                all_errors,
                node_errors,
                context,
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

    @override
    def clone(self) -> ListNode:
        return ListNode(**self._clone_kwargs(), item=self.item.clone())

    @override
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
    ) -> tuple[Any, bool, Any]:
        if early := self._check_presence(
            value, path, parent, root, all_errors, context, partial=partial
        ):
            return early

        pre_errors: list[str] = []
        pre_ctx = FieldContext(
            path=path,
            value=value,
            parent=parent,
            root=root,
            errors=pre_errors,
            all_errors=all_errors,
            context=context,
        )
        if not _run_pipeline(self.before_validators, pre_ctx):
            return pre_ctx.value, not pre_ctx.dropped, pre_errors

        if pre_ctx.value is None and _eval_condition(self.nullable, pre_ctx):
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
    ) -> tuple[Any, bool, Any]:
        validated: list[Any] = []
        kept: list[Any] = []
        item_errors: list[Any] = []
        has_item_error = False
        is_object_list = isinstance(self.item, ObjectNode)
        # LEGACY(4-arg): drop empty {} items left by 4-arg converters such as
        # convert_from_extras.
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
        )
        if _run_pipeline(self.core_validators, post_ctx):
            _run_pipeline(self.after_validators, post_ctx)

        if post_errors:
            return post_ctx.value, not post_ctx.dropped, post_errors
        final_errors: Any = item_errors if has_item_error else []
        return post_ctx.value, not post_ctx.dropped, final_errors


def tree_validator(
    fn: TreeValidatorFn | None = None,
    *,
    on_missing: bool = False,
) -> Any:
    """Define tree-aware validator that receives field context intead of raw
    value during validation.

    Return a non-``None`` value to update ``field.value``, or mutate
    ``field.value`` directly (for instance, ``field.value = None``).

    Set ``on_missing=True`` to run even when the field is not present in the
    input. By default, validator is skipped if value is missing.
    """

    def decorator(func: TreeValidatorFn) -> TreeValidatorFn:
        setattr(func, "_is_tree_validator", True)
        setattr(func, "_tree_on_missing", on_missing)
        return func

    if fn is not None:
        return decorator(fn)
    return decorator


def is_tree_validator(fn: Any) -> bool:
    """Check if validator expects ``FieldContext`` instead of raw value."""
    return bool(getattr(fn, "_is_tree_validator", False))


def _resolve_validator(spec: ValidatorSpec) -> Callable[..., Any]:
    """Resolve validator spec to a callable validator function.

    For string it discovers validator via `get_validator`. Any other value is
    assumed to be already resolved validator and returned as is.

    """
    return get_validator(spec) if isinstance(spec, str) else spec


def _parse_path(path: str | Sequence[PathSegment]) -> FieldPath:
    if not path:
        return ()

    if isinstance(path, str):
        # this may cause a problem if there is a dictionary that has numeric
        # strings as keys, i.e `{"11": "value"}`. But it's probably
        # responsibility of the caller to use tuple-style instead, i.e. ("11",
        # ).
        return tuple(int(part) if part.isdigit() else part for part in path.split("."))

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


# LEGACY(4-arg): only used by _FlatDataProxy.__delitem__.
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


# LEGACY(4-arg): flat-dict and error proxies emulating navl's
# (key, data, errors, context) validator interface.
class _FlatDataProxy(MutableMapping[FlattenKey, Any]):
    """Navl-compatible flat-dict view over a tree for legacy 4-arg validators."""

    def __init__(self, field_ctx: FieldContext) -> None:
        self._ctx = field_ctx

    @override
    def __getitem__(self, key: FlattenKey) -> Any:
        if key == self._ctx.path:
            if self._ctx.dropped:
                raise KeyError(key)
            return self._ctx.value
        val = _read_path(self._ctx.root, key, default=UNSET)
        if val is UNSET:
            raise KeyError(key)
        return val

    @override
    def __setitem__(self, key: FlattenKey, value: Any) -> None:
        if key == self._ctx.path:
            self._ctx.value = value
            self._ctx.dropped = False
            if self._ctx.path:
                _write_path(self._ctx.root, self._ctx.path, value)
            return
        _write_path(self._ctx.root, key, value)

    @override
    def __delitem__(self, key: FlattenKey) -> None:
        if key == self._ctx.path:
            self._ctx.dropped = True
            self._ctx.value = missing
            _delete_path(self._ctx.root, key)
            return
        removed = _delete_path(self._ctx.root, key)
        if removed is missing:
            raise KeyError(key)

    def _flatten_keys(self) -> dict[FlattenKey, Any]:
        flat: dict[FlattenKey, Any] = {}

        def _walk(obj: Any, prefix: FieldPath) -> None:
            if not isinstance(obj, dict):
                return
            for k, v in obj.items():
                next_p = prefix + (k,)
                if isinstance(v, list) and v and isinstance(v[0], dict):
                    for idx, item in enumerate(v):
                        _walk(item, next_p + (idx,))
                else:
                    flat[next_p] = v

        _walk(self._ctx.root, ())
        if not self._ctx.dropped and self._ctx.path:
            flat[self._ctx.path] = self._ctx.value
        return flat

    @override
    def __iter__(self):
        return iter(self._flatten_keys())

    @override
    def __len__(self) -> int:
        return len(self._flatten_keys())


# LEGACY(4-arg): error bucket backing _FlatErrorProxy.
class _FlatErrorBucket(list[str]):
    def __init__(self, field_ctx: FieldContext, key: FlattenKey) -> None:
        super().__init__()
        self._ctx = field_ctx
        self._key = key

    @override
    def append(self, item: str) -> None:
        super().append(item)
        if self._key == self._ctx.path:
            self._ctx.errors.append(item)
        else:
            _record_error_at(self._ctx.all_errors, self._key, item)


# LEGACY(4-arg): flat-key error dict view for 4-arg validators.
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


def _runs_on_missing(fn: Callable[..., Any], *, pass_missing: bool) -> bool:
    """Check if validator runs on missing values."""
    if is_tree_validator(fn):
        return bool(getattr(fn, "_tree_on_missing", False))
    return pass_missing


def _invoke_validator(
    spec: ValidatorSpec,
    field_ctx: FieldContext,
    *,
    pass_missing: bool = False,
) -> None:
    fn = _resolve_validator(spec)
    if field_ctx.value is missing and not _runs_on_missing(
        fn, pass_missing=pass_missing
    ):
        return
    try:
        if is_tree_validator(fn):
            result = fn(field_ctx)
            if not field_ctx.dropped and result is not None:
                field_ctx.value = result
            return

        arity = _callable_arity(fn)
        if arity == 1:
            field_ctx.value = fn(field_ctx.value)
        elif arity == 2:
            field_ctx.value = fn(field_ctx.value, field_ctx.context)
        elif arity == 4:
            # LEGACY(4-arg): dispatch navl (key, data, errors, context) validator.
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
    *,
    pass_missing: bool = False,
) -> bool:
    """Run validators on ``field_ctx``. Returns False if ``StopOnError`` halted it."""
    for spec in validators:
        try:
            _invoke_validator(spec, field_ctx, pass_missing=pass_missing)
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


def validate_tree(
    root_node: ObjectNode,
    data: DataDict,
    context: Context | None = None,
    *,
    partial: bool = False,
) -> tuple[DataDict, ErrorDict]:
    """Validate ``data`` against ``root_node`` into ``(data_dict, error_dict)``."""
    # LEGACY(4-arg): 4-arg navl validators (e.g. convert_to_extras) read
    # ``context["schema_keys"]``.
    schema_keys = root_node.metadata.get("navl_schema_keys") or list(
        root_node.fields.keys()
    )
    ctx: Context = Context(context or {}, schema_keys=list(schema_keys))
    all_errors: dict[str, Any] = {}
    validated, _keep, raw_errors = root_node.validate_node(
        data,
        (),
        data,
        {},
        all_errors,
        ctx,
        partial=partial,
    )
    cleaned_errors = _clean_errors(raw_errors)
    result_data = validated if isinstance(validated, dict) else {}
    return result_data, cleaned_errors
