# encoding: utf-8
from __future__ import annotations

from typing import Any
from urllib.parse import urlencode, unquote
from html import escape

from flask import Blueprint


from ckan.common import json
from ckan.lib.helpers import decode_view_request_filters
from ckan.plugins.toolkit import (
    get_action,
    h,
    NotAuthorized,
    ObjectNotFound,
    request,
)
import re

ESTIMATION_THRESHOLD = 100000

datatablesview = Blueprint(u'datatablesview', __name__)

def get_user_filters() -> dict[str, Any]:
    '''
    Bypasses standard CKAN helpers to support DataStore comparison operators.
    Correctly handles JSON values and avoids splitting on colons inside JSON.
    '''
    filter_string = request.form.get('filters') or request.args.get('filters')

    user_filters = {}
    if not filter_string:
        return user_filters

    for k_v in filter_string.split(u'|'):
        k, _sep, v = k_v.partition(u':')
        field = unquote(str(k))
        val = unquote(str(v))

        if val.startswith('{') and val.endswith('}'):
            try:
                user_filters[field] = json.loads(val)
                continue
            except (ValueError, TypeError):
                pass

        user_filters.setdefault(field, []).append(val)

    return user_filters


def merge_filters(view_filters: dict[str, Any],
                  user_filters: dict[str, Any] | None) -> dict[str, Any]:
    u'''
    view filters are built as part of the view, user filters
    are selected by the user interacting with the view.

    This implementation allows user filters to tighten existing view filters
    by merging comparison dictionaries (gt, lt, etc.) or appending to filter lists.

    >>> # Example 1: Standard CKAN list merging
    >>> merge_filters({u'Department': [u'BTDT']}, {u'CASE_STATUS': [u'Open']})
    {u'Department': [u'BTDT'], u'CASE_STATUS': [u'Open']}

    >>> # Example 2: Merging range operators (tightening a view)
    >>> merge_filters({u'_id': {u'gt': 0}}, {u'_id': {u'lt': 100}})
    {u'_id': {u'gt': 0, u'lt': 100}}
    '''

    filters = dict(view_filters)
    if not user_filters:
        return filters

    for field, user_val in user_filters.items():
        if field not in filters:
            filters[field] = user_val
            continue

        view_val = filters[field]

        if isinstance(view_val, dict) and isinstance(user_val, dict):
            merged_dict = dict(view_val)
            merged_dict.update(user_val)
            filters[field] = merged_dict
        elif isinstance(user_val, dict) and isinstance(view_val, list):
            filters[field] = user_val
        elif isinstance(view_val, list) and isinstance(user_val, list):
            for item in user_val:
                if item not in view_val:
                    view_val.append(item)
        else:
            if not isinstance(user_val, list) and not isinstance(user_val, dict):
                filters[field] = [user_val]
            else:
                filters[field] = user_val

    return filters


