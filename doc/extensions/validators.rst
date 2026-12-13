Validation and schemas
======================

Validation in CKAN has two goals:

* Ensure that incoming data satisfies structural and business rules
* Convert raw input values into the normalized form expected by actions and
  models

CKAN's validation layer is built around a canonical **tree representation**
(:py:class:`~ckan.logic.validation.ValidationSchema`). Classic CKAN dictionary
schemas, tree-native schemas, and schemas adapted from external libraries (such
as Pydantic or Marshmallow via plugins) all compile into the same tree of
nodes. Because of this shared representation, extensions can inspect, extend,
or override individual fields without knowing which library originally defined
the schema.

Quick start
-----------

Input dictionaries are validated with :py:meth:`ValidationSchema.validate()
<ckan.logic.validation.ValidationSchema.validate>` or with
:py:func:`ckan.plugins.toolkit.navl_validate`:

.. code-block:: python

   import ckan.plugins.toolkit as tk

   schema = {
       "name": [tk.get_validator("not_empty"), tk.get_validator("unicode_safe")],
       "age": [tk.get_validator("ignore_missing"), tk.get_validator("convert_int")],
       "role": [tk.get_validator("default")("member")],
       "__extras": [tk.get_validator("ignore")],
   }

   data, errors = tk.navl_validate({"name": "alice", "age": "30"}, schema)
   assert errors == {}
   assert data == {"name": "alice", "age": 30, "role": "member"}

Both functions accept a dictonary with data that needs validation; validation
schema represented by a :py:class:`~ckan.logic.validation.ValidationSchema`, a
classic CKAN dictionary schema, or any object supported by a registered
:py:class:`~ckan.logic.validation.SchemaAdapter`; and optional validation context;

Validation always results in a two-item tuple. If validation succeeds, its
first item contains the converted values and second item is an empty
``dict``. If validation fails, second item is a dictionary with all the
validation errors (for example ``{"age": ["Please enter an integer value"]}``
or ``{"resources": [{}, {"url": ["Missing value"]}]}``). Structure of the
dictinary with errors resembles structure of the input data, so that errors in
nested fields can be correcty identified according to the provided data
structure. In the previous example, first resoruce has no validation errors,
while second has invalid ``url``.

For API actions, schemas can be accessed from inside the actionwith
:py:func:`ckan.plugins.toolkit.get_schema`. Alternatively, you can apply schema
to the action via :py:func:`~ckan.plugins.toolkit.validate_action_data`
decorator and it will validate the input automatically, so that when action
code begins, you can be sure that data is valid.

.. code-block:: python

   import ckan.plugins.toolkit as tk

   @tk.validate_action_data("file_show")
   def my_file_action(context, data_dict):
       # data_dict is already validated; ValidationError is raised on errors
       return data_dict

   # Or resolve and validate explicitly:
   def my_explicit_action(context, data_dict):
       schema = tk.get_schema("file_show", context=context)
       data, errors = schema.validate(data_dict, context)
       if errors:
           raise tk.ValidationError(errors)
       return data


Writing validator functions
---------------------------

Validators must not be called directly. Instead, use them to build a schema and
let CKAN's validation engine invoke them. CKAN supports four validator
signatures:

1. **1-argument** value validators: ``fn(value) -> Any``
2. **2-argument** context-aware validators: ``fn(value, context) -> Any``
3. **Tree-aware** validators decorated with
   :py:func:`~ckan.logic.validation.tree_validator`: ``fn(field: FieldContext) -> Any``
4. **4-argument** legacy navl validators: ``fn(key, data, errors, context) -> None``

.. tip::

   Prefer 1-argument or 2-argument functions for simple value checks and
   conversions, and :py:func:`~ckan.logic.validation.tree_validator` whenever
   you need cross-field access, nested tree lookups, or fine-grained error
   reporting.

   4-argument validator can be potentially removed in future in favor of
   tree-aware validator.

1-argument validators
~~~~~~~~~~~~~~~~~~~~~

A 1-argument validator receives the current field value and returns the
converted value. Raise :py:exc:`~ckan.plugins.toolkit.Invalid` when the value
is invalid:

