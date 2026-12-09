# -*- coding: utf-8 -*-

from datetime import datetime, timedelta

import pytest
from freezegun import freeze_time

import ckan.logic as logic
import ckan.model as model
import ckan.lib.api_token as api_token
import ckan.tests.factories as factories
import ckan.tests.helpers as helpers
from ckan.lib.helpers import url_for


@pytest.mark.ckan_config(u"ckan.plugins", u"expire_api_token")
@pytest.mark.usefixtures(u"with_plugins")
class TestExpireApiTokenPlugin(object):
    def test_token_is_removed_on_second_use(self, app):
        user = factories.User()
        now = datetime.now()
        with freeze_time(now):
            data = helpers.call_action(
                u"api_token_create",
                context={u"model": model, u"user": user[u"name"]},
                user=user[u"name"],
                name=u"token-name",
                expires_in=20,
                unit=1,
            )

        decoded = api_token.decode(data["token"])
        id = decoded["jti"]
        assert model.ApiToken.get(id)
        url = url_for("api.action", logic_function=u"api_token_list", ver=3, user=user["id"])
        app.get(
            url, headers={u"authorization": data["token"]},
        )

        with freeze_time(now + timedelta(seconds=22)):
            app.get(
                url,
                headers={u"authorization": data["token"]},
                status=403,
            )

    @pytest.mark.parametrize("expires_in", [
        # datetime + timedelta: date value out of range
        9999999,
        # timedelta(): Python int too large to convert to C int
        99999999999999,
    ])
    def test_expiration_too_far_in_the_future(self, expires_in):
        user = factories.User()
        with pytest.raises(logic.ValidationError) as e:
            helpers.call_action(
                "api_token_create",
                context={"model": model, "user": user["name"]},
                user=user["name"],
                name="token-name",
                expires_in=expires_in,
                unit=86400,
            )
        assert "expires_in" in e.value.error_dict
        assert helpers.call_action("api_token_list", user=user["name"]) == []
