Validation and schemas
======================

Validation in CKAN has two goals:

* Ensure that incoming data satisfies structural and business rules
* Convert raw input values into the normalized form expected by actions and
  models

CKAN's validation layer is built around a canonical **tree representation**
(:py:class:`~ckan.lib.validation.ValidationSchema`). Classic CKAN dictionary
schemas, tree-native schemas, and schemas adapted from external libraries (such
as Pydantic or Marshmallow via plugins) all compile into the same tree of
nodes. Because of this shared representation, extensions can inspect, extend,
or override individual fields without knowing which library originally defined
the schema.


Quick start
-----------

Input dictionaries are validated with :py:meth:`ValidationSchema.validate()
<ckan.lib.validation.ValidationSchema.validate>` or with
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
schema represented by a :py:class:`~ckan.lib.validation.ValidationSchema`, a
classic CKAN dictionary schema, or any object supported by a registered
:py:class:`~ckan.lib.validation.SchemaAdapter`; and optional validation context;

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
   :py:func:`~ckan.lib.validation.tree_validator`: ``fn(field: FieldContext) -> Any``
4. **4-argument** legacy navl validators: ``fn(key, data, errors, context) -> None``

.. tip::

   Prefer 1-argument or 2-argument functions for simple value checks and
   conversions, and :py:func:`~ckan.lib.validation.tree_validator` whenever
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

      from ckan.lib.validation import FieldContext, tree_validator
      import ckan.plugins.toolkit as tk

      @tree_validator
      def require_string_then_stop(field: FieldContext):
          if not isinstance(field.value, str):
              field.add_error(tk._("Must be a string"))
              raise tk.StopOnError
          return field.value

3. **Record multiple or cross-field errors** via
   :py:meth:`FieldContext.add_error() <ckan.lib.validation.FieldContext.add_error>`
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

   class MyValidatorsPlugin(p.IValidators, p.SingletonPlugin):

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

With :py:func:`~ckan.lib.validation.validator_args` (also available as
``tk.validator_args``), which injects validators matching the function's
parameter names:

.. code-block:: python

   from ckan.lib.validation import validator_args

   @validator_args
   def my_item_schema(not_empty, lowercase_slug, ignore_missing):
       return {
           "slug": [not_empty, lowercase_slug],
           "notes": [ignore_missing],
       }


.. _tree-aware-validators:

Tree-aware validators
---------------------

:py:func:`~ckan.lib.validation.tree_validator` is the recommended way to write
validators that need access to sibling fields, the root payload, field paths,
cross-field error reporting, or conditional field removal.

Unlike 4-argument navl validators, tree validators operate on CKAN's canonical
tree rather than flattened tuple dictionaries, so they work identically on:

* Classic navl dictionary schemas
* Native :py:class:`~ckan.lib.validation.ValidationSchema` trees
* Direct nested dictionaries and lists of scalars
* Schemas adapted from Pydantic, Marshmallow, or any custom
  :py:class:`~ckan.lib.validation.SchemaAdapter`

Defining a tree validator
~~~~~~~~~~~~~~~~~~~~~~~~~

Decorate a function taking a single
:py:class:`~ckan.lib.validation.FieldContext` argument:

.. code-block:: python

   from ckan.lib.validation import FieldContext, tree_validator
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

   from ckan.lib.validation import FieldContext, tree_validator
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

When recording child errors from an :py:class:`~ckan.lib.validation.ObjectNode`
or :py:class:`~ckan.lib.validation.ListNode` ``after`` validator, pass
``relative=True`` so ``path`` is resolved relative to ``field.path`` regardless
of nesting depth:

.. code-block:: python

   @tree_validator
   def check_period(field: FieldContext):
       if field.value["end"] < field.value["start"]:
           field.add_error(tk._("Must be >= start"), path="end", relative=True)
       return field.value

Handling missing values with ``on_missing``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

By default, ``@tree_validator`` sets ``on_missing=False``: the validator is
**skipped** whenever ``field.value is tk.missing``. Pass ``on_missing=True``
when a validator needs to run on absent fields (for example to compute a value
from a sibling field or from context):

.. code-block:: python

   from ckan.lib.validation import FieldContext, tree_validator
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
:py:mod:`ckan.lib.validation`.

Node types
~~~~~~~~~~

A :py:class:`~ckan.lib.validation.ValidationSchema` wraps a root
:py:class:`~ckan.lib.validation.ObjectNode` composed of three
:py:class:`~ckan.lib.validation.SchemaNode` subclasses:

:py:class:`~ckan.lib.validation.FieldNode`
   Validates a single leaf value (string, integer, boolean, opaque object, or a
   field adapted from an external library).

:py:class:`~ckan.lib.validation.ObjectNode`
   Validates a dictionary with named child ``fields`` (each of which may be a
   ``FieldNode``, another ``ObjectNode``, or a ``ListNode``) and an ``unknown``
   policy controlling undeclared keys:

   * ``"ignore"``: silently drop unknown keys (default on new ``ObjectNode``)
   * ``"keep"``: preserve unknown keys in the output dictionary
   * ``"forbid"``: record an unexpected-field error for every unknown key
   * ``"collect"``: group unknown keys under ``output["__extras"]`` (default
     for navl dicts without ``__extras``)

:py:class:`~ckan.lib.validation.ListNode`
   Validates a ``list`` whose elements are each validated by ``item`` (a
   ``FieldNode`` for lists of scalars, an ``ObjectNode`` for lists of dicts, or
   another ``ListNode`` for nested lists).

Unlike classic navl schemas, tree schemas support **direct nested objects** and
**lists of scalars** out of the box:

.. code-block:: python

   from ckan.lib.validation import (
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
                       "zip": FieldNode(default="00000"),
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
   via :py:class:`~ckan.lib.validation.adapter.NavlAdapter`, assigning a nested
   ``dict`` to a field (such as ``{"resources": {"url": [not_empty]}}``) means
   a **list of dicts** (adapted as ``ListNode(item=ObjectNode(...))``) to
   preserve backward compatibility with existing CKAN schemas. Direct single
   nested objects are available when building ``ObjectNode`` trees directly or
   through adapters such as Pydantic and Marshmallow.

Modifying schemas with ``ValidationSchema`` and ``FieldHandle``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Every :py:class:`~ckan.lib.validation.ValidationSchema` returned by
:py:func:`ckan.plugins.toolkit.get_schema` exposes a fluent modification API
that works identically regardless of whether the schema came from a navl dict,
a tree definition, or a custom adapter.

**Addressing fields** with :py:meth:`~ckan.lib.validation.ValidationSchema.field`:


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
   schema.field("email").before(
       lambda v: v.strip() if isinstance(v, str) else v, prepend=True
   )
   schema.field("email").before("unicode_safe")

   # Run after the field's core validation (e.g. business rules)
   schema.field("email").after("email_validator")
   schema.field("email").after(check_allowed_domain, prepend=True)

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

   schema.field("author").require()
   schema.field("license_id").optional(default="cc-by")
   schema.field("tags").optional(default_factory=list)
   schema.field("address").allow_none()
   schema.field("internal_state").ignore()
   schema.field("id").forbid()

**Conditional predicates** (``Condition = bool | Callable[[FieldContext], bool]``):

``require()``, ``optional()``, ``allow_none()``, ``ignore()``, and
``forbid()`` all accept an optional predicate callable receiving a
:py:class:`~ckan.lib.validation.FieldContext`. This replaces many single-use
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
   schema.field("owner_org").require(
       lambda fc: bool(fc.get_sibling("private"))
   )

   # Allow omitting name during partial/update calls
   schema.field("name").optional(
       lambda fc: bool(fc.context.get("for_update"))
   )

   # Allow None for metadata only when explicitly enabled in context
   schema.field("metadata").allow_none(
       lambda fc: bool(fc.context.get("allow_null_metadata"))
   )

**Partial validation and cloning**:

.. code-block:: python

   # Partial validation skips required checks and default insertion for absent keys
   data, errors = schema.validate({"title": "Updated"}, context, partial=True)

   # Clone before mutating a shared ValidationSchema instance
   strict_schema = schema.clone()
   strict_schema.field("title").require()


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
   from ckan.lib.validation import ValidationSchema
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
               schema.field("title").before(
                   lambda v: v.strip() if isinstance(v, str) else v, prepend=True
               )
               schema.add_field("organization_id", ["unicode_safe"], required=False)

               if variant == "public":
                   schema.field("organization_id").require()

           # Modify a whole family of schemas at once
           if name.startswith("file_") and schema.has_field("name"):
               schema.field("name").after(disallow_reserved_filenames)


Mixing validator types and schema libraries
-------------------------------------------

Because every schema adapter compiles into the same tree of ``ObjectNode``,
``ListNode``, and ``FieldNode`` instances, you can freely combine validators
and schema definitions from different sources within a single schema.

Adapting schemas and fields programmatically
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Use :py:func:`~ckan.lib.validation.adapt_schema` to turn any supported
top-level schema into a :py:class:`~ckan.lib.validation.ValidationSchema`:

.. code-block:: python

   from ckan.lib.validation import adapt_schema

   # Start from a classic navl dict
   schema = adapt_schema({"name": ["not_empty", "unicode_safe"]})

   # Add a field backed by a classic validator list, a @tree_validator, or an
   # external library field/model when its adapter plugin is enabled
   schema.add_field("slug", ["not_empty", lowercase_slug])
   schema.add_field("summary", [default_title_from_name, normalize_title])

Mixing CKAN validators with Pydantic or Marshmallow
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

CKAN core includes only :py:class:`~ckan.lib.validation.adapter.NavlAdapter`.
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
               # Run a 1-arg CKAN validator before a nested Pydantic field
               schema.field("address.city").before(
                   lambda v: v.strip() if isinstance(v, str) else v, prepend=True
               )
               # Require the nested object conditionally
               schema.field("address").require(
                   lambda fc: bool(fc.context.get("require_address"))
               )
               # Add a classic CKAN field onto the Pydantic-backed schema
               schema.add_field("custom_code", ["not_empty", "unicode_safe"])
               # Or completely replace a Pydantic field with CKAN validators
               schema.field("tags").replace(["ignore_missing"])
           return None

The reverse works too - you can replace a field on a classic navl schema with a
Pydantic ``BaseModel`` or a Marshmallow ``Field``:

.. code-block:: python

   from marshmallow import fields, validate
   from ckan.lib.validation import adapt_schema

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
implementing :py:class:`~ckan.lib.validation.SchemaAdapter` and registering
it via
:py:meth:`~ckan.plugins.interfaces.IValidationSchema.get_validation_schema_adapters`.

Complete custom adapter example (Python ``dataclasses``)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

   from __future__ import annotations

   import dataclasses
   from typing import Any, get_args, get_origin, get_type_hints
   from typing_extensions import override

   import ckan.lib.validation as v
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
                   node.optional(default=dc_field.default)
               elif dc_field.default_factory is not dataclasses.MISSING:
                   node.optional(default_factory=dc_field.default_factory)
               else:
                   node.require()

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

Classic navl vs. ``ValidationSchema``: migration and compatibility
------------------------------------------------------------------

.. note::

   CKAN's tree-based validation engine introduced in v3.0 is designed to be
   **backward compatible** with classic v2 navl schemas and
   validators. Existing extensions can upgrade without rewriting schemas up
   front, and can adopt the newer APIs gradually where they add value.

Existing patterns: what still works and how to modernize
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Inline dictionary schemas and validator lookups
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Previously, inline schemas fetched every validator through
:py:func:`~ckan.plugins.toolkit.get_validator` and passed the dictionary to
:py:func:`~ckan.plugins.toolkit.navl_validate`. This continues to work
unchanged. To cut boilerplate, you can now reference registered validators by
**string name** directly (factories that take arguments still use
``get_validator(...)`` or tree node options such as ``default=...``):

.. code-block:: python

   import ckan.plugins.toolkit as tk

   # Classic style (still works without changes)
   schema = {
       "name": [tk.get_validator("not_empty"), tk.get_validator("unicode_safe")],
       "notes": [tk.get_validator("ignore_missing"), tk.get_validator("unicode_safe")],
       "__extras": [tk.get_validator("ignore")],
   }
   data, errors = tk.navl_validate(raw_data, schema, context)

   # Modern equivalent with string validator names
   schema = {
       "name": ["not_empty", "unicode_safe"],
       "notes": ["ignore_missing", "unicode_safe"],
       "__extras": ["ignore"],
   }
   data, errors = tk.navl_validate(raw_data, schema, context)

Validating data: ``navl_validate`` vs. ``ValidationSchema.validate``
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

:py:func:`~ckan.plugins.toolkit.navl_validate` still accepts
``(data, schema, context)`` and now understands classic dicts, schema
factories, :py:class:`~ckan.lib.validation.ValidationSchema` instances, and any
adapter-supported object. When working with registered or adapted schemas, you
can also call :py:meth:`~ckan.lib.validation.ValidationSchema.validate`
directly:

.. code-block:: python

   from ckan.lib.validation import adapt_schema
   import ckan.plugins.toolkit as tk

   # Classic call (still works for dicts, ValidationSchema, and adapted objects)
   data, errors = tk.navl_validate(raw_data, schema, context)

   # Direct method on a resolved or adapted ValidationSchema
   schema = tk.get_schema("file_show", context=context)
   data, errors = schema.validate(raw_data, context)

   # Or adapt an inline schema (also unlocks partial=True)
   inline = adapt_schema({"name": ["not_empty", "unicode_safe"]})
   data, errors = inline.validate(raw_data, context, partial=True)

Schema factories and ``@validate_action_data``
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Passing a schema factory function to
:py:func:`~ckan.plugins.toolkit.validate_action_data` or calling a factory
function inside an action continues to work without changes. Now you can also
pass a **registered schema name** (with an optional static or dynamic
``variant``), a :py:class:`~ckan.lib.validation.ValidationSchema`, or an
adapter-supported class (such as a Pydantic model or Marshmallow schema):

.. code-block:: python

   import ckan.plugins.toolkit as tk

   # Classic style (still works without changes)
   @tk.validate_action_data(my_item_schema)
   def item_create(context, data_dict):
       return data_dict

   # Modern style: resolve by name (applies plugin modifications & variants)
   @tk.validate_action_data(
       "item_create",
       variant=lambda ctx, data: data.get("type"),
   )
   def item_create(context, data_dict):
       return data_dict

Initializing core or shared schemas inside actions
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Previously, actions imported schema factory functions directly (for example
``from ckan.logic.schema import default_package_schema``) and called them to
build a dictionary. Direct imports still work, but core schemas are now
discovered automatically in the schema registry. Resolving them through
:py:func:`~ckan.plugins.toolkit.get_schema` avoids importing CKAN internals and
automatically runs all
:py:meth:`~ckan.plugins.interfaces.IValidationSchema.modify_validation_schema`
hooks registered by enabled plugins:

.. code-block:: python

   import ckan.plugins.toolkit as tk

   # Classic style (still works, but bypasses IValidationSchema modifiers)
   from ckan.logic.schema import default_package_schema

   def my_action(context, data_dict):
       schema = context.get("schema") or default_package_schema()
       data, errors = tk.navl_validate(data_dict, schema, context)
       ...

   # Modern style: no internal imports, plugin modifications applied automatically
   def my_action(context, data_dict):
       schema = context.get("schema") or tk.get_schema(
           "default_package_schema", context=context
       )
       data, errors = schema.validate(data_dict, context)
       ...

1-, 2-, and 4-argument validators
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

All existing 1-argument, 2-argument, and 4-argument navl validators work as-is,
even when attached to tree-native, Pydantic, or Marshmallow schemas. For new
validators - and when migrating existing 4-argument validators - prefer
:py:func:`~ckan.lib.validation.tree_validator`:

.. code-block:: python

   from ckan.lib.validation import FieldContext, tree_validator
   import ckan.plugins.toolkit as tk

   # Legacy 4-argument validator (still works, discouraged for new code)
   def end_after_start_legacy(key, data, errors, context):
       end = data.get(key)
       start = data.get(key[:-1] + ("start_date",))
       if start and end and end < start:
           errors[key].append(tk._("Must be after start_date"))

   # Tree-aware replacement (clearer, faster, works on any nesting structure)
   @tree_validator
   def end_after_start(field: FieldContext):
       start = field.get_sibling("start_date", None)
       if start and field.value and field.value < start:
           field.add_error(tk._("Must be after start_date"))
       return field.value

Modifying existing schemas
^^^^^^^^^^^^^^^^^^^^^^^^^^


In classic CKAN, extending another schema meant mutating raw nested
dictionaries and guessing list positions (for example
``schema["title"].insert(0, strip)`` or ``schema["resources"]["url"].append(...)``).
That approach breaks when the underlying schema is not a plain navl dict or
when another plugin changed the list layout. With
:py:class:`~ckan.lib.validation.ValidationSchema`, modifications use path-based
handles that work regardless of how the schema was originally authored:

.. code-block:: python

   # Classic dict mutation (fragile, navl-only)
   schema = default_package_schema()
   schema["title"].insert(0, strip_whitespace)
   schema["author"] = [tk.get_validator("not_empty"), tk.get_validator("unicode_safe")]
   schema["resources"]["url"].append(check_https)

   # Engine-agnostic ValidationSchema modification
   schema = tk.get_schema("default_package_schema")
   schema.field("title").before(strip_whitespace, prepend=True)
   schema.field("author").require()
   schema.field("resources.*.url").after(check_https)

Role-based and conditional field rules
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Classic CKAN relied on dedicated single-purpose 4-argument validators such as
``ignore_not_sysadmin`` or ``empty_if_not_sysadmin``, or branching logic inside
schema factories. With ``ValidationSchema``, presence and nullability methods
accept predicates directly:

.. code-block:: python

   # Classic navl
   schema = {
       "internal_notes": [tk.get_validator("ignore_not_sysadmin"), "unicode_safe"],
   }

   # ValidationSchema conditional predicate
   schema.field("internal_notes").ignore(
       lambda fc: not fc.context.get("user_is_admin")
   )

Unknown-key handling (``__extras`` and ``__junk``)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Classic ``"__extras": [ignore]`` and ``"__extras": [keep_extras]`` continue to
work inside navl dicts. On ``ValidationSchema``, the unknown-key policy on the
root :py:class:`~ckan.lib.validation.ObjectNode` can be configured explicitly
with :py:meth:`~ckan.lib.validation.ValidationSchema.set_unknown`:

* ``"ignore"``: silently drop undeclared keys
* ``"keep"``: preserve undeclared keys directly in the output dictionary
* ``"forbid"``: reject any undeclared key with a validation error
* ``"collect"``: gather all undeclared keys under ``output["__extras"]``

.. note::

   What happened to ``__junk``?

   In classic navl, flattening split unknown fields into two buckets - flat
   keys went into ``__extras``, while undeclared nested structures (such as
   lists of dicts) landed in ``__junk``. Because ``ValidationSchema`` validates
   trees directly without flattening, **all** undeclared keys - including
   nested dicts and lists of dicts - are now handled uniformly by unknown
   policy and ``__junk`` is never populated (classic ``"__junk"`` entries in
   navl dicts are ignored by
   :py:class:`~ckan.lib.validation.adapter.NavlAdapter`).

   If an extension previously read complex undeclared fields from ``__junk``,
   update it to either:

   * Read them from ``__extras`` (using ``schema.set_unknown("collect")`` or
     custom ``__extras`` validators),
   * Keep them directly on the output dict with ``schema.set_unknown("keep")``,
     or
   * Declare the nested field explicitly on the schema with
     ``schema.add_field(...)``.

.. code-block:: python

   # Collect all unknown fields (including nested lists/dicts) into __extras
   schema.set_unknown("collect")
   data, errors = schema.validate(
       {"name": "pkg", "custom_items": [{"k": "v"}]}
   )
   assert data == {"name": "pkg", "__extras": {"custom_items": [{"k": "v"}]}}

   # Or keep unknown fields directly at the top level
   schema.set_unknown("keep")

   # Or forbid any undeclared field
   schema.set_unknown("forbid")

What is new in ``ValidationSchema``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Beyond simplifying existing workflows, ``ValidationSchema`` introduces features
that were not possible in classic navl:

* Direct nested objects and lists of scalars: Classic navl only supported
  nested schemas for *lists of dicts* (like ``resources``). Tree schemas
  natively represent single nested dictionaries
  (:py:class:`~ckan.lib.validation.ObjectNode`) and lists of primitive values
  (:py:class:`~ckan.lib.validation.ListNode` wrapping a
  :py:class:`~ckan.lib.validation.FieldNode`), as well as arbitrarily nested
  combinations.
* Pluggable schema libraries: Extensions can author schemas in Pydantic,
  Marshmallow, Python ``dataclasses``, or any other validation library via
  :py:class:`~ckan.lib.validation.SchemaAdapter`, while downstream plugins still
  inspect and modify individual fields using the same
  ``schema.field(...)`` API without depending on the source library.
* Centralized schema registry and variants:
  :py:class:`~ckan.plugins.interfaces.IValidationSchema` lets plugins register
  named schemas, define variants (e.g. ``"report_create:public"`` or dynamic
  variants per request), and compose field modifications in plugin order
  without monkey-patching core schema modules.
* First-class partial validation: Passing ``partial=True`` to
  :py:meth:`~ckan.lib.validation.ValidationSchema.validate` skips ``required``
  checks and default insertion for omitted fields, making ``patch`` / partial
  update endpoints straightforward without maintaining duplicate schemas.
* Safe isolation via cloning: :py:func:`~ckan.plugins.toolkit.get_schema`
  and :py:func:`~ckan.lib.validation.adapt_schema` always return an isolated
  copy of the schema tree, and :py:meth:`~ckan.lib.validation.ValidationSchema.clone`
  lets callers derive stricter or customized variants safely without mutating a
  shared schema.
* Explicit defaults and nullability: ``.optional(default=...)``,
  ``.optional(default_factory=...)``, and ``.allow_none()`` are first-class
  node properties. Calling ``.require()`` on a field with a default enforces
  presence without destroying the stored default, so toggling back to
  ``.optional()`` preserves it.
* Explicit ``on_missing`` control: ``@tree_validator`` skips missing fields
  by default and opts in per validator via ``@tree_validator(on_missing=True)``,
  eliminating ordering surprises common with navl's ``ignore_missing`` and
  ``default`` validators.


Internal architecture (for contributors)
----------------------------------------

This section gives a high-level overview of how validation works under the hood
and how it differs from CKAN's previous navl implementation.

From flatten/unflatten to direct tree traversal
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

In classic navl (:py:mod:`ckan.lib.navl.dictization_functions`), every
validation call went through four phases:

1. Flatten the nested input dict into a single dict keyed by path tuples such
   as ``("resources", 0, "url")``.
2. Expand the schema dictionary into every key combination present in the
   flattened input (``flatten_schema``, ``make_full_schema``, ``augment_data``).
3. Run each key's validator list in tuple-length order against the shared flat
   data and error dicts.
4. Unflatten both the converted data and error dicts back into nested
   dictionaries and lists.

That pipeline required allocating intermediate flat structures on every call
and made it awkward to represent single nested objects, scalar lists, or
external schema libraries.

In the new architecture (:py:mod:`ckan.lib.validation`), **flattening is gone**:

1. :py:func:`~ckan.logic.validate` compiles any schema input into a
   :py:class:`~ckan.lib.validation.ValidationSchema` via
   :py:func:`~ckan.lib.validation.adapt_schema` (or uses an existing
   ``ValidationSchema`` directly).
2. ``validate_tree()`` walks the tree of ``ObjectNode``, ``ListNode``, and
   ``FieldNode`` instances recursively against the nested input dictionary,
   constructing the validated output and nested error dictionary in one pass.

Package structure and registries
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The validation engine lives in :py:mod:`ckan.lib.validation`:

.. code-block:: text

   exc.py        -> Missing/missing, Invalid, StopOnError, DataError,
                    UnknownSchema, UnknownValidator, SchemaAdapterError
   validator.py  -> validators Registry, get_validator(), validator_args()
   nodes.py      -> FieldContext, SchemaNode/FieldNode/ObjectNode/ListNode,
                    @tree_validator, pipeline execution, legacy 4-arg proxies
   adapter.py    -> SchemaAdapter ABC, NavlAdapter, adapters Registry
   schema.py     -> ValidationSchema, FieldHandle, adapt_schema(),
                    get_schema(), schemas Registry, reset()
   __init__.py   -> Pure re-export facade

``validators``, ``adapters``, and ``schemas`` all use ``file_keeper.Registry``
with lazy collectors and are reset together by ``ckan.lib.validation.reset()``
whenever CKAN reloads configuration or plugins. Core navl exception types
(``Invalid``, ``StopOnError``, ``DataError``, ``missing``) are defined in
``ckan.lib.validation.exc`` and re-exported by
``ckan.lib.navl.dictization_functions`` for backward compatibility.

Node execution lifecycle
~~~~~~~~~~~~~~~~~~~~~~~~

Every :py:class:`~ckan.lib.validation.SchemaNode` follows the same lifecycle
during ``validate_node()``:

* Early resolution (``_resolve_early``): Evaluates ``ignored``, ``forbidden``,
  ``before_validators`` (including ``on_missing=True`` before-validators on
  absent fields), missing-field rules (``required`` ->
  ``default``/``default_factory`` -> ``core``/``after`` ``on_missing``
  validators), and the ``nullable`` short-circuit.
* ``nullable`` short-circuit: If the value is ``None`` and ``nullable``
  evaluates to ``True``, ``core_validators``, child traversal on
  ``ObjectNode``/``ListNode``, and ``after_validators`` are all skipped.
* ``core_validators`` and child traversal: Validates leaf values (or
  recursively validates child fields/items and applies ``unknown`` policy on
  containers).
* ``after_validators``: Runs post-validation checks and conversions on the
  validated value.

Legacy 4-argument compatibility layer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Rather than maintaining two separate validation engines, classic navl schemas
and 4-argument validators run directly on the tree engine through two thin
compatibility mechanisms:

* :py:class:`~ckan.lib.validation.adapter.NavlAdapter` translates classic dict
  schemas into tree. Leading ``ignore``, ``empty``, ``not_missing``,
  ``not_empty``, and ``ignore_missing`` are transformed into node flags; nested
  dicts transformed into ``ListNode(item=ObjectNode(...))``; ``__before``,
  ``__after``, and ``__extras`` hooks are adapted into corresponding validators
  or ``unknown`` policies (while legacy ``__junk`` entries are ignored because
  all undeclared structures now go through ``unknown`` / ``__extras``).
* When ``_invoke_validator()`` dispatches a 4-argument function, it wraps the
  current ``FieldContext`` in lightweight ``_FlatDataProxy`` and
  ``_FlatErrorProxy`` objects that translate flat tuple-key reads, writes,
  deletes, and error appends directly onto the live tree. 1-argument,
  2-argument, and ``@tree_validator`` functions never create these proxies.

All code paths that exist solely for 4-argument navl compatibility are marked
with ``# LEGACY(4-arg):`` comments in ``ckan/lib/validation/`` so contributors
can easily audit or retire them in a future release.


Validation engine API reference
-------------------------------

.. automodule:: ckan.lib.validation
   :members:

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
