from __future__ import annotations

import json
from typing import Any

import file_keeper as fk

import ckan.model as model
import ckan.lib.navl.dictization_functions as df
import ckan.logic.validators as validators
from ckan.lib.navl.validators import unicode_safe
from ckan.lib.files import make_upload

from ckan.common import _, aslist
from ckan.types import (
    Context, DataValidator, FlattenDataDict, FlattenErrorDict, FlattenKey)


def convert_to_extras(key: FlattenKey, data: FlattenDataDict,
                      errors: FlattenErrorDict, context: Context) -> Any:

    """Convert given field into an extra field.
    """
    # Get the current extras index
    current_indexes = [k[1] for k in data.keys()
                       if len(k) > 1 and k[0] == 'extras']

    new_index = max(current_indexes) + 1 if current_indexes else 0

    data[('extras', new_index, 'key')] = key[-1]
    data[('extras', new_index, 'value')] = unicode_safe(data[key])


def convert_from_extras(key: FlattenKey, data: FlattenDataDict,
                        errors: FlattenErrorDict, context: Context) -> Any:
    """Restore field using object's extras.
    """
    def remove_from_extras(data: FlattenDataDict, key: FlattenKey):
        to_remove = []
        for data_key, _data_value in data.items():
            if (data_key[0] == 'extras'
                and data_key[1] == key):
                to_remove.append(data_key)
        for item in to_remove:
            del data[item]

    for data_key, data_value in data.items():
        if (data_key[0] == 'extras'
            and data_key[-1] == 'key'
            and data_value == key[-1]):
            data[key] = data[('extras', data_key[1], 'value')]
            break
    else:
        return
    remove_from_extras(data, data_key[1])

def extras_unicode_convert(extras: FlattenDataDict, context: Context):
    """Convert every value of the dictionary into string.
    """
    for extra in extras:
        extras[extra] = str(extras[extra])
    return extras


def free_tags_only(key: FlattenKey, data: FlattenDataDict,
                   errors: FlattenErrorDict, context: Context) -> Any:
    """Ensure that none of the tags belong to a vocabulary.
    """
    tag_number = key[1]
    if not data.get(('tags', tag_number, 'vocabulary_id')):
        return
    for k in list(data.keys()):
        if k[0] == 'tags' and k[1] == tag_number:
            del data[k]

def convert_to_tags(vocab: Any) -> DataValidator:
    """Convert list of tag names into a list of tag dictionaries
    """
    def func(key: FlattenKey, data: FlattenDataDict,
             errors: FlattenErrorDict, context: Context):
        new_tags = data.get(key)
        if not new_tags:
            return
        if isinstance(new_tags, str):
            new_tags = [new_tags]

        # get current number of tags
        n = 0
        for k in data.keys():
            if k[0] == 'tags':
                n = max(n, k[1] + 1)

        v = model.Vocabulary.get(vocab)
        if not v:
            raise df.Invalid(_('Tag vocabulary "%s" does not exist') % vocab)
        context['vocabulary'] = v

        for tag in new_tags:
            validators.tag_in_vocabulary_validator(tag, context)

        for num, tag in enumerate(new_tags):
            data[('tags', num + n, 'name')] = tag
            data[('tags', num + n, 'vocabulary_id')] = v.id
    return func

def convert_from_tags(vocab: Any) -> DataValidator:
    def func(key: FlattenKey, data: FlattenDataDict,
             errors: FlattenErrorDict, context: Context):
        v = model.Vocabulary.get(vocab)
        if not v:
            raise df.Invalid(_('Tag vocabulary "%s" does not exist') % vocab)

        tags = []
        for k in data.keys():
            if k[0] == 'tags':
                val = data[k]
                if isinstance(val, dict):
                    if val.get('vocabulary_id') == v.id:
                        name = val.get('display_name', val['name'])
                        tags.append(name)
                elif k[-1] == 'vocabulary_id' and val == v.id:
                    tag_idx = k[1]
                    name = data.get(
                        ('tags', tag_idx, 'display_name'),
                        data[('tags', tag_idx, 'name')],
                    )
                    tags.append(name)
        data[key] = tags
    return func


def convert_user_name_or_id_to_id(user_name_or_id: Any,
                                  context: Context) -> Any:
    '''Return the user id for the given user name or id.

    The point of this function is to convert user names to ids. If you have
    something that may be a user name or a user id you can pass it into this
    function and get the user id out either way.

    Also validates that a user with the given name or id exists.

    :returns: the id of the user with the given user name or id
    :rtype: string
    :raises: ckan.lib.navl.dictization_functions.Invalid if no user can be
        found with the given id or user name

    '''
    session = context['session']
    result = session.query(model.User).filter_by(id=user_name_or_id).first()
    if not result:
        result = session.query(model.User).filter_by(
                name=user_name_or_id).first()
    if not result:
        raise df.Invalid('%s: %s' % (_('Not found'), _('User')))
    return result.id


