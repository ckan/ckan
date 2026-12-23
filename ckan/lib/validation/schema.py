from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any
from file_keeper import Registry

from ckan import plugins as p, types
from ckan.exceptions import NameConflict

from .adapter import adapters, get_schema_adapters
from .exc import SchemaAdapterError, UnknownSchema
from .nodes import (
    UNSET,
    Condition,
    FieldNode,
    ListNode,
    ObjectNode,
    Predicate,
    SchemaNode,
    UnknownPolicy,
    ValidatorSpec,
    validate_tree,
)
from .validator import _import_module_functions, validators

SchemaPath = str | Sequence[str]
SchemaKey = str | tuple[str, str | None]
NormalizedKey = tuple[str, str | None]


def _split_schema_path(path: SchemaPath) -> list[str]:
    """Split a schema path into segments."""
    if isinstance(path, str):
        if not path:
            raise KeyError("Schema path cannot be empty")
        return path.split(".")
    if segments := list(path):
        return segments

    raise KeyError("Schema path cannot be empty")


def _resolve_target(
    root: ObjectNode, segments: list[str]
) -> tuple[ObjectNode | ListNode, str | None, SchemaNode]:
    """Resolve a schema path into its parent node, key, and target node."""
    current: SchemaNode = root
    parent: ObjectNode | ListNode = root
    last_key: str | None = None

    for seg in segments:
        if isinstance(current, ListNode):
            # paths like `resources.*.url` or `resources.[].url`. These
            # segments in the middle are optional, but they increase clarity of
            # the path, so we accept them and unwrap the list node. But
            # technically, `resources.url` and `resources.*.url` are absolutely
            # identical.
            if seg in ("*", "[]"):
                parent = current
                last_key = None
                current = current.item
                continue

            if not isinstance(current.item, ObjectNode):
                raise KeyError(f"Cannot traverse segment {seg!r} on ListNode")
            current = current.item

        if isinstance(current, ObjectNode):
            if seg not in current.fields:
                raise KeyError(f"Field {seg!r} not found in schema")
            parent = current
            last_key = seg
            current = current.fields[seg]
            continue

        raise KeyError(
            f"Cannot traverse segment {seg!r} on leaf {type(current).__name__}"
        )

    return parent, last_key, current


def _resolve_container_for_add(
    root: ObjectNode, segments: list[str]
) -> tuple[ObjectNode, str]:
    """Resolve a schema path into its parent node and the key for the new field."""
    if len(segments) == 1:
        return root, segments[0]
    _, _, target = _resolve_target(root, segments[:-1])
    if isinstance(target, ListNode) and isinstance(target.item, ObjectNode):
        return target.item, segments[-1]
    if isinstance(target, ObjectNode):
        return target, segments[-1]
    raise KeyError(f"Parent path {'.'.join(segments[:-1])!r} is not an object node")