def ajax(resource_view_id: str):
    resource_view = get_action(u'resource_view_show')(
        {}, {u'id': resource_view_id}
    )

    draw = int(request.form[u'draw'])
    search_text = str(request.form[u'search[value]'])
    offset = int(request.form[u'start'])
    limit = int(request.form[u'length'])
    view_filters = resource_view.get(u'filters', {})
    user_filters = get_user_filters()
    filters = merge_filters(view_filters, user_filters)

    datastore_search = get_action(u'datastore_search')
    try:
        unfiltered_response = datastore_search(
            {}, {
                "resource_id": resource_view[u'resource_id'],
                "limit": 0,
                "filters": view_filters,
                "total_estimation_threshold": ESTIMATION_THRESHOLD,
            }
        )
    except ObjectNotFound:
        return json.dumps({'error': 'Object not found'}), 404
    except NotAuthorized:
        return json.dumps({'error': 'Not Authorized'}), 403

    cols = [f[u'id'] for f in unfiltered_response[u'fields']]
    if u'show_fields' in resource_view:
        cols = [c for c in cols if c in resource_view[u'show_fields']]

    sort_list = []
    i = 0
    while True:
        if u'order[%d][column]' % i not in request.form:
            break
        sort_by_num = int(request.form[u'order[%d][column]' % i])
        sort_order = (
            u'desc' if request.form[u'order[%d][dir]' %
                                    i] == u'desc' else u'asc'
        )
        sort_list.append(cols[sort_by_num] + u' ' + sort_order)
        i += 1

    colsearch_dict = {}
    i = 0
    while True:
        if u'columns[%d][search][value]' % i not in request.form:
            break
        v = str(request.form[u'columns[%d][search][value]' % i])
        if v:
            k = str(request.form[u'columns[%d][name]' % i])
            # replace non-alphanumeric characters with FTS wildcard (_)
            v = re.sub(r'[^\w\-]+', '_', v, flags=re.UNICODE)
            # append ':*' so we can do partial FTS searches
            colsearch_dict[k] = v + u':*'
        i += 1

    if colsearch_dict:
        search_text = json.dumps(colsearch_dict)
    else:
        search_text = re.sub(r'[^0-9a-zA-Z\-]+', '_',
                             search_text) + u':*' if search_text else u''

    try:
        response = datastore_search(
            {}, {
                "q": search_text,
                "resource_id": resource_view[u'resource_id'],
                'plain': False,
                'language': u'simple',
                "offset": offset,
                "limit": limit,
                "sort": u', '.join(sort_list),
                "filters": filters,
                "total_estimation_threshold": ESTIMATION_THRESHOLD,
            }
        )
    except Exception:
        query_error = u'Invalid search query... ' + search_text
        dtdata = {u'error': query_error}
        status = 400
    else:
        data = []
        null_label = h.datatablesview_null_label()
        for row in response[u'records']:
            record = {colname: escape(str(null_label if row.get(colname, u'')
                                          is None else row.get(colname, u'')))
                      for colname in cols}
            # the DT_RowId is used in DT to set an element id for each record
            record['DT_RowId'] = 'row' + str(row.get(u'_id', u''))
            data.append(record)

        dtdata = {
            'draw': draw,
            'recordsTotal': unfiltered_response.get('total', 0),
            'recordsFiltered': response.get('total', 0),
            'data': data,
            'total_was_estimated': unfiltered_response.get(
                'total_was_estimated', False),
        }
        status = 200

    # return the response as JSON with status
    return json.dumps(dtdata), status


def filtered_download(resource_view_id: str):
    params = json.loads(request.form[u'params'])
    resource_view = get_action(u'resource_view_show'
                               )({}, {
                                   u'id': resource_view_id
                               })

    search_text = str(params[u'search'][u'value'])
    view_filters = resource_view.get(u'filters', {})
    user_filters = get_user_filters()
    filters = merge_filters(view_filters, user_filters)

    datastore_search = get_action(u'datastore_search')
    unfiltered_response = datastore_search(
        {}, {
            u"resource_id": resource_view[u'resource_id'],
            u"limit": 0,
            u"filters": view_filters,
        }
    )

    cols = [f[u'id'] for f in unfiltered_response[u'fields']]
    if u'show_fields' in resource_view:
        cols = [c for c in cols if c in resource_view[u'show_fields']]

    sort_list = []
    for order in params[u'order']:
        sort_by_num = int(order[u'column'])
        sort_order = (u'desc' if order[u'dir'] == u'desc' else u'asc')
        sort_list.append(cols[sort_by_num] + u' ' + sort_order)

    cols = [c for (c, v) in zip(cols, params[u'visible']) if v]

    colsearch_dict = {}
    columns = params[u'columns']
    for column in columns:
        if column[u'search'][u'value']:
            v = column[u'search'][u'value']
            if v:
                k = column[u'name']
                # replace non-alphanumeric characters with FTS wildcard (_)
                v = re.sub(r'[^\w\-]+', '_', v, flags=re.UNICODE)
                # append ':*' so we can do partial FTS searches
                colsearch_dict[k] = v + u':*'

    if colsearch_dict:
        search_text = json.dumps(colsearch_dict)
    else:
        search_text = re.sub(r'[^0-9a-zA-Z\-]+', '_',
                             search_text) + u':*' if search_text else ''

    return h.redirect_to(
        h.url_for(
            u'datastore.dump',
            resource_id=resource_view[u'resource_id']) + u'?' + urlencode(
            {
                u'q': search_text,
                u'plain': False,
                u'language': u'simple',
                u'sort': u','.join(sort_list),
                u'filters': json.dumps(filters),
                u'format': request.form[u'format'],
                u'fields': u','.join(cols),
            }))


datatablesview.add_url_rule(
    u'/datatables/ajax/<resource_view_id>', view_func=ajax, methods=[u'POST']
)

datatablesview.add_url_rule(
    u'/datatables/filtered-download/<resource_view_id>',
    view_func=filtered_download, methods=[u'POST']
)