def convert_package_name_or_id_to_id(package_name_or_id: Any,
                                     context: Context) -> Any:
    '''Return the package id for the given package name or id.

    The point of this function is to convert package names to ids. If you have
    something that may be a package name or id you can pass it into this
    function and get the id out either way.

    Also validates that a package with the given name or id exists.

    :returns: the id of the package with the given name or id
    :rtype: string
    :raises: ckan.lib.navl.dictization_functions.Invalid if there is no
        package with the given name or id

    '''
    session = context['session']
    result = session.query(model.Package).filter_by(
            id=package_name_or_id).first()
    if not result:
        result = session.query(model.Package).filter_by(
                name=package_name_or_id).first()
    if not result:
        raise df.Invalid('%s: %s' % (_('Not found'), _('Dataset')))
    return result.id


def convert_group_name_or_id_to_id(group_name_or_id: Any,
                                   context: Context) -> Any:
    '''Return the group id for the given group name or id.

    The point of this function is to convert group names to ids. If you have
    something that may be a group name or id you can pass it into this
    function and get the id out either way.

    Also validates that a group with the given name or id exists.

    :returns: the id of the group with the given name or id
    :rtype: string
    :raises: ckan.lib.navl.dictization_functions.Invalid if there is no
        group with the given name or id

    '''
    session = context['session']
    result = session.query(model.Group).filter_by(
            id=group_name_or_id).first()
    if not result:
        result = session.query(model.Group).filter_by(
                name=group_name_or_id).first()
    if not result:
        raise df.Invalid('%s: %s' % (_('Not found'), _('Group')))
    return result.id


def convert_to_json_if_string(value: Any, context: Context) -> Any:
    """Parse string value as a JSON object.
    """
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            raise df.Invalid(_('Could not parse as valid JSON'))
    else:
        return value


def as_list(value: Any):
    """Convert whitespace separated string into a list of strings.
    """
    return aslist(value)


def convert_to_list_if_string(value: Any) -> Any:
    """Transform string into one-item list
    """
    if isinstance(value, str):
        return [value]
    else:
        return value

def json_or_string(value: Any) -> Any:
    """
    parse string values as json, return string if that fails
    """
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value

def json_list_or_string(value: Any) -> Any:
    """
    parse string values as json or comma-separated lists, return
    string as a one-element list if that fails
    """
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
        return value.split(',')
    return value


def remove_whitespace(value: Any, context: Context) -> Any:
    """Trim whitespaces from the value.
    """
    if isinstance(value, str):
        return value.strip()
    return value


def parse_filesize(value: str | int):
    """Convert human-readable filesize into an integer.

    Example:
    >>> assert parse_filesize("10GiB") == 10_737_418_240
    >>> assert parse_filesize("10b") == 10
    >>> assert parse_filesize("1") == 1
    >>> assert parse_filesize("1.5 KB") == 1500
    """
    if isinstance(value, int):
        return value

    try:
        return fk.parse_filesize(value)
    except ValueError as err:
        msg = f"Wrong filesize string: {value}"
        raise df.Invalid(msg) from err


def cascade_storage_access(value: Any) -> dict[str, set[str]]:
    """Parse cascade rules for files."""
    if isinstance(value, str):
        value = value.split()

    if isinstance(value, list):
        cascade: dict[str, set[str]] = {}
        for item in value:
            type, *rest = item.split(":", 1)
            cascade.setdefault(type, set()).update(rest)
        value = cascade

    if not isinstance(value, dict):
        msg = f"Wrong cascade rules: {value}"
        raise df.Invalid(msg)

    if "user" in value and not value["user"]:
        msg = (
            "Cascade access to files owned by user requires specific storage,"
            + " e.g. `user:storage_name` instead of `user`"
        )
        raise df.Invalid(msg)

    return value


def into_upload(
    key: FlattenKey,
    data: FlattenDataDict,
    errors: FlattenErrorDict,
    context: Context,
):
    """Convert value into :py:class:`ckan.lib.files.Upload` object."""
    try:
        data[key] = make_upload(data[key])

    except TypeError as err:
        msg = f"Unsupported source type: {err}"
        errors[key].append(msg)
        raise df.StopOnError from err

    except ValueError as err:
        msg = f"Wrong file: {err}"
        errors[key].append(msg)
        raise df.StopOnError from err