.. code-block:: python

   import ckan.plugins.toolkit as tk

   def lowercase_slug(value):
       if not isinstance(value, str):
           raise tk.Invalid(tk._("Must be a string"))
       slug = value.strip().lower()
       if " " in slug:
           raise tk.Invalid(tk._("Spaces are not allowed"))
       return slug

2-argument validators
~~~~~~~~~~~~~~~~~~~~~

A 2-argument validator also receives CKAN's ``context`` dictionary. Use this
when validation needs database access, configuration, or the active user:

.. code-block:: python

   import ckan.plugins.toolkit as tk

   def reserved_for_sysadmin(value, context):
       if value == "system" and not context.get("user_is_admin"):
           raise tk.Invalid(tk._("Only sysadmins may use the reserved name"))
       return value

Parameterized validator factories
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

When a validator needs configuration arguments, write a factory function that
returns a validator closure:

.. code-block:: python

   import ckan.plugins.toolkit as tk

   def min_length(limit: int):
       def validator(value):
           if not isinstance(value, str) or len(value) < limit:
               raise tk.Invalid(
                   tk._("Must be at least %(n)s characters long") % {"n": limit}
               )
           return value
       return validator

   schema = {"title": [tk.get_validator("not_empty"), min_length(5)]}

4-argument legacy navl validators
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Classic CKAN validators may accept four arguments
``(key, data, errors, context)``, where ``key`` is a flattened tuple path (such
as ``("resources", 0, "url")``), ``data`` is a flat-dict proxy over the whole
payload, and ``errors`` maps flattened keys to lists of error strings:

.. code-block:: python

   import ckan.plugins.toolkit as tk

   def legacy_non_empty(key, data, errors, context):
       value = data.get(key)
       if value is tk.missing or not value:
           errors[key].append(tk._("Missing value"))
           raise tk.StopOnError

Existing 4-argument validators continue to work seamlessly inside CKAN's tree
engine (including inside schemas adapted from external libraries), but for new
code prefer :ref:`tree-aware-validators`.

Reporting errors and controlling flow
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

There are three ways a validator can report errors or stop further validators
in the current field's pipeline:

1. **Raise** :py:exc:`~ckan.plugins.toolkit.Invalid`: appends ``exc.error`` to
   the current field's error list. Subsequent validators on the same field
   continue running so all errors can be collected.

   .. code-block:: python

      def positive_int(value):
          try:
              number = int(value)
          except (TypeError, ValueError):
              raise tk.Invalid(tk._("Please enter an integer value"))
          if number <= 0:
              raise tk.Invalid(tk._("Value must be positive"))
          return number

2. **Raise** :py:exc:`~ckan.plugins.toolkit.StopOnError`: immediately halts
   the remaining validators in the current field's pipeline without adding an
   error on its own (typically used after appending an error or dropping a
   missing/empty value).

   .. code-block:: python

      from ckan.logic.validation import FieldContext, tree_validator
      import ckan.plugins.toolkit as tk

      @tree_validator
      def require_string_then_stop(field: FieldContext):
          if not isinstance(field.value, str):
              field.add_error(tk._("Must be a string"))
              raise tk.StopOnError
          return field.value

3. **Record multiple or cross-field errors** via
   :py:meth:`FieldContext.add_error() <ckan.logic.validation.FieldContext.add_error>`
   (in tree validators) or ``errors[target_key].append(...)`` (in 4-argument
   validators):

   .. code-block:: python

      @tree_validator
      def check_password_strength(field: FieldContext):
          value = str(field.value)
          if len(value) < 8:
              field.add_error(tk._("Must be at least 8 characters"))
          if value.isalpha():
              field.add_error(tk._("Must contain at least one digit or symbol"))
          return value

Registering and reusing validators
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Rather than importing validator functions directly between extensions, register
them via :py:class:`~ckan.plugins.interfaces.IValidators` so other extensions
can look them up or override them:

.. code-block:: python

   import ckan.plugins as p
   import ckan.plugins.toolkit as tk

   class MyValidatorsPlugin(p.SingletonPlugin):
       p.implements(p.IValidators)

       def get_validators(self):
           return {
               "lowercase_slug": lowercase_slug,
               "min_length": min_length,
           }

Registered validators can be referenced in three ways:

Via :py:func:`~ckan.plugins.toolkit.get_validator`. This option is prefered
when you need validator factory inside existing function:

.. code-block:: python

   schema = {"slug": [tk.get_validator("default")(0), tk.get_validator("int_validator")]}

By **string name** directly in a schema definition(resolved lazily through
:py:func:`~ckan.plugins.toolkit.get_validator`). This form does not support
validator factories that accept arguments, e.g ``default(0)``:

.. code-block:: python

   schema = {"slug": ["not_empty", "lowercase_slug"]}

With :py:func:`~ckan.logic.validation.validator_args` (also available as
``tk.validator_args``), which injects validators matching the function's
parameter names:

.. code-block:: python

   from ckan.logic.validation import validator_args

   @validator_args
   def my_item_schema(not_empty, lowercase_slug, ignore_missing):
       return {
           "slug": [not_empty, lowercase_slug],
           "notes": [ignore_missing],
       }


.. _tree-aware-validators:

Tree-aware validators
---------------------

:py:func:`~ckan.logic.validation.tree_validator` is the recommended way to write
validators that need access to sibling fields, the root payload, field paths,
cross-field error reporting, or conditional field removal.

Unlike 4-argument navl validators, tree validators operate on CKAN's canonical
tree rather than flattened tuple dictionaries, so they work identically on:

* Classic navl dictionary schemas
* Native :py:class:`~ckan.logic.validation.ValidationSchema` trees
* Direct nested dictionaries and lists of scalars
* Schemas adapted from Pydantic, Marshmallow, or any custom
  :py:class:`~ckan.logic.validation.SchemaAdapter`

Defining a tree validator
~~~~~~~~~~~~~~~~~~~~~~~~~

Decorate a function taking a single
:py:class:`~ckan.logic.validation.FieldContext` argument:

.. code-block:: python

   from ckan.logic.validation import FieldContext, tree_validator
   import ckan.plugins.toolkit as tk

   @tree_validator
   def trim_and_check_unique_with_sibling(field: FieldContext):
       value = str(field.value).strip()
       if value == field.get_sibling("name"):
           field.add_error(tk._("Must differ from 'name'"))
       return value

Return value semantics:

* Returning any **non-``None``** value replaces ``field.value``.
* Returning ``None`` (including an implicit return) leaves ``field.value``
  unchanged, so check-only validators do not accidentally overwrite the field
  with ``None``.
* To explicitly set the field's value to ``None``, assign
  ``field.value = None``.

Examples of ``FieldContext`` helpers:

.. code-block:: python

   from ckan.logic.validation import FieldContext, tree_validator
   import ckan.plugins.toolkit as tk

   @tree_validator
   def drop_blank_string(field: FieldContext):
       if field.value == "":
           field.drop()
           return None
       return field.value

   @tree_validator
   def check_date_range(field: FieldContext):
       start = field.get_sibling("start_date", None)
       if start and field.value < start:
           field.add_error(tk._("End date cannot be earlier than start date"))
           field.add_error(tk._("Must be before end date"), path="start_date")
       return field.value

   @tree_validator
   def resource_name_differs_from_dataset(field: FieldContext):
       if field.value == field.get_path("name"):
           field.add_error(tk._("Resource name cannot duplicate dataset name"))
       return field.value

Handling missing values with ``on_missing``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

By default, ``@tree_validator`` sets ``on_missing=False``: the validator is
**skipped** whenever ``field.value is tk.missing``. Pass ``on_missing=True``
when a validator needs to run on absent fields (for example to compute a value
from a sibling field or from context):

.. code-block:: python

   from ckan.logic.validation import FieldContext, tree_validator
   import ckan.plugins.toolkit as tk

   @tree_validator(on_missing=True)
   def default_title_from_name(field: FieldContext):
       if field.value is tk.missing or not field.value:
           return field.get_sibling("name")
       return field.value

   @tree_validator
   def normalize_title(field: FieldContext):
       # Only runs if the field was provided OR populated by an earlier validator
       return str(field.value).strip()

Per-validator missing execution works cleanly across pipelines: if
``default_title_from_name`` populates ``field.value`` (for example returns
``"my-dataset"``), ``field.value`` is no longer ``missing``, so
``normalize_title`` runs on ``"my-dataset"``; if ``default_title_from_name``
leaves ``field.value`` as ``missing``, ``normalize_title`` (which has
``on_missing=False``) is skipped.

