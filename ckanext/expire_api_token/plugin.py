# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Any
from ckan.types import (
    Context, FlattenDataDict, FlattenErrorDict, FlattenKey, Schema
)
from ckan.common import CKANConfig
from datetime import datetime, timedelta

import ckan.model as model
import ckan.plugins as p
import ckan.lib.api_token as api_token
from ckan.config.declaration import Declaration, Key


def default_token_lifetime() -> int:
    return p.toolkit.config.get(u"expire_api_token.default_lifetime")


def expiration_date(seconds: int) -> datetime:
    return datetime.utcnow() + timedelta(seconds=seconds)


def expiration_fits_in_a_date(key: FlattenKey, data: FlattenDataDict,
                              errors: FlattenErrorDict,
                              context: Context) -> None:
    """Ensures that the expiration date of the token can be computed.
    """
    expires_in = data.get(("expires_in",))
    unit = data.get(("unit",))
    if not isinstance(expires_in, int) or not isinstance(unit, int):
        # Already reported by the validators of each field
        return
    try:
        expiration_date(expires_in * unit)
    except OverflowError:
        errors[("expires_in",)].append(
            p.toolkit._("The expiration date is too far in the future")
        )


class ExpireApiTokenPlugin(p.SingletonPlugin):
    p.implements(p.IApiToken, inherit=True)
    p.implements(p.IConfigurer)
    p.implements(p.IConfigDeclaration)
    p.implements(p.ITemplateHelpers)

    # IConfigurer

    def update_config(self, config_: CKANConfig):
        p.toolkit.add_template_directory(config_, u"templates")

    # ITemplateHelpers

    def get_helpers(self):
        return {
            u"expire_api_token_default_token_lifetime": default_token_lifetime
        }

    # IApiToken

    def create_api_token_schema(self, schema: Schema):
        schema[u"expires_in"] = [
            p.toolkit.get_validator(u"not_empty"),
            p.toolkit.get_validator(u"is_positive_integer"),
        ]
        schema[u"unit"] = [
            p.toolkit.get_validator(u"not_empty"),
            p.toolkit.get_validator(u"is_positive_integer"),
        ]
        after = schema.setdefault("__after", [])
        assert isinstance(after, list)
        after.append(expiration_fits_in_a_date)
        return schema

    def postprocess_api_token(self, data: dict[str, Any],
                              jti: str, data_dict: dict[str, Any]):
        seconds = data_dict.get(u"expires_in", 0) * data_dict.get(u"unit", 0)
        if not seconds:
            seconds = default_token_lifetime()
        expire_at = expiration_date(seconds)
        data[u"exp"] = api_token.into_seconds(
            expire_at
        )
        token = model.ApiToken.get(jti)
        assert token
        token.set_extra(
            u"expire_api_token", {u"exp": expire_at.isoformat()}, True
        )
        return data

    # IConfigDeclaration

    def declare_config_options(self, declaration: Declaration, key: Key):
        declaration.annotate("expire_api_token plugin")
        key = key.expire_api_token.default_lifetime
        declaration.declare_int(key, 3600)

    # TODO: subscribe to signal, sent from api_token.decode and remove
    # expired tokens
