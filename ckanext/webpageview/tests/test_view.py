# encoding: utf-8

import pytest
from bs4 import BeautifulSoup
from ckan.lib.helpers import url_for

from ckan.tests import factories


@pytest.mark.ckan_config("ckan.plugins", "webpage_view")
@pytest.mark.usefixtures("non_clean_db", "with_plugins")
class TestWebPageView(object):

    @pytest.mark.ckan_config("ckan.views.default_views", "")
    def test_view_shown_on_resource_page(self, app):

        dataset = factories.Dataset()

        resource = factories.Resource(
            package_id=dataset["id"], url="http://some.website.html"
        )

        resource_view = factories.ResourceView(
            resource_id=resource["id"],
            view_type="webpage_view",
            page_url="http://some.other.website.html",
        )

        url = url_for(
            "{}_resource.read".format(dataset["type"]),
            id=dataset["name"], resource_id=resource["id"]
        )

        response = app.get(url)

        assert resource_view["page_url"] in response

    @pytest.mark.ckan_config("ckan.views.default_views", "")
    @pytest.mark.parametrize("page_url", [
        "http://some.other.website.html",
        "javascript:alert(document.domain)",
        "",
    ])
    def test_iframe_is_sandboxed(self, app, page_url, create_with_upload):

        dataset = factories.Dataset()
        resource = create_with_upload(
            "<script>alert(document.domain)</script>", "page.html",
            package_id=dataset["id"],
        )
        factories.ResourceView(
            resource_id=resource["id"],
            view_type="webpage_view",
            page_url=page_url,
        )

        response = app.get(url_for(
            "dataset_resource.read",
            id=dataset["name"], resource_id=resource["id"]
        ))

        iframe = BeautifulSoup(response.body, "html.parser").select_one(
            "iframe[aria-label='Webpage view']")
        assert iframe["src"] == (page_url or resource["url"])
        sandbox = iframe["sandbox"]
        assert "allow-same-origin" not in sandbox
        assert "allow-top-navigation" not in sandbox
