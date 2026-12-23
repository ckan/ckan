from __future__ import annotations

import copy
import inspect
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Mapping,
    MutableMapping,
    Sequence,
)
from dataclasses import dataclass, field
from typing import Any, Literal
from typing_extensions import Self, override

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
    `field.forbid().optional(is_sysadmin)` will produce a field which is
    forbidden for standard users and optional for sysadmins.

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
    # is `False` because of guard. If user is not an admin, result is `False`
    # because of static second argument of the `_unless`. So it's cheaper to
    # directly return constant result here.
    if prev is False:
        return False

    # when modifiers are chained,
    # i.e. `.optional(...).required(...).forbidden(...)`, `prev` will be
    # already wrapped into `_Unless`. For this scenario, keep existing guards,
    # so that new elements do not forget previously configured conditions.
    if isinstance(prev, _Unless):
        # in this way we avoid additional work when identical conditions are
        # added for the same flag. I.e. `.optional(is_admin).optional(is_admin)`
        # detects a duplicate condition and ignores the second occurrence. I
        # cannot imagine a situation where we want to check the same thing
        # multiple times, unless the user relies on some nasty side-effects of
        # the condition. Still, if you find that repeatedly calling the same
        # condition may make sense, feel free to drop this conditional block -
        # it only exists for slight performance improvements.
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
    # such as list of resources, ``parent`` contains a dictionary with the
    # currently validated resource.
    parent: dict[str, Any] | list[Any]
    """Parent mapping containing the field being validated."""

    # the top-level dictionary with data. When validating top level fields,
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

    child_errors: dict[str, Any] | list[Any] = field(default_factory=dict)
    """Container for child errors used during execution of before/after hooks."""

    # LEGACY(4-arg): distinguishes FieldContext.drop() / dropped=True (halts
    # pipeline) from 4-arg ``del data[key]`` which must continue (e.g.
    # keep_extras + free_tags_only).
    _halt_on_drop: bool = True

    # LEGACY(4-arg): current ObjectNode's known field names for navl ``__before``
    # hooks so dynamically added fields aren't misclassified as ``__extras``.
    _known_fields: Collection[str] = ()

    @property
    def _keep(self) -> bool:
        return not self.dropped and self.value is not missing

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
        *,
        relative: bool = False,
    ) -> None:
        """Add an error message to the field context.

        If ``path`` is provided, the error will be recorded at that path in
        ``all_errors`` (relative to ``self.path`` when ``relative=True``).
        Otherwise, it will be added to the current field's ``errors`` list.
        """
        if path is None:
            self.errors.append(message)
        else:
            target = _parse_path(path)
            if relative:
                target = self.path + target
            _record_error_at(self.all_errors, target, message)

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
    """Whether the field accepts ``None`` as-is.

    Unlike ``optional`` (which allows omitting the field), ``nullable``
    controls how ``None`` values are handled: when ``True``, a ``None`` value
    (from input, ``before_validators``, or ``default=None``) is accepted
    immediately, skipping ``core_validators``, child traversal, and
    ``after_validators``. When ``False``, an explicit ``None`` goes through
    full validation (and ``default=None`` still runs ``after_validators``).
    """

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

    def before(self, *validators: ValidatorSpec, prepend: bool = False) -> Self:
        """Add validators to run before the core validation logic."""
        if prepend:
            self.before_validators = list(validators) + self.before_validators
        else:
            self.before_validators.extend(validators)
        return self

    def after(self, *validators: ValidatorSpec, prepend: bool = False) -> Self:
        """Add validators to run after the core validation logic."""
        if prepend:
            self.after_validators = list(validators) + self.after_validators
        else:
            self.after_validators.extend(validators)
        return self

    def require(self, when: Predicate | None = None) -> Self:
        """Mark the field as required.

        When ``when`` is omitted, the field is unconditionally required.
        When ``when`` is a callable, it is evaluated during validation with
        the field context to determine if the field is required.
        """
        if when is None:
            self.required = True
            self.ignored = False
            self.forbidden = False
            self.pass_missing_to_validators = False

        else:
            self.required = when
            self.ignored = _unless(when, self.ignored)
            self.forbidden = _unless(when, self.forbidden)

        return self

    def optional(
        self,
        when: Predicate | None = None,
        *,
        default: Any = UNSET,
        default_factory: Callable[[], Any] | None = None,
    ) -> Self:
        """Mark the field as non-required, with an optional default value.

        If field is missing from the input, field has its before validators
        applied, which may set a value for the field. If field is still
        missing, and default or default_factory is set, field will be populated
        with that value.

        When default value is used for the field, its core validators are not
        applied, as default value is assumed to be valid. If you want to apply
        validators to default value, use before validators to replace missing
        with desired value instead of using default/default_factory arguments.
        """
        if when is None:
            self.required = False
            self.ignored = False
            self.forbidden = False
            self.pass_missing_to_validators = False

        else:
            self.required = _unless(when, self.required)
            self.ignored = _unless(when, self.ignored)
            self.forbidden = _unless(when, self.forbidden)

        if default_factory is not None:
            self.default = UNSET
            self.default_factory = default_factory

        elif default is not UNSET:
            self.default = default
            self.default_factory = None

        return self

    def allow_none(self, when: Condition = True) -> Self:
        """Mark the field as nullable, allowing None values."""
        self.nullable = when
        return self

    def ignore(self, when: Predicate | None = None) -> Self:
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

    def forbid(self, when: Predicate | None = None) -> Self:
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

    def clear_validators(self) -> Self:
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
        """Return the default value for the field."""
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

    def clone(self) -> Self:
        """Return a new instance of the same node type with the same configuration."""
        return type(self)(**self._clone_kwargs())

    @staticmethod
    def _has_on_missing(
        validators: Sequence[ValidatorSpec], *, pass_missing: bool = False
    ) -> bool:
        """Check if any validator in the list has ``on_missing=True``."""
        return any(
            _runs_on_missing(_resolve_validator(v), pass_missing=pass_missing)
            for v in validators
        )

    def _allows_none(
        self,
        existing_ctx: FieldContext | None,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
    ) -> bool:
        """Check if the field allows None values based on the nullable condition."""
        if isinstance(self.nullable, bool):
            return self.nullable

        ctx = existing_ctx or FieldContext(
            path=path,
            value=None,
            parent=parent,
            root=root,
            errors=[],
            all_errors=all_errors,
            context=context,
        )
        return bool(self.nullable(ctx))

    def _known_fields(self) -> Collection[str]:
        return ()

    def _prepare_before_value(self, value: Any) -> Any:
        """Prepare the value for before_validators.

        This may be used to create a deep copy of the value and avoid mutations
        of originally validated structure or to transform it in some way before
        running the before_validators.
        """
        return value

    def _run_before(
        self,
        value: Any,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
    ) -> tuple[FieldContext, bool]:
        """Run the before_validators.

        Return the FieldContext and a boolean indicating whether to continue
        with core validation.
        """
        errors: list[str] = []
        pre_val = self._prepare_before_value(value)
        pre_root = pre_val if (not path and isinstance(pre_val, dict)) else root
        pre_ctx = FieldContext(
            path=path,
            value=pre_val,
            parent=parent,
            root=pre_root,
            errors=errors,
            all_errors=all_errors,
            context=context,
            _known_fields=self._known_fields(),
        )
        continued = _run_pipeline(self.before_validators, pre_ctx, pass_missing=False)
        return pre_ctx, continued

    def _make_flag_evaluator(
        self,
        value: Any,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
    ) -> Callable[[Condition], bool]:
        """Return a function that runs conditions for ignored/forbidden/required."""
        check_ctx: FieldContext | None = None

        def eval_flag(condition: Condition) -> bool:
            nonlocal check_ctx
            if isinstance(condition, bool):
                return condition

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
            return bool(condition(check_ctx))

        return eval_flag

    @staticmethod
    def _forbidden_error(path: FieldPath, value: Any) -> list[str]:
        """Return an error message for a forbidden field."""
        if value is not missing and value:
            key_name = path[-1] if path else ""
            return [
                _("The input field %(name)s was not expected.") % {"name": key_name}
            ]
        return []

    def _resolve_early(
        self,
        value: Any,
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
        *,
        partial: bool,
    ) -> tuple[Any, FieldContext | None, list[str], tuple[Any, bool, Any] | None]:
        """Resolve ignored, forbidden, missing, ``before_validators``, and ``nullable``.

        Returns ``(value, pre_ctx, pre_errors, early_result)``. When
        ``early_result`` is not ``None``, validation is complete and callers
        should return it immediately. Otherwise callers continue directly to
        ``core_validators``/children and ``after_validators``.
        """
        if (
            self.ignored is False
            and self.forbidden is False
            and value is not missing
            and value is not None
            and not self.before_validators
        ):
            return value, None, [], None

        eval_flag = self._make_flag_evaluator(
            value, path, parent, root, all_errors, context
        )

        # ignored values do not require any validation and immediately dropped
        if eval_flag(self.ignored):
            return missing, None, [], (missing, False, [])

        # forbidden values are not allowed and immediately return an error if
        # has value or ignored if it's missing as expected
        if eval_flag(self.forbidden):
            err = self._forbidden_error(path, value)
            return missing, None, [], (missing, False, err)

        current_val = value
        pre_ctx: FieldContext | None = None
        pre_errors: list[str] = []

        # missing values require a bit complex processing, so it's done in
        # separate method
        if value is missing:
            current_val, pre_ctx, pre_errors, early = self._resolve_missing(
                eval_flag,
                path,
                parent,
                root,
                all_errors,
                context,
                partial=partial,
            )
            if early is not None:
                return current_val, pre_ctx, pre_errors, early

        elif self.before_validators:
            # apply before validators here to handle dropped fields as a part
            # of early-exit shortcut. Additionally, before validators may be
            # applied in previous block that handles missing values. To
            # simplify the rest of validation pipeline, we run before
            # validators while trying to resolve early value and completely
            # ignore them when core and after validators are applied.
            pre_ctx, continued = self._run_before(
                value, path, parent, root, all_errors, context
            )
            current_val = pre_ctx.value
            pre_errors = pre_ctx.errors
            if not continued or pre_ctx.dropped:
                return (
                    current_val,
                    pre_ctx,
                    pre_errors,
                    (current_val, pre_ctx._keep, pre_errors),
                )

        # if field is nullable and has value of None, skip the rest of
        # validation pipeline
        if current_val is None and self._allows_none(
            pre_ctx, path, parent, root, all_errors, context
        ):
            return None, pre_ctx, pre_errors, (None, True, pre_errors)

        return current_val, pre_ctx, pre_errors, None

    def _resolve_missing(
        self,
        eval_flag: Callable[[Condition], bool],
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
        *,
        partial: bool,
    ) -> tuple[Any, FieldContext | None, list[str], tuple[Any, bool, Any] | None]:
        """Handle missing fields, letting ``on_missing=True`` before-validators
        populate a value before checking ``required`` or ``default``.
        """
        # if partial validation is requested, we do not want to apply any
        # default values or required checks, so we return early with missing
        # value and no errors.
        if partial:
            return missing, None, [], (missing, False, [])

        pre_ctx: FieldContext | None = None
        pre_errors: list[str] = []

        # give before-validators a chance to set a value for missing fields,
        # e.g. ``same_as_name`` or ``convert_from_extras``.
        if self._has_on_missing(self.before_validators):
            pre_ctx, continued = self._run_before(
                missing, path, parent, root, all_errors, context
            )
            pre_errors = pre_ctx.errors
            # this mainly happens when validator drops value of the field
            if not continued or pre_ctx.dropped:
                return (
                    pre_ctx.value,
                    pre_ctx,
                    pre_errors,
                    (pre_ctx.value, pre_ctx._keep, pre_errors),
                )
            # if validator computed new value for the missing field, continue
            # normal validation pipeline with it
            if pre_ctx.value is not missing:
                return pre_ctx.value, pre_ctx, pre_errors, None

        # we get here only if value remains missing
        early = self._handle_missing(
            eval_flag, pre_errors, path, parent, root, all_errors, context
        )
        return missing, pre_ctx, pre_errors, early

    def _handle_missing(
        self,
        eval_flag: Callable[[Condition], bool],
        pre_errors: list[str],
        path: FieldPath,
        parent: dict[str, Any] | list[Any],
        root: dict[str, Any],
        all_errors: dict[str, Any],
        context: Context,
    ) -> tuple[Any, bool, Any]:
        """Handle a field that is still missing after ``before_validators``."""
        if eval_flag(self.required):
            return missing, False, [*pre_errors, _("Missing value")]

        # default value does not goes through core validators, as it must be
        # already valid. Note, we are talking about
        # `field.optional(default=...)`, that sets default value on field
        # level. Instead of using this option, legacy code may instead set
        # `core_validators=[default("value")]`. This latter form is not
        # considered a default value of the field. Instead the field won't get
        # here at all as it has no default and core validators will be applied
        # in normal way, causing `default("value")` evaluation in expected way.
        if self.has_default:
            default_val = self.resolve_default()
            # if field is nullable and has default value `None`, after
            # validators are skipped. To apply after validators, either disable
            # nullable flag, or do not use `default`.
            if not self.after_validators or (
                default_val is None
                and self._allows_none(None, path, parent, root, all_errors, context)
            ):
                return default_val, True, pre_errors

            errors: list[str] = list(pre_errors)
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
            return field_ctx.value, field_ctx._keep, errors

        # if there are any core/after validators that handle missing values,
        # apply them to the current missing value
        if self._has_on_missing(
            self.core_validators, pass_missing=self.pass_missing_to_validators
        ) or self._has_on_missing(self.after_validators):
            errors = list(pre_errors)
            field_ctx = FieldContext(
                path=path,
                value=missing,
                parent=parent,
                root=root,
                errors=errors,
                all_errors=all_errors,
                context=context,
            )
            if _run_pipeline(
                self.core_validators,
                field_ctx,
                pass_missing=self.pass_missing_to_validators,
            ):
                _run_pipeline(self.after_validators, field_ctx, pass_missing=False)
            return field_ctx.value, field_ctx._keep, errors

        return missing, False, pre_errors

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
        current_val, field_ctx, errors, early = self._resolve_early(
            value, path, parent, root, all_errors, context, partial=partial
        )
        if early is not None:
            return early

        if field_ctx is None:
            field_ctx = FieldContext(
                path=path,
                value=current_val,
                parent=parent,
                root=root,
                errors=errors,
                all_errors=all_errors,
                context=context,
            )

        if not _run_pipeline(self.core_validators, field_ctx):
            return field_ctx.value, field_ctx._keep, errors
        _run_pipeline(self.after_validators, field_ctx)

        return field_ctx.value, field_ctx._keep, errors