Tree validation schemas
-----------------------

All public tree-schema classes and functions live in
:py:mod:`ckan.logic.validation`.

Node types
~~~~~~~~~~

A :py:class:`~ckan.logic.validation.ValidationSchema` wraps a root
:py:class:`~ckan.logic.validation.ObjectNode` composed of three
:py:class:`~ckan.logic.validation.SchemaNode` subclasses:

:py:class:`~ckan.logic.validation.FieldNode`
   Validates a single leaf value (string, integer, boolean, opaque object, or a
   field adapted from an external library).

:py:class:`~ckan.logic.validation.ObjectNode`
   Validates a dictionary with named child ``fields`` (each of which may be a
   ``FieldNode``, another ``ObjectNode``, or a ``ListNode``) and an ``unknown``
   policy controlling undeclared keys:

   * ``"ignore"``: silently drop unknown keys (default on new ``ObjectNode``)
   * ``"keep"``: preserve unknown keys in the output dictionary
   * ``"forbid"``: record an unexpected-field error for every unknown key
   * ``"collect"``: group unknown keys under ``output["__extras"]`` (default
     for navl dicts without ``__extras``)

:py:class:`~ckan.logic.validation.ListNode`
   Validates a ``list`` whose elements are each validated by ``item`` (a
   ``FieldNode`` for lists of scalars, an ``ObjectNode`` for lists of dicts, or
   another ``ListNode`` for nested lists).

Unlike classic navl schemas, tree schemas support **direct nested objects** and
**lists of scalars** out of the box:

.. code-block:: python

   from ckan.logic.validation import (
       FieldNode,
       ListNode,
       ObjectNode,
       ValidationSchema,
   )

   schema = ValidationSchema(
       ObjectNode(
           unknown="forbid",
           fields={
               "title": FieldNode(required=True, core_validators=["unicode_safe"]),
               "address": ObjectNode(
                   required=True,
                   fields={
                       "city": FieldNode(required=True),
                       "zip": FieldNode(has_default=True, default="00000"),
                   },
               ),
               "tags": ListNode(
                   item=FieldNode(core_validators=[lambda v: str(v).strip()]),
               ),
           },
       )
   )

   data, errors = schema.validate(
       {
           "title": "Dataset",
           "address": {"city": "Kyiv"},
           "tags": [" open ", " data "],
       }
   )
   assert errors == {}
   assert data == {
       "title": "Dataset",
       "address": {"city": "Kyiv", "zip": "00000"},
       "tags": ["open", "data"],
   }

.. note::

   **Navl nested-dict edge case**: In classic CKAN dictionary schemas adapted
   via :py:class:`~ckan.logic.validation.NavlAdapter`, assigning a nested
   ``dict`` to a field (such as ``{"resources": {"url": [not_empty]}}``) means
   a **list of dicts** (adapted as ``ListNode(item=ObjectNode(...))``) to
   preserve backward compatibility with existing CKAN schemas. Direct single
   nested objects are available when building ``ObjectNode`` trees directly or
   through adapters such as Pydantic and Marshmallow.

Modifying schemas with ``ValidationSchema`` and ``FieldHandle``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Every :py:class:`~ckan.logic.validation.ValidationSchema` returned by
:py:func:`ckan.plugins.toolkit.get_schema` exposes a fluent modification API
that works identically regardless of whether the schema came from a navl dict,
a tree definition, or a custom adapter.

**Addressing fields** with :py:meth:`~ckan.logic.validation.ValidationSchema.field`:


.. list-table::
   :widths: 30 70
   :header-rows: 0

   * - Top-level field
     - ``schema.field("email")``
   * - Direct nested object field
     - ``schema.field("address.city")``
   * - List item (scalar or object)
     - ``schema.field("resources.*.url")``
   * - List-of-dicts shorthand
     - ``schema.field("resources.url")`` traverses into
       ``resources``'s item ``ObjectNode`` automatically
   * - Existence check
     - ``schema.has_field("resources.*.format")``

**Adding validators around existing validation**:

Each node runs three stages in order:
``before_validators`` -> ``core_validators`` -> ``after_validators``.

.. code-block:: python

   # Run before the field's core validation (e.g. normalize raw input)
   schema.field("email").prepend(lambda v: v.strip() if isinstance(v, str) else v)
   schema.field("email").before("unicode_safe")

   # Run after the field's core validation (e.g. business rules)
   schema.field("email").append("email_validator")
   schema.field("email").after(check_allowed_domain)

   # Whole-object hooks on the root schema
   schema.before(normalize_root_payload)
   schema.after(check_cross_field_invariants)

**Adding, replacing, and removing fields**:

.. code-block:: python

   # Add a new field anywhere in the tree
   schema.add_field("department", ["unicode_safe"], required=True)
   schema.add_field("resources.*.checksum", ["unicode_safe"], default="")

   # Replace a field's validation completely (accepts validator lists, SchemaNode,
   # ValidationSchema, or any object supported by a registered SchemaAdapter)
   schema.field("email").replace(["not_empty", custom_email_validator])
   schema.field("metadata").replace(
       ObjectNode(fields={"version": FieldNode(required=True)})
   )

   # Remove a field or wipe its validators
   schema.remove_field("obsolete_field")
   schema.field("notes").clear_validators()

   # Change unknown-key policy on the root object
   schema.set_unknown("ignore")  # "ignore" | "keep" | "forbid" | "collect"

**Presence, defaults, and nullability**:

.. code-block:: python

   schema.field("author").required()
   schema.field("license_id").optional(default="cc-by")
   schema.field("tags").optional(default_factory=list)
   schema.field("address").nullable()
   schema.field("internal_state").ignore()
   schema.field("id").forbid()

**Conditional predicates** (``Condition = bool | Callable[[FieldContext], bool]``):

``required()``, ``optional(when=...)``, ``nullable()``, ``ignore()``, and
``forbid()`` all accept an optional predicate callable receiving a
:py:class:`~ckan.logic.validation.FieldContext`. This replaces many single-use
navl validators such as ``ignore_not_sysadmin`` and ``empty_if_not_sysadmin``:

.. code-block:: python

   # Ignore plugin_data unless caller is a sysadmin
   schema.field("plugin_data").ignore(
       lambda fc: not fc.context.get("user_is_admin")
   )

   # Forbid specifying a custom ID unless caller is a sysadmin
   schema.field("id").forbid(
       lambda fc: not fc.context.get("user_is_admin")
   )

   # Require owner_org only when private is True
   schema.field("owner_org").required(
       lambda fc: bool(fc.get_sibling("private"))
   )

   # Allow omitting name during partial/update calls
   schema.field("name").optional(
       when=lambda fc: bool(fc.context.get("for_update"))
   )

   # Allow None for metadata only when explicitly enabled in context
   schema.field("metadata").nullable(
       lambda fc: bool(fc.context.get("allow_null_metadata"))
   )

**Partial validation and cloning**:

.. code-block:: python

   # Partial validation skips required checks and default insertion for absent keys
   data, errors = schema.validate({"title": "Updated"}, context, partial=True)

   # Clone before mutating a shared ValidationSchema instance
   strict_schema = schema.clone()
   strict_schema.field("title").required()


Extending schemas with ``IValidationSchema``
--------------------------------------------

Extensions register, modify, and adapt schemas by implementing
:py:class:`~ckan.plugins.interfaces.IValidationSchema`.

Providing schemas and variants
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Implement :py:meth:`~ckan.plugins.interfaces.IValidationSchema.get_validation_schemas`
to register new schemas or replace core schemas. Keys may be plain schema names
(``"my_action"``) or variant keys expressed as ``(name, variant)`` tuples or
``"name:variant"`` strings:

.. code-block:: python

   import ckan.plugins as p
   import ckan.plugins.toolkit as tk

   class MySchemasPlugin(p.SingletonPlugin):
       p.implements(p.IValidationSchema, inherit=True)

       def get_validation_schemas(self):
           return {
               # Plain navl dict
               "report_create": {
                   "title": ["not_empty", "unicode_safe"],
                   "summary": ["ignore_missing", "unicode_safe"],
                   "__extras": ["ignore"],
               },
               # Variant using tuple key (or "report_create:public")
               ("report_create", "public"): {
                   "title": ["not_empty", "unicode_safe"],
                   "license_id": ["not_empty", "unicode_safe"],
                   "__extras": ["ignore"],
               },
               # Zero-arg factory (called on each get_schema lookup)
               "report_search": build_report_search_schema,
           }