class FieldHandle:
    """Mutable handle to a node inside a ``ValidationSchema`` tree."""

    def __init__(
        self,
        parent: ObjectNode | ListNode,
        key: str | None,
        node: SchemaNode,
    ) -> None:
        self._parent = parent
        self._key = key
        self._node = node

    @property
    def node(self) -> SchemaNode:
        return self._node

    def before(self, *validators: ValidatorSpec, prepend: bool = False) -> FieldHandle:
        """Add one or more validators to the beginning of the validator chain."""
        self._node.before(*validators, prepend=prepend)
        return self

    def after(self, *validators: ValidatorSpec, prepend: bool = False) -> FieldHandle:
        """Add one or more validators to the end of the validator chain."""
        self._node.after(*validators, prepend=prepend)
        return self

    def require(self, when: Predicate | None = None) -> FieldHandle:
        """Mark the field as required."""
        self._node.require(when)
        return self

    def optional(
        self,
        when: Predicate | None = None,
        *,
        default: Any = UNSET,
        default_factory: Callable[[], Any] | None = None,
    ) -> FieldHandle:
        """Mark the field as optional, optionally with a condition and a default."""
        self._node.optional(when, default=default, default_factory=default_factory)
        return self

    def allow_none(self, when: Condition = True) -> FieldHandle:
        """Mark the field as allowing None values."""
        self._node.allow_none(when)
        return self

    def ignore(self, when: Predicate | None = None) -> FieldHandle:
        """Mark the field as ignored, optionally with a condition."""
        self._node.ignore(when)
        return self

    def forbid(self, when: Predicate | None = None) -> FieldHandle:
        """Mark the field as forbidden, optionally with a condition."""
        self._node.forbid(when)
        return self

    def clear_validators(self) -> FieldHandle:
        """Clear all validators from the field, leaving it with no validation rules."""
        self._node.clear_validators()
        return self

    def replace(self, spec: Any) -> FieldHandle:
        """Replace the field with a new schema node."""
        new_node = adapt_node(spec)
        if isinstance(self._parent, ObjectNode) and self._key is not None:
            self._parent.fields[self._key] = new_node

        elif isinstance(self._parent, ListNode):
            self._parent.item = new_node

        self._node = new_node
        return self

    def remove(self) -> None:
        """Remove the field from its parent node.

        If the field is part of a ListNode, it cannot be removed directly; use
        replace() instead.

        """
        if isinstance(self._parent, ObjectNode) and self._key is not None:
            self._parent.fields.pop(self._key, None)
            return
        raise ValueError("Cannot remove the item schema of a ListNode; use replace()")

    def field(self, subpath: SchemaPath) -> FieldHandle:
        """Return a handle to a nested field within this field's schema node."""
        container = self._as_object_node()
        parent, key, target = _resolve_target(container, _split_schema_path(subpath))
        return FieldHandle(parent, key, target)

    def has_field(self, subpath: SchemaPath) -> bool:
        """Check if a nested field exists within this field's schema node."""
        container = self._as_object_node()
        try:
            _resolve_target(container, _split_schema_path(subpath))
        except KeyError:
            return False

        return True

    def add_field(
        self,
        path: SchemaPath,
        spec: Any = None,
        *,
        required: Condition | None = None,
        default: Any = UNSET,
        default_factory: Callable[[], Any] | None = None,
        nullable: Condition | None = None,
    ) -> FieldHandle:
        """Add a new field to this field's schema node."""
        container, field_name = _resolve_container_for_add(
            self._as_object_node(), _split_schema_path(path)
        )
        node = _build_field_node(
            spec,
            required=required,
            default=default,
            default_factory=default_factory,
            nullable=nullable,
        )
        container.fields[field_name] = node
        return FieldHandle(container, field_name, node)

    def remove_field(self, subpath: SchemaPath) -> FieldHandle:
        """Remove a nested field from this field's schema node."""
        self.field(subpath).remove()
        return self

    def set_unknown(
        self, policy: UnknownPolicy | list[ValidatorSpec] | tuple[ValidatorSpec, ...]
    ) -> FieldHandle:
        """Set the unknown field policy for this field's schema node."""
        container = self._as_object_node()
        container.unknown = (
            list(policy) if isinstance(policy, (list, tuple)) else policy
        )
        return self

    def _as_object_node(self) -> ObjectNode:
        """Return the underlying node as an ObjectNode."""
        if isinstance(self._node, ObjectNode):
            return self._node

        if isinstance(self._node, ListNode) and isinstance(self._node.item, ObjectNode):
            return self._node.item

        raise TypeError(
            f"Node {type(self._node).__name__} does not contain named child fields"
        )