@dataclass
class FieldNode(SchemaNode):
    """Leaf node representing a single value."""


@dataclass
class ListNode(SchemaNode):
    """Sequence node where each element is validated by ``item``."""

    item: SchemaNode = field(default_factory=FieldNode)
    """SchemaNode instance used to validate each item in the list."""

    @override
    def _clone_kwargs(self) -> dict[str, Any]:
        return {
            **super()._clone_kwargs(),
            "item": self.item.clone(),
        }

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
        current_val, _pre_ctx, pre_errors, early = self._resolve_early(
            value, path, parent, root, all_errors, context, partial=partial
        )
        if early is not None:
            return early

        if not isinstance(current_val, list):
            pre_errors.append(_("Must be a list"))
            return current_val, False, pre_errors

        return self._validate_items(
            current_val,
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
        """Record an item error in a positional slot matching the item index."""
        if err:
            if is_object_list:
                item_errors.append(err if isinstance(err, dict) else {"__item": err})
            else:
                item_errors.append(err if isinstance(err, list) else [err])
            return True

        item_errors.append({} if is_object_list else [])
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
            if len(validated) <= idx:
                validated.append(val)
            else:
                validated[idx] = val
            if self._record_item_error(item_errors, err, is_object_list=is_object_list):
                has_item_error = True
            if keep and not (drop_empty and is_object_list and val == {}):
                kept.append(val)

        validated[:] = kept

        keep = True
        post_errors: list[str] = list(pre_errors)
        if self.core_validators or self.after_validators:
            post_ctx = FieldContext(
                path=path,
                value=validated,
                parent=parent,
                root=root,
                errors=post_errors,
                all_errors=all_errors,
                context=context,
                child_errors=item_errors if has_item_error else [],
            )
            if _run_pipeline(self.core_validators, post_ctx):
                _run_pipeline(self.after_validators, post_ctx)
            validated = post_ctx.value
            keep = post_ctx._keep

        # these are errors of the list itself, i.e. `{"resources": ["Must
        # include 2 items at least"]}`. We report them with higher priority.
        if post_errors:
            return validated, keep, post_errors

        # if list itself has no errors, we report errors from items,
        # i.e. `{"resources": [{}, {"url": ["Must begin with https://"]}]}`
        final_errors: Any = item_errors if has_item_error else []
        return validated, keep, final_errors


def _copy_child_container(node: SchemaNode, value: Any) -> Any:
    if isinstance(node, ListNode) and isinstance(value, list):
        if isinstance(node.item, ObjectNode):
            return [dict(item) if isinstance(item, dict) else item for item in value]
        return list(value)
    if isinstance(node, ObjectNode) and isinstance(value, dict):
        return dict(value)
    return value


@dataclass
class ObjectNode(SchemaNode):
    """Mapping node containing named child ``SchemaNode`` instances."""

    fields: dict[str, SchemaNode] = field(default_factory=dict)
    """Mapping of field names to child ``SchemaNode`` instances."""

    unknown: UnknownPolicy | list[ValidatorSpec] = "ignore"
    """Policy for handling unknown fields not defined in ``fields``."""

    @override
    def _known_fields(self) -> Collection[str]:
        return self.fields

    @override
    def _prepare_before_value(self, value: Any) -> Any:
        return (
            dict(value)
            if isinstance(value, Mapping)
            else super()._prepare_before_value(value)
        )

    @override
    def _clone_kwargs(self) -> dict[str, Any]:
        return {
            **super()._clone_kwargs(),
            "fields": {k: v.clone() for k, v in self.fields.items()},
            "unknown": (
                list(self.unknown) if isinstance(self.unknown, list) else self.unknown
            ),
        }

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
        current_val, _pre_ctx, pre_errors, early = self._resolve_early(
            value, path, parent, root, all_errors, context, partial=partial
        )
        if early is not None:
            return early

        if not isinstance(current_val, Mapping):
            pre_errors.append(_("Must be a dictionary"))
            return current_val, False, pre_errors

        return self._validate_mapping(
            current_val,
            path,
            parent,
            root,
            all_errors,
            {},
            pre_errors,
            context,
            partial=partial,
        )

    def _validate_mapping(
        self,
        raw_mapping: Mapping[str, Any],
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
        """Validate the content of the object node."""
        unknown_data = {k: v for k, v in raw_mapping.items() if k not in self.fields}
        output: dict[str, Any] = {
            k: _copy_child_container(self.fields[k], v)
            for k, v in raw_mapping.items()
            if k in self.fields
        }
        active_root = output if not path else root
        if path:
            _write_path(root, path, output)

        # LEGACY(4-arg): expose undeclared keys at ``__extras`` during field
        # validation so 4-arg validators can read or pop companion keys before
        # the unknown policy runs.
        exposed_extras = bool(unknown_data) and "__extras" not in self.fields
        if exposed_extras:
            output["__extras"] = unknown_data

        # validate standard fields, defined in schema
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

        if exposed_extras and output.get("__extras") is unknown_data:
            output.pop("__extras", None)

        # validate extra fields and collect them into `__extras`
        self._apply_unknown_policy(
            unknown_data,
            output,
            path,
            active_root,
            all_errors,
            node_errors,
            context,
        )

        if pre_errors:
            node_errors.setdefault("__before", []).extend(pre_errors)

        result_val: Any = output
        keep = True
        post_errors: list[str] = []
        # apply core and after validators to the node itself. At this point
        # content of the node(all fields) is validated and you can additionally
        # check that node itself does not contains more than N keys, or that
        # specific fields have different value. Usually, these validators will
        # be empty.
        if self.core_validators or self.after_validators:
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
            result_val = post_ctx.value
            keep = post_ctx._keep

        if post_errors:
            node_errors.setdefault("__after", []).extend(post_errors)

        return result_val, keep, node_errors

    def _validate_fields(
        self,
        raw_mapping: Mapping[str, Any],
        output: dict[str, Any],
        path: FieldPath,
        active_root: dict[str, Any],
        all_errors: dict[str, Any],
        node_errors: dict[str, Any],
        context: Context,
        *,
        partial: bool,
    ) -> None:
        """Validate each field in the object node.

        This method focuses on field-specific validators and handling missing
        fields.
        """
        # LEGACY(4-arg): 4-arg field converters (e.g. convert_to_extras/tags)
        # run during leaf validation and append items into sibling lists; record
        # initial lengths so newly appended items are preserved unvalidated, and
        # run leaf FieldNodes before nested ListNode/ObjectNode fields.
        initial_list_lens = {
            k: len(v)
            for k, v in raw_mapping.items()
            if isinstance(v, list) and isinstance(self.fields.get(k), ListNode)
        }

        ordered_fields = self._order_fields_for_validation()

        for field_name, child_node in ordered_fields:
            # read from ``output`` (not ``raw_mapping``) because earlier sibling
            # validators may have populated, modified, or removed this field.
            raw_val = output.get(field_name, missing)

            # LEGACY(4-arg): if earlier leaf converters (e.g. convert_to_extras
            # or convert_to_tags) appended synthetic items to a sibling list,
            # detach that tail before validating the list so only the original
            # caller-supplied items go through ``child_node.validate_node``.
            # When the list was absent originally (orig_len == 0), pass
            # ``missing`` so the ListNode sees the original absence.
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
                # re-attach converter-appended items after validating original
                # items (starting from [] if the list was absent originally).
                base_list = val if (keep and isinstance(val, list)) else []
                output[field_name] = base_list + appended_tail

            elif keep:
                output[field_name] = val

            elif raw_val is missing and err:
                # LEGACY(4-arg): keep ``missing`` in ``output`` during the loop
                # so later sibling 4-arg validators see ``data[key] is
                # missing`` rather than a missing key.
                output[field_name] = missing

            else:
                output.pop(field_name, None)

            if err:
                node_errors[field_name] = err

        # Strip temporary ``missing`` sentinels placed for sibling 4-arg lookups.
        for k in [k for k, v in output.items() if v is missing]:
            output.pop(k, None)

    def _order_fields_for_validation(self):
        """Return a tuple of field names/values in expected order for validation.

        This method can be overriden in subclasses, to provide custom ordering
        of fields for validation. For example, you may want to validate fields
        depending on their custom `weight` attribute, or alphabetically.
        """

        # order fields to validate plain values(FieldNodes) first, and then go
        # recursively into list/object nodes.
        return sorted(
            self.fields.items(), key=lambda pair: not isinstance(pair[1], FieldNode)
        )

    # LEGACY(4-arg): runs navl ``__extras`` validator lists (e.g. keep_extras,
    # extras_valid_json) against unknown keys.
    def _run_extras_validators(
        self,
        validators: Sequence[ValidatorSpec],
        unknown_data: dict[str, Any],
        output: dict[str, Any],
        path: FieldPath,
        root: dict[str, Any],
        all_errors: dict[str, Any],
        node_errors: dict[str, Any],
        context: Context,
    ) -> None:
        """Run custom ``__extras`` validators against undeclared keys."""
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

        _run_pipeline(validators, extras_ctx, pass_missing=True)
        if extras_ctx.dropped or extras_ctx.value is missing:
            output.pop("__extras", None)
        else:
            output["__extras"] = extras_ctx.value

        if extras_errors:
            node_errors["__extras"] = extras_errors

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
        """Apply the unknown field policy to the unknown data.

        This method handles the unknown fields according to the specified
        policy, which can be "ignore", "keep", "collect", or "forbid". It also
        supports custom validators for unknown fields.
        """
        # unknown policy can be set to list of validators, in which case we run
        # them on the unknown data and store the result in __extras field. This
        # is a legacy feature from 4-arg navl that allowed to run custom
        # validators on unknown fields.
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


def tree_validator(
    fn: TreeValidatorFn | None = None,
    *,
    on_missing: bool = False,
) -> Any:
    """Decorator for a tree-aware validator that receives field context instead
    of raw value during validation.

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
    """Parse a string path into a tuple of segments."""
    if not path:
        return ()

    if isinstance(path, str):
        # this may cause a problem if there is a dictionary that has numeric
        # strings as keys, i.e `{"11": "value"}`. But it's probably
        # responsibility of the caller to use tuple-style instead, i.e. ("11",
        # ).
        return tuple(int(part) if part.isdigit() else part for part in path.split("."))

    return tuple(path)


def _ensure_path_parent(root: Any, path: FieldPath) -> Any:
    """Ensure that the parent of the given path exists in the root structure."""
    current: Any = root
    for idx, segment in enumerate(path[:-1]):
        next_seg = path[idx + 1]
        if isinstance(segment, int):
            while len(current) <= segment:
                # this code assumes that numeric path segments are used for
                # lists and others type of segments(which is obviously string)
                # are used by dictionaries. The good thing, we can create
                # list-of-lists in this way. The bad thing, dictionary with int
                # keys must be instantiated manually, because this function
                # will assume a list instead of a dictionary with int keys.
                current.append([] if isinstance(next_seg, int) else {})
            current = current[segment]

        else:
            if segment not in current or not isinstance(current[segment], (dict, list)):
                current[segment] = [] if isinstance(next_seg, int) else {}
            current = current[segment]
    return current


def _is_nested_error_list(items: list[Any]) -> bool:
    return bool(items) and isinstance(items[0], (dict, list))


def _coerce_error_container(existing: Any, *, expect_list: bool) -> Any:
    if expect_list:
        return []
    if isinstance(existing, list) and existing and not _is_nested_error_list(existing):
        return {"__schema": existing}
    return {}


def _ensure_error_parent(root_errors: dict[str, Any], path: FieldPath) -> Any:
    current: Any = root_errors
    for idx, segment in enumerate(path[:-1]):
        next_is_int = isinstance(path[idx + 1], int)
        expected = list if next_is_int else dict
        if isinstance(segment, int) and isinstance(current, list):
            while len(current) <= segment:
                current.append(expected())
            if not isinstance(current[segment], expected):
                current[segment] = _coerce_error_container(
                    current[segment], expect_list=next_is_int
                )
            current = current[segment]
        elif isinstance(current, dict):
            key = str(segment) if isinstance(segment, int) else segment
            if key not in current or not isinstance(current[key], expected):
                current[key] = _coerce_error_container(
                    current.get(key), expect_list=next_is_int
                )
            current = current[key]
        else:
            return None
    return current


def _append_error_value(existing: Any, message: str) -> Any:
    if isinstance(existing, dict):
        existing.setdefault("__schema", []).append(message)
        return existing
    if isinstance(existing, list):
        if _is_nested_error_list(existing):
            return [message]
        existing.append(message)
        return existing
    return [message]


def _record_error_at(
    root_errors: dict[str, Any],
    path: FieldPath,
    message: str,
) -> None:
    """Record an error message at the specified path in the root errors dictionary."""
    if not path:
        root_errors.setdefault("__schema", []).append(message)
        return

    current = _ensure_error_parent(root_errors, path)
    leaf = path[-1]
    if isinstance(leaf, int) and isinstance(current, list):
        while len(current) <= leaf:
            current.append([])
        current[leaf] = _append_error_value(current[leaf], message)
    elif isinstance(current, dict):
        key = str(leaf) if isinstance(leaf, int) else leaf
        current[key] = _append_error_value(current.get(key), message)
    else:
        root_errors.setdefault("__schema", []).append(message)


def _read_path(root: Any, path: FieldPath, default: Any = missing) -> Any:
    """Read a value from a nested path in a tree structure."""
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
    """Write a value to a nested path in a tree structure.

    For empty structures this function creates intermediate dictionaries or
    lists as needed.
    """
    if not path:
        return

    current = _ensure_path_parent(root, path)
    leaf = path[-1]
    if isinstance(leaf, int):
        while len(current) <= leaf:
            current.append(None)
        current[leaf] = value

    elif isinstance(current, MutableMapping):
        current[leaf] = value


# LEGACY(4-arg): only used by _FlatDataProxy.__delitem__.
def _delete_path(root: Any, path: FieldPath) -> Any:
    """Delete a value from a nested path in a tree structure and return the value."""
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
            self._ctx._halt_on_drop = True
            if self._ctx.path:
                _write_path(self._ctx.root, self._ctx.path, value)
        else:
            _write_path(self._ctx.root, key, value)

    @override
    def __delitem__(self, key: FlattenKey) -> None:
        if key == self._ctx.path:
            self._ctx.dropped = True
            self._ctx._halt_on_drop = False
            self._ctx.value = missing
            _delete_path(self._ctx.root, key)

        else:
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

    @override
    def extend(self, items: Iterable[str]) -> None:
        for item in items:
            self.append(item)


# LEGACY(4-arg): flat-key error dict view for 4-arg validators.
class _FlatErrorProxy(dict[FlattenKey, list[str]]):
    def __init__(self, field_ctx: FieldContext) -> None:
        super().__init__()
        self._ctx = field_ctx

    def __missing__(self, key: FlattenKey) -> list[str]:
        bucket = _FlatErrorBucket(self._ctx, key)
        super().__setitem__(key, bucket)
        return bucket

    @override
    def __setitem__(self, key: FlattenKey, value: list[str]) -> None:
        if isinstance(value, _FlatErrorBucket):
            super().__setitem__(key, value)
            return
        bucket = _FlatErrorBucket(self._ctx, key)
        bucket.extend(value)
        super().__setitem__(key, bucket)


def _callable_arity(fn: Callable[..., Any]) -> int:
    """Return the number of positional arguments accepted by a callable."""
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
    """Invoke a validator on the field context, handling missing values and arity."""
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


def _merge_nested_error_lists(target: list[Any], source: list[Any]) -> None:
    if isinstance(target[0], dict):
        while len(target) < len(source):
            target.append({})
        for idx, item in enumerate(source):
            if isinstance(item, dict):
                _merge_errors(target[idx], item)
    else:
        while len(target) < len(source):
            target.append([])
        for idx, item in enumerate(source):
            if isinstance(item, list):
                _merge_error_lists(target[idx], item)


def _merge_error_lists(target: list[Any], source: list[Any]) -> None:
    """Merge lists of errors, handling nested dictionaries and lists appropriately."""
    if not source:
        return
    if not target:
        target.extend(source)
        return

    target_nested = _is_nested_error_list(target)
    source_nested = _is_nested_error_list(source)

    if target_nested and source_nested:
        if type(target[0]) is type(source[0]):
            _merge_nested_error_lists(target, source)
    elif target_nested:
        target[:] = source
    elif source_nested:
        return
    else:
        target.extend(source)


def _merge_errors(target: dict[str, Any], source: dict[str, Any]) -> None:
    """Merge error dictionaries, combining lists and nested dictionaries as needed."""
    for key, val in source.items():
        if key not in target:
            target[key] = val

        elif isinstance(target[key], list) and isinstance(val, list):
            _merge_error_lists(target[key], val)

        elif isinstance(target[key], dict) and isinstance(val, dict):
            _merge_errors(target[key], val)

        elif isinstance(target[key], dict) and isinstance(val, list):
            if val and not _is_nested_error_list(val):
                target[key].setdefault("__schema", []).extend(val)

        elif isinstance(target[key], list) and isinstance(val, dict):
            if target[key] and not _is_nested_error_list(target[key]):
                target[key] = {
                    **val,
                    "__schema": [*target[key], *val.get("__schema", [])],
                }
            else:
                target[key] = val

        else:
            target[key] = val


def _clean_errors(errors: Any) -> Any:
    """Recursively clean the error structure, removing empty lists and dictionaries."""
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
        if all(isinstance(item, (dict, list)) for item in errors):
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
    # LEGACY(4-arg): 4-arg navl validators read ``context["schema_keys"]``.
    schema_keys = root_node.metadata.get("navl_schema_keys") or list(
        root_node.fields.keys()
    )
    ctx: Context = Context(context or {}, schema_keys=list(schema_keys))
    all_errors: dict[str, Any] = {}
    validated, keep, raw_errors = root_node.validate_node(
        data,
        (),
        data,
        {},
        all_errors,
        ctx,
        partial=partial,
    )
    if isinstance(raw_errors, dict):
        merged_errors: dict[str, Any] = raw_errors
    else:
        merged_errors = {"__schema": raw_errors} if raw_errors else {}
    if all_errors:
        _merge_errors(merged_errors, all_errors)
    cleaned_errors = _clean_errors(merged_errors)
    result_data = validated if (keep and isinstance(validated, dict)) else {}
    return result_data, cleaned_errors
