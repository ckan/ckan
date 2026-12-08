# encoding: utf-8

from time import sleep

import pytest
import sqlalchemy as sa

import ckan.tests.factories as factories
import ckan.tests.helpers as helpers
from ckan.plugins.toolkit import ValidationError, NotAuthorized, job_from_id
from ckanext.datastore.tests.helpers import when_was_last_analyze
import ckanext.datastore.backend.postgres as db


def _search(resource_id):
    return helpers.call_action(u"datastore_search", resource_id=resource_id)


@pytest.mark.ckan_config("ckan.plugins", "datastore")
@pytest.mark.usefixtures("clean_datastore", "with_plugins", "with_request_context")
class TestCollectUpsertErrors:
    @pytest.fixture
    def resource_id(self):
        resource = factories.Resource(url_type="datastore")
        helpers.call_action(
            "datastore_create", resource_id=resource["id"],
            primary_key="key",
            fields=[
                {"id": "key", "type": "text"},
                {"id": "value", "type": "integer"},
                {"id": "other", "type": "integer"},
            ],
            records=[{"key": "original", "value": 1}],
        )
        return resource["id"]

    def test_insert_collects_errors_and_rolls_back(self, resource_id):
        with pytest.raises(ValidationError) as exc:
            helpers.call_action(
                "datastore_upsert", resource_id=resource_id,
                method="insert", collect_errors=True,
                records=[
                    {"key": "good", "value": 10},
                    {"key": "bad1", "value": "wrong1"},
                    {"key": "bad2", "value": "wrong2"},
                ],
            )
        assert exc.value.error_dict["records"] == {
            1: ['invalid input syntax for type integer: "wrong1"'],
            2: ['invalid input syntax for type integer: "wrong2"'],
        }
        assert exc.value.error_summary == {
            "Records": 'invalid input syntax for type integer: "wrong1"'
        }
        assert [r["key"] for r in _search(resource_id)["records"]] == ["original"]

    def test_collects_and_sorts_errors_across_batches(self, resource_id):
        with pytest.raises(ValidationError) as exc:
            helpers.call_action(
                "datastore_upsert", resource_id=resource_id,
                collect_errors=True, include_records=True,
                records=[
                    {"key": "original", "value": "bad0"},
                    {"key": "new", "other": 5},
                    {"key": "another", "other": "bad2"},
                    {"key": "four", "value": "bad3"},
                ],
            )
        assert exc.value.error_dict["records"] == {
            0: ['invalid input syntax for type integer: "bad0"'],
            2: ['invalid input syntax for type integer: "bad2"'],
            3: ['invalid input syntax for type integer: "bad3"'],
        }
        assert [r["key"] for r in _search(resource_id)["records"]] == ["original"]

    def test_update_missing_records(self, resource_id):
        with pytest.raises(ValidationError) as exc:
            helpers.call_action(
                "datastore_upsert", resource_id=resource_id,
                method="update", collect_errors=True,
                records=[
                    {"key": "original", "value": 100},
                    {"key": "missing", "value": 2},
                    {"key": "absent", "value": 3},
                ],
            )
        assert exc.value.error_dict["records"] == {
            1: ["No matching record found for update"],
            2: ["No matching record found for update"],
        }
        assert _search(resource_id)["records"][0]["value"] == 1

    def test_rolls_back_successful_batch_before_failed_batch(self, resource_id):
        with pytest.raises(ValidationError) as exc:
            helpers.call_action(
                "datastore_upsert", resource_id=resource_id,
                collect_errors=True,
                records=[
                    {"key": "original", "value": 100},
                    {"key": "bad", "other": "invalid"},
                ],
            )
        assert exc.value.error_dict["records"] == {
            1: ['invalid input syntax for type integer: "invalid"'],
        }
        assert _search(resource_id)["records"][0]["value"] == 1

    def test_default_keeps_first_error_response(self, resource_id):
        with pytest.raises(ValidationError) as exc:
            helpers.call_action(
                "datastore_upsert", resource_id=resource_id,
                method="insert",
                records=[{"key": "a", "value": "bad"},
                         {"key": "b", "value": "also bad"}],
            )
        assert exc.value.error_dict == {
            "records": ['invalid input syntax for type integer: "bad"'],
            "records_row": 0,
        }

    def test_success_and_dry_run(self, resource_id):
        result = helpers.call_action(
            "datastore_upsert", resource_id=resource_id,
            method="insert", collect_errors=True, dry_run=True,
            include_records=True, records=[{"key": "new", "value": 10}],
        )
        assert result["records"][0]["key"] == "new"
        assert [r["key"] for r in _search(resource_id)["records"]] == ["original"]

    def test_false_flag_keeps_first_error_response(self, resource_id):
        with pytest.raises(ValidationError) as exc:
            helpers.call_action(
                "datastore_upsert", resource_id=resource_id,
                method="insert", collect_errors="false",
                records=[{"key": "a", "value": "bad"}],
            )
        assert exc.value.error_dict["records_row"] == 0
        assert exc.value.error_dict["records"] == [
            'invalid input syntax for type integer: "bad"'
        ]


@pytest.mark.ckan_config("ckan.plugins", "datastore")
@pytest.mark.usefixtures("clean_datastore", "with_plugins")
def test_collect_errors_action_api(app):
    with app.flask_app.test_request_context():
        sysadmin = factories.SysadminWithToken()
        resource = factories.Resource(url_type="datastore")
        helpers.call_action(
            "datastore_create", resource_id=resource["id"],
            fields=[{"id": "value", "type": "integer"}],
        )
    response = app.post(
        "/api/3/action/datastore_upsert",
        headers={"Authorization": sysadmin["token"]},
        json={
            "resource_id": resource["id"],
            "method": "insert", "collect_errors": True,
            "records": [{"value": "bad1"}, {"value": "bad2"}],
        },
    )
    assert response.status_code == 409, response.get_data(as_text=True)
    assert response.json["success"] is False
    assert response.json["error"]["records"] == {
        "0": ['invalid input syntax for type integer: "bad1"'],
        "1": ['invalid input syntax for type integer: "bad2"'],
    }


@pytest.mark.ckan_config("ckan.plugins", "datastore")
@pytest.mark.usefixtures("clean_datastore", "with_plugins", "with_request_context")
class TestDatastoreUpsert(object):
    # Test action 'datastore_upsert' with 'method': 'upsert'

    def test_upsert_requires_auth(self):
        resource = factories.Resource(url_type=u"datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
            ],
            "records": [],
        }
        helpers.call_action("datastore_create", **data)

        data = {"resource_id": resource["id"]}
        with pytest.raises(NotAuthorized) as context:
            helpers.call_action(
                "datastore_upsert",
                context={"user": "", "ignore_auth": False},
                **data
            )
        assert (
            u"Action datastore_upsert requires an authenticated user"
            in str(context.value)
        )

    def test_upsert_empty_fails(self):
        resource = factories.Resource(url_type=u"datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
            ],
            "records": [],
        }
        helpers.call_action("datastore_create", **data)

        data = {}  # empty
        with pytest.raises(ValidationError) as context:
            helpers.call_action("datastore_upsert", **data)
        assert u"'Missing value'" in str(context.value)

    def test_basic_as_update(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [{"id": "1", "book": u"El Niño", "author": "Torres"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [
                {"id": "1", "book": u"The boy", "author": u"F Torres"}
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        assert search_result["records"][0]["book"] == "The boy"
        assert search_result["records"][0]["author"] == "F Torres"

    def test_basic_as_insert(self):
        resource = factories.Resource(url_type='datastore')
        data = {
            "resource_id": resource["id"],
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [{"id": "1", "book": u"El Niño", "author": "Torres"}],
        }
        helpers.call_action("datastore_create", **data)

        res = helpers.call_action("resource_show", id=resource["id"])
        last_modified_1 = res['last_modified']

        data = {
            "resource_id": resource["id"],
            "method": "upsert",
            "records": [
                {"id": "2", "book": u"The boy", "author": u"F Torres"}
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 2
        assert search_result["records"][0]["book"] == u"El Niño"
        assert search_result["records"][1]["book"] == u"The boy"

        # job scheduled to update last_modified
        res = helpers.call_action("resource_show", id=resource["id"])
        assert res["last_modified"] == last_modified_1
        job = job_from_id(f"{resource['id']}_datastore-patch-last_modified")
        assert job

        job.perform()
        res = helpers.call_action("resource_show", id=resource["id"])
        assert res["last_modified"] != last_modified_1

    def test_upsert_only_one_field(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [{"id": "1", "book": u"El Niño", "author": "Torres"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [
                {"id": "1", "book": u"The boy"}
            ],  # not changing the author
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        assert search_result["records"][0]["book"] == "The boy"
        assert search_result["records"][0]["author"] == "Torres"

        # no job for read-only tables
        with pytest.raises(KeyError):
            job_from_id(
                f"{resource['id']}_datastore-patch-last_modified")

    def test_field_types(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": u"b\xfck",
            "fields": [
                {"id": u"b\xfck", "type": "text"},
                {"id": "author", "type": "text"},
                {"id": "nested", "type": "json"},
                {"id": "characters", "type": "text[]"},
                {"id": "published"},
            ],
            "records": [
                {
                    u"b\xfck": "annakarenina",
                    "author": "tolstoy",
                    "published": "2005-03-01",
                    "nested": ["b", {"moo": "moo"}],
                },
                {
                    u"b\xfck": "warandpeace",
                    "author": "tolstoy",
                    "nested": {"a": "b"},
                },
                {
                    "author": "adams",
                    "characters": ["Arthur", "Marvin"],
                    "nested": {"foo": "bar"},
                    u"b\xfck": u"guide to the galaxy",
                },
            ],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "method": "upsert",
            "records": [
                {
                    "author": "adams",
                    "characters": ["Bob", "Marvin"],
                    "nested": {"baz": 3},
                    u"b\xfck": u"guide to the galaxy",
                }
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 3
        assert search_result["records"][2]["author"] == "adams"
        assert search_result["records"][2]["characters"] == ["Bob", "Marvin"]
        assert search_result["records"][2]["nested"] == {"baz": 3}

    @pytest.mark.ckan_config("ckan.datastore.ms_in_timestamp", True)
    def test_field_timestamp(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": u"b\xfck",
            "fields": [
                {"id": u"b\xfck", "type": "text"},
                {"id": "author", "type": "text"},
                {"id": "nested", "type": "json"},
                {"id": "published"},
            ],
            "records": [
                {
                    u"b\xfck": "annakarenina",
                    "author": "tolstoy",
                    "published": "2005-03-01",
                    "nested": ["b", {"moo": "moo"}],
                },
            ],
        }
        helpers.call_action("datastore_create", **data)

        search_result = _search(resource["id"])
        assert (
            search_result["records"][0]["published"] == u"2005-03-01T00:00:00.000"
        )  # i.e. stored in db as datetime

    @pytest.mark.ckan_config("ckan.datastore.ms_in_timestamp", False)
    def test_field_timestamp_without_ms(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": u"b\xfck",
            "fields": [
                {"id": u"b\xfck", "type": "text"},
                {"id": "author", "type": "text"},
                {"id": "nested", "type": "json"},
                {"id": "published"},
            ],
            "records": [
                {
                    u"b\xfck": "annakarenina",
                    "author": "tolstoy",
                    "published": "2005-03-01",
                    "nested": ["b", {"moo": "moo"}],
                },
            ],
        }
        helpers.call_action("datastore_create", **data)

        search_result = _search(resource["id"])
        assert (
            search_result["records"][0]["published"] == u"2005-03-01T00:00:00"
        )  # i.e. stored in db as datetime

    def test_percent(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "bo%ok", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [{"id": "1%", "bo%ok": u"El Niño", "author": "Torres"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [
                {"id": "1%", "bo%ok": u"The % boy", "author": u"F Torres"},
                {"id": "2%", "bo%ok": u"Gu%ide", "author": u"Adams"},
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 2
        assert search_result["records"][0]["bo%ok"] == "The % boy"
        assert search_result["records"][1]["bo%ok"] == "Gu%ide"

    def test_missing_key(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [{"id": "1", "book": "guide", "author": "adams"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [{"book": u"El Niño", "author": "Torres"}],  # no key
        }
        with pytest.raises(ValidationError) as context:
            helpers.call_action("datastore_upsert", **data)
        assert u'fields "id" are missing' in str(context.value)

    def test_non_existing_field(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": u"id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "method": "upsert",
            "records": [{"id": "1", "dummy": "tolkien"}],  # key not known
        }

        with pytest.raises(ValidationError) as context:
            helpers.call_action("datastore_upsert", **data)
        assert u'fields "dummy" do not exist' in str(context.value)

    def test_upsert_works_with_empty_list_in_json_field(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "nested", "type": "json"},
            ],
            "records": [{"id": "1", "nested": {"foo": "bar"}}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [{"id": "1", "nested": []}],  # empty list
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        assert search_result["records"][0]["nested"] == []

    def test_delete_field_value(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [{"id": "1", "book": u"El Niño", "author": "Torres"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [{"id": "1", "book": None}],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        assert search_result["records"][0]["book"] is None
        assert search_result["records"][0]["author"] == "Torres"

    def test_upsert_doesnt_crash_with_json_field(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "json"},
                {"id": "author", "type": "text"},
            ],
        }
        helpers.call_action("datastore_create", **data)
        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "insert",
            "records": [
                {
                    "id": "1",
                    "book": {"code": "A", "title": u"ñ"},
                    "author": "tolstoy",
                }
            ],
        }
        helpers.call_action("datastore_upsert", **data)

    def test_upsert_doesnt_crash_with_json_field_with_string_value(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "json"},
                {"id": "author", "type": "text"},
            ],
        }
        helpers.call_action("datastore_create", **data)
        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "insert",
            "records": [{"id": "1", "book": u"ñ", "author": "tolstoy"}],
        }
        helpers.call_action("datastore_upsert", **data)

    def test_dry_run(self):
        ds = factories.Dataset()
        table = helpers.call_action(
            u"datastore_create",
            resource={u"package_id": ds["id"]},
            fields=[{u"id": u"spam", u"type": u"text"}],
            primary_key=u"spam",
        )
        helpers.call_action(
            u"datastore_upsert",
            resource_id=table["resource_id"],
            records=[{u"spam": u"SPAM"}, {u"spam": u"EGGS"}],
            dry_run=True,
        )
        result = helpers.call_action(
            u"datastore_search", resource_id=table["resource_id"]
        )
        assert result["records"] == []

    def test_dry_run_type_error(self):
        ds = factories.Dataset()
        table = helpers.call_action(
            u"datastore_create",
            resource={u"package_id": ds["id"]},
            fields=[{u"id": u"spam", u"type": u"numeric"}],
            primary_key=u"spam",
        )
        with pytest.raises(ValidationError) as exc:
            helpers.call_action(
                "datastore_upsert",
                resource_id=table["resource_id"],
                records=[{"spam": 42}, {"spam": "SPAM"}, {"spam": 0}],
                dry_run=True,
            )
        assert exc.value.error_dict == {
            "records": ['invalid input syntax for type numeric: "SPAM"'],
            "records_row": 1,
        }

    def test_dry_run_trigger_error(self):
        ds = factories.Dataset()
        helpers.call_action(
            u"datastore_function_create",
            name=u"spamexception_trigger",
            rettype=u"trigger",
            definition=u"""
                BEGIN
                IF NEW.spam != 'spam' THEN
                    RAISE EXCEPTION '"%"? Yeeeeccch!', NEW.spam;
                END IF;
                RETURN NEW;
                END;""",
        )
        table = helpers.call_action(
            u"datastore_create",
            resource={u"package_id": ds["id"]},
            fields=[{u"id": u"spam", u"type": u"text"}],
            primary_key=u"spam",
            triggers=[{u"function": u"spamexception_trigger"}],
        )
        with pytest.raises(ValidationError) as exc:
            helpers.call_action(
                "datastore_upsert",
                resource_id=table["resource_id"],
                records=[{"spam": "spam"}, {"spam": "EGGS"}, {"spam": "spam"}],
                dry_run=True,
            )
        assert exc.value.error_dict == {
            "records": ['"EGGS"? Yeeeeccch!'],
            "records_row": 1,
        }

    def test_calculate_record_count_is_false(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "fields": [
                {"id": "name", "type": "text"},
                {"id": "age", "type": "text"},
            ],
        }
        helpers.call_action("datastore_create", **data)
        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "insert",
            "records": [
                {"name": "Sunita", "age": "51"},
                {"name": "Bowan", "age": "68"},
            ],
        }
        helpers.call_action("datastore_upsert", **data)
        last_analyze = when_was_last_analyze(resource["id"])
        assert last_analyze is None

    def test_calculate_record_count(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "fields": [
                {"id": "name", "type": "text"},
                {"id": "age", "type": "text"},
            ],
        }
        helpers.call_action("datastore_create", **data)
        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "insert",
            "records": [
                {"name": "Sunita", "age": "51"},
                {"name": "Bowan", "age": "68"},
            ],
            "calculate_record_count": True,
        }
        helpers.call_action("datastore_upsert", **data)
        def has_la():
            return when_was_last_analyze(resource["id"]) is not None
        # retry because analyze is sometimes delayed
        assert has_la() or sleep(.5) or has_la()

    def test_no_pk_update(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "fields": [
                {"id": "book", "type": "text"},
            ],
            "records": [{"book": u"El Niño"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [
                {"_id": "1", "book": u"The boy"}
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        assert search_result["records"][0]["book"] == "The boy"

    def test_id_instead_of_pk_update(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "pk",
            "fields": [
                {"id": "pk", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [{"pk": "1000", "book": u"El Niño", "author": "Torres"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [
                {"_id": "1", "book": u"The boy", "author": u"F Torres"}
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        assert search_result["records"][0]["pk"] == "1000"
        assert search_result["records"][0]["book"] == "The boy"
        assert search_result["records"][0]["author"] == "F Torres"

    def test_empty_string_instead_of_null(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "pk",
            "fields": [
                {"id": "pk", "type": "text"},
                {"id": "n", "type": "int"},
                {"id": "d", "type": "date"},
            ],
            "records": [{"pk": "1000", "n": "5", "d": "2020-02-02"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [
                {"pk": "1000", "n": "", "d": ""}
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        rec = search_result["records"][0]
        assert rec == {'_id': 1, 'pk': '1000', 'n': None, 'd': None}

    @pytest.mark.ckan_config("ckan.plugins", "datastore")
    @pytest.mark.usefixtures("clean_datastore", "with_plugins")
    def test_upsert_does_not_include_records_by_default(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "movie", "type": "text"},
                {"id": "directors", "type": "text"},
            ],
            "force": True,
            "records": [{"id": "1", "movie": "Cats", "director": "Tom Hooper"}]
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [
                {"id": "1", "movie": "Cats the Musical", "director": "Tom Hooper"}
            ]
        }
        result = helpers.call_action("datastore_upsert", **data)
        assert 'records' not in result

    @pytest.mark.ckan_config("ckan.plugins", "datastore")
    @pytest.mark.usefixtures("clean_datastore", "with_plugins")
    def test_upsert_include_records_return(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "movie", "type": "text"},
                {"id": "directors", "type": "text"},
                {"id": "metadata", "type": "json"},
            ],
            "force": True,
            "records": [{
                "id": "1",
                "movie": "Cats",
                "director": "Tom Hooper",
                "metadata": {"initial": True},
            }]
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [
                {
                    "id": "1",
                    "movie": "Cats the Musical",
                    "director": "Tom Hooper",
                    "metadata": {"updated": True},
                }
            ],
            "include_records": True
        }
        result = helpers.call_action("datastore_upsert", **data)
        assert 'records' in result
        for r in result['records']:
            assert '_id' in r
            assert r['metadata'] == {"updated": True}

    @pytest.mark.ckan_config("ckan.plugins", "datastore")
    @pytest.mark.usefixtures("clean_datastore", "with_plugins")
    def test_upsert_duplicate_keys_error(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "movie", "type": "text"},
                {"id": "directors", "type": "text"},
            ],
            "force": True,
            "records": [{"id": "1", "movie": "Cats", "director": "Tom Hooper"}]
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "upsert",
            "records": [
                {"id": "1", "movie": "Cats the Musical", "director": "Tom Hooper"},
                {"id": "1", "movie": "Cats: The Making Of", "director": "Tom Hooper"}
            ],
            "include_records": True
        }
        with pytest.raises(ValidationError, match="second time"):
            helpers.call_action("datastore_upsert", **data)


@pytest.mark.ckan_config("ckan.plugins", "datastore")
@pytest.mark.usefixtures("clean_datastore", "with_plugins", "with_request_context")
class TestDatastoreInsert(object):
    # Test action 'datastore_upsert' with 'method': 'insert'

    def test_basic_insert(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "insert",
            "records": [{"id": "1", "book": u"El Niño", "author": "Torres"}],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        assert search_result["fields"] == [
            {u"id": "_id", u"type": "int"},
            {u"id": u"id", u"type": u"text"},
            {u"id": u"book", u"type": u"text"},
            {u"id": u"author", u"type": u"text"},
        ]
        assert search_result["records"][0] == {
            u"book": u"El Ni\xf1o",
            u"_id": 1,
            u"id": u"1",
            u"author": u"Torres",
        }

    def test_non_existing_field(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": u"id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "method": "insert",
            "records": [{"id": "1", "dummy": "tolkien"}],  # key not known
        }

        with pytest.raises(ValidationError) as context:
            helpers.call_action("datastore_upsert", **data)
        assert u'row "1" has extra keys "dummy"' in str(context.value)

    def test_key_already_exists(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [{"id": "1", "book": "guide", "author": "adams"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "insert",
            "records": [
                {
                    "id": "1",  # already exists
                    "book": u"El Niño",
                    "author": "Torres",
                }
            ],
        }
        with pytest.raises(ValidationError) as exc:
            helpers.call_action("datastore_upsert", **data)
        assert "duplicate key value violates unique constraint" in str(
            exc.value.error_dict['records'])
        assert exc.value.error_dict['records_row'] == 0

    def test_empty_string_instead_of_null(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "pk",
            "fields": [
                {"id": "pk", "type": "text"},
                {"id": "n", "type": "int"},
                {"id": "d", "type": "date"},
            ],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "insert",
            "records": [
                {"pk": "1000", "n": "", "d": ""}
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        rec = search_result["records"][0]
        assert rec == {'_id': 1, 'pk': '1000', 'n': None, 'd': None}

    @pytest.mark.ckan_config("ckan.plugins", "datastore")
    @pytest.mark.usefixtures("clean_datastore", "with_plugins")
    def test_insert_wrong_type(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "fields": [
                {"id": "num", "type": "int"},
            ],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "insert",
            "records": [
                {"num": 1}, {"num": 2}, {"num": "notanumber"}, {"num": 4},
            ],
        }

        with pytest.raises(ValidationError) as exc:
            helpers.call_action("datastore_upsert", **data)
        assert exc.value.error_dict == {
            'records': ['invalid input syntax for type integer: "notanumber"'],
            'records_row': 2,
        }

    @pytest.mark.ckan_config("ckan.plugins", "datastore")
    @pytest.mark.usefixtures("clean_datastore", "with_plugins")
    def test_insert_does_not_include_records_by_default(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "movie", "type": "text"},
                {"id": "directors", "type": "text"},
            ],
            "force": True,
            "records": [{"id": "1", "movie": "Cats", "director": "Tom Hooper"}]
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "insert",
            "records": [
                {"id": "2", "movie": "Cats: The Making Of", "director": "Tom Hooper"}
            ]
        }
        result = helpers.call_action("datastore_upsert", **data)
        assert 'records' not in result

    @pytest.mark.ckan_config("ckan.plugins", "datastore")
    @pytest.mark.usefixtures("clean_datastore", "with_plugins")
    def test_insert_include_records_return(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "movie", "type": "text"},
                {"id": "directors", "type": "text"},
            ],
            "force": True,
            "records": [{"id": "1", "movie": "Cats", "director": "Tom Hooper"}]
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "insert",
            "records": [
                {"id": "2", "movie": "Cats: The Making Of", "director": "Tom Hooper"}
            ],
            "include_records": True
        }
        result = helpers.call_action("datastore_upsert", **data)
        assert 'records' in result
        for r in result['records']:
            assert '_id' in r


@pytest.mark.ckan_config("ckan.plugins", "datastore")
@pytest.mark.usefixtures("clean_datastore", "with_plugins", "with_request_context")
class TestDatastoreUpdate(object):
    # Test action 'datastore_upsert' with 'method': 'update'

    def test_basic(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": u"id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [{"id": "1", "book": u"El Niño", "author": "Torres"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "method": "update",
            "records": [{"id": "1", "book": u"The boy"}],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        assert search_result["records"][0]["book"] == "The boy"
        assert search_result["records"][0]["author"] == "Torres"

    def test_field_types(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": u"b\xfck",
            "fields": [
                {"id": u"b\xfck", "type": "text"},
                {"id": "author", "type": "text"},
                {"id": "nested", "type": "json"},
                {"id": "characters", "type": "text[]"},
                {"id": "published"},
            ],
            "records": [
                {
                    u"b\xfck": "annakarenina",
                    "author": "tolstoy",
                    "published": "2005-03-01",
                    "nested": ["b", {"moo": "moo"}],
                },
                {
                    u"b\xfck": "warandpeace",
                    "author": "tolstoy",
                    "nested": {"a": "b"},
                },
                {
                    "author": "adams",
                    "characters": ["Arthur", "Marvin"],
                    "nested": {"foo": "bar"},
                    u"b\xfck": u"guide to the galaxy",
                },
            ],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "method": "update",
            "records": [
                {
                    "author": "adams",
                    "characters": ["Bob", "Marvin"],
                    "nested": {"baz": 3},
                    u"b\xfck": u"guide to the galaxy",
                }
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 3
        assert search_result["records"][2]["author"] == "adams"
        assert search_result["records"][2]["characters"] == ["Bob", "Marvin"]
        assert search_result["records"][2]["nested"] == {"baz": 3}

    def test_update_unspecified_key(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": u"id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "method": "update",
            "records": [{"author": "tolkien"}],  # no id
        }

        with pytest.raises(ValidationError) as context:
            helpers.call_action("datastore_upsert", **data)
        assert u'fields "id" are missing' in str(context.value)

    def test_update_unknown_key(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": u"id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "method": "update",
            "records": [{"id": "1", "author": "tolkien"}],  # unknown
        }

        with pytest.raises(ValidationError, match=r"key .*\\\'1\\\'.* not found"):
            helpers.call_action("datastore_upsert", **data)

    def test_update_non_existing_field(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": u"id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [{"id": "1", "book": "guide"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "method": "update",
            "records": [{"id": "1", "dummy": "tolkien"}],  # key not known
        }

        with pytest.raises(ValidationError) as context:
            helpers.call_action("datastore_upsert", **data)
        assert u'fields "dummy" do not exist' in str(context.value)

    def test_no_pk_update(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "fields": [
                {"id": "book", "type": "text"},
            ],
            "records": [{"book": u"El Niño"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "update",
            "records": [
                {"_id": "1", "book": u"The boy"}
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        assert search_result["records"][0]["book"] == "The boy"

    def test_id_instead_of_pk_update(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "pk",
            "fields": [
                {"id": "pk", "type": "text"},
                {"id": "book", "type": "text"},
                {"id": "author", "type": "text"},
            ],
            "records": [{"pk": "1000", "book": u"El Niño", "author": "Torres"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "update",
            "records": [
                {"_id": "1", "book": u"The boy", "author": u"F Torres"}
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        assert search_result["records"][0]["pk"] == "1000"
        assert search_result["records"][0]["book"] == "The boy"
        assert search_result["records"][0]["author"] == "F Torres"

    def test_empty_string_instead_of_null(self):
        resource = factories.Resource()
        data = {
            "resource_id": resource["id"],
            "force": True,
            "primary_key": "pk",
            "fields": [
                {"id": "pk", "type": "text"},
                {"id": "n", "type": "int"},
                {"id": "d", "type": "date"},
            ],
            "records": [{"pk": "1000", "n": "5", "d": "2020-02-02"}],
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "update",
            "records": [
                {"pk": "1000", "n": "", "d": ""}
            ],
        }
        helpers.call_action("datastore_upsert", **data)

        search_result = _search(resource["id"])
        assert search_result["total"] == 1
        rec = search_result["records"][0]
        assert rec == {'_id': 1, 'pk': '1000', 'n': None, 'd': None}

    @pytest.mark.ckan_config("ckan.plugins", "datastore")
    @pytest.mark.usefixtures("clean_datastore", "with_plugins")
    def test_update_does_not_include_records_by_default(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "movie", "type": "text"},
                {"id": "directors", "type": "text"},
            ],
            "force": True,
            "records": [{"id": "1", "movie": "Cats", "director": "Tom Hooper"}]
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "update",
            "records": [
                {"id": "1", "movie": "Cats the Musical", "director": "Tom Hooper"}
            ]
        }
        result = helpers.call_action("datastore_upsert", **data)
        assert 'records' not in result

    @pytest.mark.ckan_config("ckan.plugins", "datastore")
    @pytest.mark.usefixtures("clean_datastore", "with_plugins")
    def test_update_include_records_return(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "movie", "type": "text"},
                {"id": "directors", "type": "text"},
            ],
            "force": True,
            "records": [{"id": "1", "movie": "Cats", "director": "Tom Hooper"}]
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "update",
            "records": [
                {"id": "1", "movie": "Cats the Musical", "director": "Tom Hooper"}
            ],
            "include_records": True
        }
        result = helpers.call_action("datastore_upsert", **data)
        assert 'records' in result
        for r in result['records']:
            assert '_id' in r

    @pytest.mark.ckan_config("ckan.plugins", "datastore")
    @pytest.mark.usefixtures("clean_datastore", "with_plugins")
    def test_update_duplicate_keys_error(self):
        resource = factories.Resource(url_type="datastore")
        data = {
            "resource_id": resource["id"],
            "primary_key": "id",
            "fields": [
                {"id": "id", "type": "text"},
                {"id": "movie", "type": "text"},
                {"id": "directors", "type": "text"},
            ],
            "force": True,
            "records": [{"id": "1", "movie": "Cats", "director": "Tom Hooper"}]
        }
        helpers.call_action("datastore_create", **data)

        data = {
            "resource_id": resource["id"],
            "force": True,
            "method": "update",
            "records": [
                {"id": "1", "movie": "Cats the Musical", "director": "Tom Hooper"},
                {"id": "1", "movie": "Cats: The Making Of", "director": "Tom Hooper"}
            ],
            "include_records": True
        }
        with pytest.raises(ValidationError, match="Not all rows matched"):
            helpers.call_action("datastore_upsert", **data)


@pytest.mark.ckan_config("ckan.plugins", "datastore")
@pytest.mark.usefixtures("with_plugins", "with_request_context")
def test_upsert_schedules_record_count():
    resource = factories.Resource(url_type="datastore")
    data = {
        "resource_id": resource["id"],
        "fields": [{"id": "value", "type": "numeric"}],
    }
    jobid = f'{resource["id"]}_calculate-record-count'

    helpers.call_action("datastore_create", **data)

    # no records no job
    with pytest.raises(KeyError):
        job_from_id(jobid)

    data = {
        "resource_id": resource["id"],
        "records": [
            {"value": 1},
            {"value": 2},
            {"value": 3},
            {"value": 4},
            {"value": 5},
            {"value": 6},
            {"value": 7},
        ],
        "method": "insert",
    }
    helpers.call_action("datastore_upsert", **data)

    assert job_from_id(jobid)

    with db.get_write_engine().connect() as conn:
        stats = conn.execute(sa.text(
            "select stats from _table_stats where resource_id=:resource_id"
            ), {'resource_id': resource['id']}
        )
    assert not list(stats)  # stats not calculated yet

    job_from_id(jobid).perform()

    with db.get_write_engine().connect() as conn:
        stats = conn.execute(sa.text(
            "select stats from _table_stats where resource_id=:resource_id"
            ), {'resource_id': resource['id']}
        )
    assert list(stats) == [({"rows": 7},)]