Retrieve schemas via :py:func:`ckan.plugins.toolkit.get_schema`:

.. code-block:: python

   base_schema = tk.get_schema("report_create")
   public_schema = tk.get_schema("report_create", variant="public")
   # Equivalent shorthand:
   public_schema = tk.get_schema("report_create:public")

Or bind them directly to actions with
:py:func:`~ckan.plugins.toolkit.validate_action_data`, including dynamic
variant selection:

.. code-block:: python

   @tk.validate_action_data(
       "report_create",
       variant=lambda context, data_dict: "public" if data_dict.get("visibility") == "public" else None,
   )
   def report_create(context, data_dict):
       return data_dict

.. note::

   If two plugins both register the exact same ``(name, variant)`` key in
   ``get_validation_schemas()``, CKAN raises
   :py:exc:`~ckan.logic.NameConflict`. Plugins that want to extend an existing
   schema should implement ``modify_validation_schema()`` instead.

Modifying existing schemas
~~~~~~~~~~~~~~~~~~~~~~~~~~

Implement
:py:meth:`~ckan.plugins.interfaces.IValidationSchema.modify_validation_schema`
to modify any resolved schema in place (returning ``None``) or return a
replacement schema. Every plugin implementing ``IValidationSchema`` is called
in plugin order:

.. code-block:: python

   from typing_extensions import override
   from ckan.logic.validation import ValidationSchema
   import ckan.plugins as p
   import ckan.plugins.toolkit as tk

   class MyModifierPlugin(p.IValidationSchema, p.SingletonPlugin):
       @override
       def modify_validation_schema(
           self,
           name: str,
           schema: ValidationSchema,
           variant: str | None = None,
           context: dict | None = None,
       ):
           if name == "report_create":
               schema.field("title").prepend(
                   lambda v: v.strip() if isinstance(v, str) else v
               )
               schema.add_field("organization_id", ["unicode_safe"], required=False)

               if variant == "public":
                   schema.field("organization_id").required()

           # Modify a whole family of schemas at once
           if name.startswith("file_") and schema.has_field("name"):
               schema.field("name").append(disallow_reserved_filenames)


Mixing validator types and schema libraries
-------------------------------------------

Because every schema adapter compiles into the same tree of ``ObjectNode``,
``ListNode``, and ``FieldNode`` instances, you can freely combine validators
and schema definitions from different sources within a single schema.

Adapting schemas and fields programmatically
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Use :py:func:`~ckan.logic.validation.adapt_schema` to turn any supported
top-level schema into a :py:class:`~ckan.logic.validation.ValidationSchema`,
and :py:func:`~ckan.logic.validation.adapt_node` to convert field-level specs:

.. code-block:: python

   from ckan.logic.validation import adapt_node, adapt_schema

   # Start from a classic navl dict
   schema = adapt_schema({"name": ["not_empty", "unicode_safe"]})

   # Add a field backed by a classic validator list, a @tree_validator, or an
   # external library field/model when its adapter plugin is enabled
   schema.add_field("slug", ["not_empty", lowercase_slug])
   schema.add_field("summary", [default_title_from_name, normalize_title])

Mixing CKAN validators with Pydantic or Marshmallow
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

CKAN core includes only :py:class:`~ckan.logic.validation.NavlAdapter`.
Adapters for external libraries are provided by plugins (for example the
``example_pydantic_schema`` and ``example_marshmallow_schema`` plugins under ``ckanext/``).

Once an adapter plugin is enabled, one plugin can register a Pydantic or
Marshmallow schema while another plugin modifies it using standard CKAN
validators, without even importing Pydantic or Marshmallow:

.. code-block:: python

   # Plugin A provides a Pydantic v2 BaseModel (with pydantic_schema enabled)
   from pydantic import BaseModel, Field
   import ckan.plugins as p

   class Address(BaseModel):
       city: str
       zip_code: str = "00000"

   class DatasetPayload(BaseModel):
       name: str = Field(min_length=2)
       address: Address | None = None
       tags: list[str] = Field(default_factory=list)

   class ProviderPlugin(p.SingletonPlugin):
       p.implements(p.IValidationSchema, inherit=True)

       def get_validation_schemas(self):
           return {"dataset_payload": DatasetPayload}

   # Plugin B modifies it agnostically using classic CKAN & tree validators
   class ModifierPlugin(p.SingletonPlugin):
       p.implements(p.IValidationSchema, inherit=True)

       def modify_validation_schema(self, name, schema, variant=None, context=None):
           if name == "dataset_payload":
               # Prepend a 1-arg CKAN validator to a nested Pydantic field
               schema.field("address.city").prepend(
                   lambda v: v.strip() if isinstance(v, str) else v
               )
               # Require the nested object conditionally
               schema.field("address").required(
                   lambda fc: bool(fc.context.get("require_address"))
               )
               # Add a classic CKAN field onto the Pydantic-backed schema
               schema.add_field("custom_code", ["not_empty", "unicode_safe"])
               # Or completely replace a Pydantic field with CKAN validators
               schema.field("tags").replace(["ignore_missing"])
           return None

The reverse works too — you can replace a field on a classic navl schema with a
Pydantic ``BaseModel`` or a Marshmallow ``Field``:

.. code-block:: python

   from marshmallow import fields, validate
   from ckan.logic.validation import adapt_schema

   # Replace a navl leaf with a Marshmallow field (with marshmallow_schema enabled)
   schema = adapt_schema({"age": ["ignore_missing", "unicode_safe"]})
   schema.field("age").replace(
       fields.Int(required=True, validate=validate.Range(min=18))
   )

   # Replace a navl leaf with a nested Pydantic model (with pydantic_schema enabled)
   schema = adapt_schema({"location": ["ignore_missing"]})
   schema.field("location").replace(Address)


Creating custom validation adapters
-----------------------------------

Any schema library (such as ``dataclasses``, ``attrs``, ``cerberus``,
``voluptuous``, ``msgspec``, or JSON Schema) can be plugged into CKAN by
implementing :py:class:`~ckan.logic.validation.SchemaAdapter` and registering
it via
:py:meth:`~ckan.plugins.interfaces.IValidationSchema.get_validation_schema_adapters`.

