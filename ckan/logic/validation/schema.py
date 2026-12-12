from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from ckan.types import Context, DataDict, ErrorDict

from .nodes import (
    UNSET,
    Condition,
    FieldContext,
    FieldNode,
    ListNode,
    ObjectNode,
    SchemaNode,
    UnknownPolicy,
    ValidatorSpec,
    validate_tree,
)

SchemaPath = str | Sequence[str]


def _split_schema_path(path: SchemaPath) -> list[str]:
    if isinstance(path, str):
        if not path:
            raise KeyError("Schema path cannot be empty")
        return path.split(".")
    segments = list(path)
    if not segments:
        raise KeyError("Schema path cannot be empty")
    return segments


def _resolve_target(
    root: ObjectNode, segments: list[str]
) -> tuple[ObjectNode | ListNode, str | None, SchemaNode]:
    current: SchemaNode = root
    parent: ObjectNode | ListNode = root
    last_key: str | None = None

    for seg in segments:
        if isinstance(current, ListNode):
            if seg in ("*", "[]"):
                parent = current
                last_key = None
                current = current.item
                continue
            if isinstance(current.item, ObjectNode) and seg in current.item.fields:
                parent = current.item
                last_key = seg
                current = current.item.fields[seg]
                continue
            raise KeyError(f"Cannot traverse segment {seg!r} on ListNode")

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

    def prepend(self, *validators: ValidatorSpec) -> FieldHandle:
        self._node.prepend(*validators)
        return self

    def before(self, *validators: ValidatorSpec) -> FieldHandle:
        self._node.before(*validators)
        return self

    def append(self, *validators: ValidatorSpec) -> FieldHandle:
        self._node.append(*validators)
        return self

    def after(self, *validators: ValidatorSpec) -> FieldHandle:
        self._node.after(*validators)
        return self

    def required(self, when: Condition = True) -> FieldHandle:
        self._node.set_required(when)
        return self

    def optional(
        self,
        default: Any = UNSET,
        default_factory: Callable[[], Any] | None = None,
        *,
        when: Callable[[FieldContext], bool] | None = None,
    ) -> FieldHandle:
        self._node.set_optional(
            default=default, default_factory=default_factory, when=when
        )
        return self

    def nullable(self, when: Condition = True) -> FieldHandle:
        self._node.set_nullable(when)
        return self

    def ignore(self, when: Condition = True) -> FieldHandle:
        self._node.ignore(when)
        return self

    def forbid(self, when: Condition = True) -> FieldHandle:
        self._node.forbid(when)
        return self

    def clear_validators(self) -> FieldHandle:
        self._node.clear_validators()
        return self

    def replace(self, spec: Any) -> FieldHandle:
        from .adapters import adapt_node

        new_node = adapt_node(spec)
        if isinstance(self._parent, ObjectNode) and self._key is not None:
            self._parent.fields[self._key] = new_node
        elif isinstance(self._parent, ListNode):
            self._parent.item = new_node
        self._node = new_node
        return self

    def remove(self) -> None:
        if isinstance(self._parent, ObjectNode) and self._key is not None:
            self._parent.fields.pop(self._key, None)
            return
        raise ValueError("Cannot remove the item schema of a ListNode; use replace()")

    def field(self, subpath: SchemaPath) -> FieldHandle:
        container = self._as_object_node()
        parent, key, target = _resolve_target(container, _split_schema_path(subpath))
        return FieldHandle(parent, key, target)

    def add_field(
        self,
        name: str,
        spec: Any = None,
        *,
        required: Condition | None = None,
        default: Any = UNSET,
        default_factory: Callable[[], Any] | None = None,
        nullable: Condition | None = None,
    ) -> FieldHandle:
        container = self._as_object_node()
        node = _build_field_node(
            spec,
            required=required,
            default=default,
            default_factory=default_factory,
            nullable=nullable,
        )
        container.fields[name] = node
        return FieldHandle(container, name, node)

    def _as_object_node(self) -> ObjectNode:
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
    from .adapters import adapt_node

    node: SchemaNode = FieldNode() if spec is None else adapt_node(spec)
    if required is False:
        node.set_optional()
    elif required is not None:
        node.set_required(required)
    if default_factory is not None:
        node.set_optional(default_factory=default_factory)
    elif default is not UNSET:
        node.set_optional(default=default)
    if nullable is not None:
        node.set_nullable(nullable)
    return node


class ValidationSchema:
    """Engine-agnostic validation schema backed by CKAN's canonical Tree IR."""

    def __init__(
        self,
        root: ObjectNode | None = None,
        *,
        source_adapter: str = "tree",
    ) -> None:
        self.root: ObjectNode = root if root is not None else ObjectNode()
        self.source_adapter: str = source_adapter

    def field(self, path: SchemaPath) -> FieldHandle:
        parent, key, target = _resolve_target(self.root, _split_schema_path(path))
        return FieldHandle(parent, key, target)

    def has_field(self, path: SchemaPath) -> bool:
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
        self.field(path).remove()
        return self

    def before(self, *validators: ValidatorSpec) -> ValidationSchema:
        self.root.before(*validators)
        return self

    def after(self, *validators: ValidatorSpec) -> ValidationSchema:
        self.root.after(*validators)
        return self

    def set_unknown(self, policy: UnknownPolicy) -> ValidationSchema:
        self.root.unknown = policy
        self.root.extras_validators.clear()
        return self

    def clone(self) -> ValidationSchema:
        return ValidationSchema(
            root=self.root.clone(),
            source_adapter=self.source_adapter,
        )

    def validate(
        self,
        data: DataDict,
        context: Context | None = None,
        *,
        partial: bool = False,
    ) -> tuple[DataDict, ErrorDict]:
        return validate_tree(self.root, data, context, partial=partial)