def _build_field_node(
    spec: Any = None,
    *,
    required: Condition | None = None,
    default: Any = UNSET,
    default_factory: Callable[[], Any] | None = None,
    nullable: Condition | None = None,
) -> SchemaNode:
    """Build a schema node from a spec and optional modifiers."""
    node: SchemaNode = FieldNode() if spec is None else adapt_node(spec)

    if default_factory is not None:
        node.optional(default_factory=default_factory)

    elif default is not UNSET:
        node.optional(default=default)

    if required is False:
        node.optional()

    elif required is True:
        node.require()

    elif required is not None:
        node.require(required)

    if nullable is not None:
        node.allow_none(nullable)

    return node


class ValidationSchema:
    """Engine-agnostic validation implementing tree representation."""

    def __init__(
        self,
        root: ObjectNode | None = None,
        *,
        source_adapter: str = "tree",
    ) -> None:
        self.root: ObjectNode = root if root is not None else ObjectNode()
        self.source_adapter: str = source_adapter

    def field(self, path: SchemaPath) -> FieldHandle:
        """Return a handle to a field in the schema tree for a given path."""
        parent, key, target = _resolve_target(self.root, _split_schema_path(path))
        return FieldHandle(parent, key, target)

    def has_field(self, path: SchemaPath) -> bool:
        """Check if a field exists in the schema tree for a given path."""
        try:
            _resolve_target(self.root, _split_schema_path(path))
            return True
        except KeyError:
            return False

    def add_field(
        self,
        path: SchemaPath,
        spec: Any = None,
        *,
        required: Condition | None = None,
        default: Any = UNSET,
        default_factory: Callable[[], Any] | None = None,
        nullable: Condition | None = None,
    ) -> FieldHandle:
        """Add a new field to the schema tree at the given path."""
        container, field_name = _resolve_container_for_add(
            self.root, _split_schema_path(path)
        )
        node = _build_field_node(
            spec,
            required=required,
            default=default,
            default_factory=default_factory,
            nullable=nullable,
        )
        container.fields[field_name] = node
        return FieldHandle(container, field_name, node)

    def remove_field(self, path: SchemaPath) -> ValidationSchema:
        """Remove a field from the schema tree at the given path."""
        self.field(path).remove()
        return self

    def before(
        self, *validators: ValidatorSpec, prepend: bool = False
    ) -> ValidationSchema:
        """Add validators to the beginning of the root validator chain."""
        self.root.before(*validators, prepend=prepend)
        return self

    def after(
        self, *validators: ValidatorSpec, prepend: bool = False
    ) -> ValidationSchema:
        """Add validators to the end of the root validator chain."""
        self.root.after(*validators, prepend=prepend)
        return self

    def set_unknown(
        self, policy: UnknownPolicy | list[ValidatorSpec] | tuple[ValidatorSpec, ...]
    ) -> ValidationSchema:
        """Set the unknown field policy for the root of the schema tree."""
        self.root.unknown = (
            list(policy) if isinstance(policy, (list, tuple)) else policy
        )
        return self

    def clone(self) -> ValidationSchema:
        """Return a deep copy of the validation schema."""
        return ValidationSchema(
            root=self.root.clone(),
            source_adapter=self.source_adapter,
        )

    def validate(
        self,
        data: dict[str, Any],
        context: types.Context | None = None,
        *,
        partial: bool = False,
    ) -> tuple[dict[str, Any], types.ErrorDict]:
        """Validate a data dictionary against the schema tree."""
        return validate_tree(self.root, data, context, partial=partial)


def adapt_schema(raw_schema: Any) -> ValidationSchema:
    """Adapt any supported schema definition (or zero-arg factory) into a
    ``ValidationSchema``.
    """
    return _adapt_schema(raw_schema, allow_factory=True)


def _adapt_schema(raw_schema: Any, *, allow_factory: bool) -> ValidationSchema:
    """Adapt any supported schema definition into a ``ValidationSchema``.

    If ``allow_factory`` is True, zero-arg callables will be invoked to produce
    a schema.

    """
    if isinstance(raw_schema, ValidationSchema):
        return raw_schema.clone()

    if isinstance(raw_schema, ObjectNode):
        return ValidationSchema(root=raw_schema.clone(), source_adapter="tree")

    for adapter in get_schema_adapters():
        if adapter.can_adapt(raw_schema):
            node = adapter.to_node(raw_schema)
            if not isinstance(node, ObjectNode):
                raise SchemaAdapterError(
                    f"Adapter {adapter.name!r} produced {type(node).__name__}, "
                    "expected ObjectNode for top-level schema"
                )
            return ValidationSchema(root=node, source_adapter=adapter.name)

    # this is a CKAN's classic "zero-arg factory" pattern, where the schema is
    # defined as a function that returns a schema dict.
    if allow_factory and callable(raw_schema) and not isinstance(raw_schema, type):
        return _adapt_schema(raw_schema(), allow_factory=False)

    raise SchemaAdapterError(
        f"No registered schema adapter can handle {raw_schema!r} "
        f"(type: {type(raw_schema).__name__})"
    )


def adapt_node(raw_field: Any) -> SchemaNode:
    """Adapt any supported field or subschema spec into a ``SchemaNode``."""
    if isinstance(raw_field, ValidationSchema):
        return raw_field.root.clone()
    if isinstance(raw_field, SchemaNode):
        return raw_field.clone()

    for adapter in get_schema_adapters():
        if adapter.can_adapt_field(raw_field):
            return adapter.to_node(raw_field)

    raise SchemaAdapterError(
        f"No registered schema adapter can handle field spec {raw_field!r} "
        f"(type: {type(raw_field).__name__})"
    )


def get_schema(
    name: str,
    variant: str | None = None,
    context: types.Context | None = None,
) -> ValidationSchema:
    """Resolve a named validation schema, optionally for a specific ``variant``.

    After instantiation and adaptation into a ``ValidationSchema``, all plugins
    implementing ``IValidationSchema.modify_validation_schema()`` are invoked
    in plugin order.
    """
    if not schemas:
        schemas.collect()

    if not variant:
        name, variant = _normalize_schema_key(name)

    entry = schemas.get((name, variant))
    if entry is None:
        raise UnknownSchema(f"Validation schema {name} (variant={variant}) not found")

    schema = adapt_schema(entry)

    for plugin in p.PluginImplementations(p.IValidationSchema):
        updated = plugin.modify_validation_schema(
            name, schema, variant=variant, context=context
        )
        if updated is not None:
            schema = adapt_schema(updated)

    return schema


def _normalize_schema_key(key: SchemaKey) -> NormalizedKey:
    """Transform a schema key into a normalized tuple of (name, variant)."""
    if isinstance(key, tuple):
        name, variant = key
        return (name, variant or None)
    if ":" in key:
        name, variant = key.split(":", 1)
        return (name, variant or None)
    return (key, None)


def collect_schemas() -> dict[NormalizedKey, Any]:
    """Collect all validation schemas from CKAN core and plugins."""
    result: dict[NormalizedKey, Any] = {}
    for module_path in ("ckan.logic.schema", "ckan.logic.schema.file"):
        for name, fn in _import_module_functions(module_path).items():
            result[(name, None)] = fn

    resolved_plugins: dict[NormalizedKey, str] = {}
    for plugin in p.PluginImplementations(p.IValidationSchema):
        for raw_key, entry in plugin.get_validation_schemas().items():
            key = _normalize_schema_key(raw_key)
            if key in resolved_plugins:
                raise NameConflict(
                    f"The validation schema {key!r} is already implemented "
                    f"in {resolved_plugins[key]!r}"
                )
            resolved_plugins[key] = plugin.name
            result[key] = entry
    return result


schemas: Registry[Any, NormalizedKey] = Registry(collector=collect_schemas)


def reset() -> None:
    """Reset all validation registries (schemas, adapters, validators)."""
    schemas.reset()
    adapters.reset()
    validators.reset()