Complete custom adapter example (Python ``dataclasses``)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

   from __future__ import annotations

   import dataclasses
   from typing import Any, get_args, get_origin, get_type_hints
   from typing_extensions import override

   import ckan.logic.validation as v
   import ckan.plugins as p


   class DataclassSchemaPlugin(p.IValidationSchema, p.SingletonPlugin):
       @override
       def get_validation_schema_adapters(self):
           return [DataclassAdapter()]


   class DataclassAdapter(v.SchemaAdapter):
       # define readable name of the adapter for internal use and debugging
       name = "dataclass"

       def can_adapt(self, raw_schema: Any) -> bool:
           # this adapter transforms dataclasses into validation schema,
           # so it can adapt only dataclass definitions
           return isinstance(raw_schema, type) and dataclasses.is_dataclass(raw_schema)

       def to_node(self, raw_schema: Any) -> v.SchemaNode:
           # report attempt to adapt non-dataclass.
           # This can happen only if developer deliberately tries to initialize
           # adapter directly and use it manually.
           #
           # The correct way of transforming objects into schema is using
           # `adapt_schema` helper. It chooses appropriate adapter and never relies
           # on adapter that non-`can_adapt`. So, the following check is optional and
           # mainly used for demonstration
           if not self.can_adapt(raw_schema):
               raise v.SchemaAdapterError(
                   f"{self.name} cannot adapt {type(raw_schema).__name__}"
               )

           # analyze the dataclass and get list of its fields with corresponding types
           hints = get_type_hints(raw_schema)

           # create a root node of the schema, which is always an ObjectNode.
           # Inside it, fields can be represented by FieldNode, ListNode or another ObjectNode,
           # but at the top level there is always an ObjectNode.
           #
           # Root node represents the whole validated data structure. Using ObjectNode at top
           # means we can validate only dictionaries. If you want to validate a dictionary with
           # a single string field `name`, create an ObjectNode that contains FieldNode `name`.
           #
           # If you want to validate a list of resources, create an ObjectNode that contains a
           # ListNode `resources`, and inside this ListNode you'll put another ObjectNode
           # with resource schema.
           #
           # If you want to validate an `organization` field of package, create an ObjectNode
           # that contains directly nested ObjectNode `organization`.
           #
           # Basically, map validated data structure using rules:
           # dict -> ObjectNode
           # list -> ListNode
           # anything else -> FieldNode
           obj = v.ObjectNode(unknown="ignore")


           for dc_field in dataclasses.fields(raw_schema):
               # for every dataclass field, get a type of this field
               ann = hints.get(dc_field.name, Any)

               # then transform type into a node. `str` will transform into FieldNode,
               # nested dataclass will transform into another ObjectNode.
               node = self._adapt_type(ann)

               # set some validators. If field has default value, it will be applied,
               # similar to navl's `default(value)`. If field has no default, field is marked
               # as required, similar to navl's `not_missing`
               if dc_field.default is not dataclasses.MISSING:
                   node.set_optional(default=dc_field.default)
               elif dc_field.default_factory is not dataclasses.MISSING:
                   node.set_optional(default_factory=dc_field.default_factory)
               else:
                   node.set_required(True)

               # add the configured node into the root object
               obj.fields[dc_field.name] = node

           # this ObjectNode will be eventually wrapped into ValidationSchema and validate data
           # according to discovered dataclass structure.
           return obj

       def _adapt_type(self, ann: Any) -> v.SchemaNode:
           # transform types of dataclass fields into schema nodes. Nested dataclasses
           # recursively transformed into ObjectNodes
           if self.can_adapt(ann):
               return self.to_node(ann)

           # transform types like `list[int]` into a ListNode containing nested schema nodes.
           # Namely, `list[int]` is transformed to `ListNode(FieldNode)`,
           # while `list[AnotherDataclass]`  is transformed to `ListNode(ObjectNode)`
           if get_origin(ann) is list and len(get_args(ann)) == 1:
               return v.ListNode(item=self._adapt_type(get_args(ann)[0]))

           # anything else is transformed into FieldNode. Here things are not ideal and
           # may break with subscripted types, like `tuple[int, ...]`. But this is a demo,
           # so it must not be perfect
           return v.FieldNode(core_validators=[_make_type_validator(ann)])


   def _make_type_validator(expected_type: Any):
       # make a validator that verifies type of the input. Basically,
       # if dataclass has `int` field, this function will produce validator
       # that reports value as invalid if it cannot be transformed into `int`.
       #
       # This works only with simple types, that can be converted to themselves,
       # like `int(0)`, `list([])`, `str("")`. In real world these validators
       # would require more elaborate handling.
       @v.tree_validator
       def _check_type(field_ctx: v.FieldContext) -> Any:
           # dataclass fields  with Any type accepted as is
           if expected_type is Any:
               return field_ctx.value

           # any other field type will try to wrap the value, i.e `TYPE(VALUE)`.
           try:
               converted = expected_type(field_ctx.value)
           except (TypeError, ValueError):
               # if value cannot be converted into expected type, report it as invalid
               field_ctx.add_error(
                   f"Expected {getattr(expected_type, '__name__', expected_type)}"
               )
               return None

           # return converted value to override the original one. Alternatively,
           # you can mutate field in-place, via `field_ctx.value = converted`
           return converted

       return _check_type


With ``DataclassSchemaPlugin`` enabled, any plugin can register a dataclass in
``get_validation_schemas()``, validate dicts with ``tk.get_schema(...)`` or
``tk.navl_validate(...)``, and modify any field with ``schema.field(...)``
using standard CKAN validators.


Validation engine API reference
-------------------------------

.. automodule:: ckan.logic.validation
   :members:
   :undoc-members:


Built-in validators
-------------------

.. automodule:: ckan.lib.navl.validators
   :members:
   :undoc-members:

.. automodule:: ckan.logic.validators
   :members:
   :undoc-members:

.. automodule:: ckan.logic.converters
   :members:
   :undoc-members:
