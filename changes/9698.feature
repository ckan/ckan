Add extensible tree-based validation schemas via the new
:py:class:`~ckan.plugins.interfaces.IValidationSchema` plugin interface and
``ckan.lib.validation`` module (see :doc:`/extensions/validators`).

* Extensions can register named schemas and variants, modify any registered
  schema through a fluent, engine-agnostic
  :py:class:`~ckan.lib.validation.ValidationSchema` API, and plug in custom
  :py:class:`~ckan.lib.validation.SchemaAdapter` implementations (such as
  Pydantic or Marshmallow) without adding core dependencies.
* Actions and plugins can resolve registered schemas with
  :py:func:`~ckan.plugins.toolkit.get_schema`, write tree-aware validators with
  :py:func:`~ckan.lib.validation.tree_validator` and
  :py:class:`~ckan.lib.validation.FieldContext`, and use direct object nesting,
  typed scalar lists, conditional presence rules, and ``partial=True``
  validation.
* Classic ``navl_validate`` schemas and 1-, 2-, and 4-argument validators
  remain backwards-compatible through the built-in ``navl`` adapter.
