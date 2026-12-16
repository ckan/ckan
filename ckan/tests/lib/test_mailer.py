# encoding: utf-8

import base64
import os
import pytest
import io
import ssl
import time
from email.header import decode_header
from email.mime.text import MIMEText
from email.parser import Parser
import email.utils
from unittest import mock

import ckan.lib.helpers as h
import ckan.lib.mailer as mailer
import ckan.model as model
import ckan.tests.factories as factories
from ckan.common import config


class MailerBase(object):
    def mime_encode(self, msg, recipient_name, subtype='plain'):
        text = MIMEText(msg.encode("utf-8"), subtype, "utf-8")
        encoded_body = text.get_payload().strip()
        return encoded_body

    def get_email_body(self, msg):
        payload = Parser().parsestr(msg).get_payload()
        return base64.b64decode(payload)

    def get_email_subject(self, msg):
        header = Parser().parsestr(msg)["Subject"]
        return decode_header(header)[0][0]


@pytest.mark.usefixtures("non_clean_db")
class TestMailer(MailerBase):
    def test_mail_recipient(self, mail_server):
        user = factories.User()

        msgs = mail_server.get_smtp_messages()
        assert msgs == []

        # send email
        test_email = {
            "recipient_name": "Bob",
            "recipient_email": user["email"],
            "subject": "Meeting",
            "body": "The meeting is cancelled.\n",
            "headers": {"header1": "value1"},
        }
        mailer.mail_recipient(**test_email)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg[1] == config["smtp.mail_from"]
        assert msg[2] == [test_email["recipient_email"]]
        assert list(test_email["headers"].keys())[0] in msg[3], msg[3]
        assert list(test_email["headers"].values())[0] in msg[3], msg[3]
        assert test_email["subject"] in msg[3], msg[3]
        assert "X-Mailer" in msg[3], "Missing X-Mailer header"
        expected_body = self.mime_encode(
            test_email["body"], test_email["recipient_name"]
        )
        assert expected_body in msg[3]

    @pytest.mark.ckan_config('ckan.hide_version', True)
    def test_mail_recipient_hiding_mailer(self, mail_server):
        user = factories.User()

        msgs = mail_server.get_smtp_messages()
        assert msgs == []

        # send email
        test_email = {
            "recipient_name": "Bob",
            "recipient_email": user["email"],
            "subject": "Meeting",
            "body": "The meeting is cancelled.\n",
            "headers": {"header1": "value1"},
        }
        mailer.mail_recipient(**test_email)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg[1] == config["smtp.mail_from"]
        assert msg[2] == [test_email["recipient_email"]]
        assert list(test_email["headers"].keys())[0] in msg[3], msg[3]
        assert list(test_email["headers"].values())[0] in msg[3], msg[3]
        assert test_email["subject"] in msg[3], msg[3]
        assert msg[3].startswith('Content-Type: text/plain'), msg[3]
        assert "X-Mailer" not in msg[3], \
            "Should have skipped X-Mailer header"
        expected_body = self.mime_encode(
            test_email["body"], test_email["recipient_name"]
        )
        assert expected_body in msg[3]

    def test_mail_recipient_with_html(self, mail_server):
        user = factories.User()

        msgs = mail_server.get_smtp_messages()
        assert msgs == []

        # send email
        test_email = {
            "recipient_name": "Bob",
            "recipient_email": user["email"],
            "subject": "Meeting",
            "body": "The meeting is cancelled.\n",
            "body_html": "The <a href=\"meeting\">meeting</a> is cancelled.\n",
            "headers": {"header1": "value1"},
        }
        mailer.mail_recipient(**test_email)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg[1] == config["smtp.mail_from"]
        assert msg[2] == [test_email["recipient_email"]]
        assert list(test_email["headers"].keys())[0] in msg[3], msg[3]
        assert list(test_email["headers"].values())[0] in msg[3], msg[3]
        assert test_email["subject"] in msg[3], msg[3]
        assert 'Content-Type: multipart' in msg[3]
        expected_plain_body = self.mime_encode(
            test_email["body"], test_email["recipient_name"],
            subtype='plain'
        )
        assert expected_plain_body in msg[3]
        expected_html_body = self.mime_encode(
            test_email["body_html"], test_email["recipient_name"],
            subtype='html'
        )
        assert expected_html_body in msg[3]

    def test_mail_user(self, mail_server):

        user = factories.User()
        user_obj = model.User.by_name(user["name"])

        msgs = mail_server.get_smtp_messages()
        assert msgs == []

        # send email
        test_email = {
            "recipient": user_obj,
            "subject": "Meeting",
            "body": "The meeting is cancelled.\n",
            "headers": {"header1": "value1"},
        }
        mailer.mail_user(**test_email)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg[1] == config["smtp.mail_from"]
        assert msg[2] == [user["email"]]
        assert list(test_email["headers"].keys())[0] in msg[3], msg[3]
        assert list(test_email["headers"].values())[0] in msg[3], msg[3]
        assert test_email["subject"] in msg[3], msg[3]
        expected_body = self.mime_encode(test_email["body"], user["name"])

        assert expected_body in msg[3]

    def test_mail_user_without_email(self):
        # send email
        mary = model.User(email=None)
        # model.Session.add(mary)
        # model.Session.commit()

        test_email = {
            "recipient": mary,
            "subject": "Meeting",
            "body": "The meeting is cancelled.",
            "headers": {"header1": "value1"},
        }
        with pytest.raises(mailer.MailerException):
            mailer.mail_user(**test_email)

    @pytest.mark.ckan_config("ckan.site_title", "My CKAN instance")
    def test_from_field_format(self, mail_server):

        msgs = mail_server.get_smtp_messages()
        assert msgs == []

        # send email
        test_email = {
            "recipient_name": "Bob",
            "recipient_email": "Bob@bob.com",
            "subject": "Meeting",
            "body": "The meeting is cancelled.",
            "headers": {"header1": "value1"},
        }
        mailer.mail_recipient(**test_email)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        msg = msgs[0]

        expected_from_header = email.utils.formataddr((
            config.get("ckan.site_title"),
            config.get("smtp.mail_from")
        ))

        assert expected_from_header in msg[3]

    @pytest.mark.usefixtures("with_request_context")
    def test_send_reset_email(self, mail_server):
        user = factories.User()
        user_obj = model.User.by_name(user["name"])

        mailer.send_reset_link(user_obj)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg[1] == config["smtp.mail_from"]
        assert msg[2] == [user["email"]]
        assert "Reset" in msg[3], msg[3]
        test_msg = mailer.get_reset_link_body(user_obj)
        expected_body = self.mime_encode(test_msg + '\n', user["name"])

        assert expected_body in msg[3]

    @pytest.mark.usefixtures("with_request_context")
    def test_emails_keep_their_paragraph_breaks(self):
        user = factories.User()
        user_obj = model.User.by_name(user["name"])

        for name, body in [
            ("invite", mailer.get_invite_body(user_obj)),
            ("reset link", mailer.get_reset_link_body(user_obj)),
        ]:
            assert "\n\n" in body, (
                f"the {name} email lost its paragraph breaks: {body!r}"
            )
            assert len(body.splitlines()) > 5, (
                f"the {name} email collapsed into {len(body.splitlines())} "
                f"line(s): {body!r}"
            )

    @pytest.mark.usefixtures("with_request_context")
    def test_send_invite_email(self, mail_server):
        user = factories.User()
        user_obj = model.User.by_name(user["name"])
        assert not user_obj.reset_key, user_obj

        # send email
        mailer.send_invite(user_obj)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg[1] == config["smtp.mail_from"]
        assert msg[2] == [user["email"]]
        test_msg = mailer.get_invite_body(user_obj)
        expected_body = self.mime_encode(test_msg + '\n', user["name"])

        assert expected_body in msg[3]
        assert user_obj.reset_key is not None, user

    @pytest.mark.usefixtures("with_request_context")
    def test_send_invite_email_with_group(self, mail_server):
        user = factories.User()
        user_obj = model.User.by_name(user["name"])

        group = factories.Group()
        role = "member"

        # send email
        mailer.send_invite(user_obj, group_dict=group, role=role)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        msg = msgs[0]
        body = self.get_email_body(msg[3])
        assert group["title"] in body.decode()
        assert h.roles_translated()[role] in body.decode()

    @pytest.mark.usefixtures("with_request_context")
    def test_send_invite_email_with_org(self, mail_server):
        user = factories.User()
        user_obj = model.User.by_name(user["name"])

        org = factories.Organization()
        role = "admin"

        # send email
        mailer.send_invite(user_obj, group_dict=org, role=role)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        msg = msgs[0]
        body = self.get_email_body(msg[3])
        assert org["title"] in body.decode()
        assert h.roles_translated()[role] in body.decode()

    @pytest.mark.ckan_config("smtp.server", "999.999.999.999")
    def test_bad_smtp_host(self):
        test_email = {
            "recipient_name": "Bob",
            "recipient_email": "b@example.com",
            "subject": "Meeting",
            "body": "The meeting is cancelled.",
            "headers": {"header1": "value1"},
        }
        with pytest.raises(mailer.MailerException):
            mailer.mail_recipient(**test_email)

    @pytest.mark.ckan_config("smtp.reply_to", "norply@ckan.org")
    def test_reply_to(self, mail_server):

        msgs = mail_server.get_smtp_messages()
        assert msgs == []

        # send email
        test_email = {
            "recipient_name": "Bob",
            "recipient_email": "Bob@bob.com",
            "subject": "Meeting",
            "body": "The meeting is cancelled.",
            "headers": {"header1": "value1"},
        }
        mailer.mail_recipient(**test_email)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        msg = msgs[0]

        expected_from_header = "Reply-to: {}".format(
            config.get("smtp.reply_to")
        )

        assert expected_from_header in msg[3]

    @pytest.mark.ckan_config("smtp.reply_to", "norply@ckan.org")
    def test_reply_to_ext_headers_overwrite(self, mail_server):

        msgs = mail_server.get_smtp_messages()
        assert msgs == []

        # send email
        test_email = {
            "recipient_name": "Bob",
            "recipient_email": "Bob@bob.com",
            "subject": "Meeting",
            "body": "The meeting is cancelled.",
            "headers": {"Reply-to": "norply@ckanext.org"},
        }
        mailer.mail_recipient(**test_email)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        msg = msgs[0]

        expected_from_header = 'Reply-to: norply@ckanext.org'

        assert expected_from_header in msg[3]

    def test_mail_user_with_attachments(self, mail_server):

        user = factories.User()
        user_obj = model.User.by_name(user["name"])

        msgs = mail_server.get_smtp_messages()
        assert msgs == []

        # send email
        test_email = {
            "recipient": user_obj,
            "subject": "Meeting",
            "body": "The meeting is cancelled.\n",
            "headers": {"header1": "value1"},
            "attachments": [
                ("strategy.pdf", io.BytesIO(b'Some fake pdf'), 'application/pdf'),
                ("goals.png", io.BytesIO(b'Some fake png'), 'image/png'),
            ]
        }
        mailer.mail_user(**test_email)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg[1] == config["smtp.mail_from"]
        assert msg[2] == [user["email"]]
        assert list(test_email["headers"].keys())[0] in msg[3], msg[3]
        assert list(test_email["headers"].values())[0] in msg[3], msg[3]
        assert test_email["subject"] in msg[3], msg[3]

        for item in [
            "strategy.pdf", base64.b64encode(b'Some fake pdf').decode(), "application/pdf",
            "goals.png", base64.b64encode(b'Some fake png').decode(), "image/png",
        ]:
            assert item in msg[3]

    def test_mail_user_with_attachments_no_media_type_provided(self, mail_server):

        user = factories.User()
        user_obj = model.User.by_name(user["name"])

        msgs = mail_server.get_smtp_messages()
        assert msgs == []

        # send email
        test_email = {
            "recipient": user_obj,
            "subject": "Meeting",
            "body": "The meeting is cancelled.\n",
            "headers": {"header1": "value1"},
            "attachments": [
                ("strategy.pdf", io.BytesIO(b'Some fake pdf')),
                ("goals.png", io.BytesIO(b'Some fake png')),
            ]
        }
        mailer.mail_user(**test_email)

        # check it went to the mock smtp server
        msgs = mail_server.get_smtp_messages()
        assert len(msgs) == 1
        msg = msgs[0]

        for item in [
            "strategy.pdf", "application/pdf",
            "goals.png", "image/png",
        ]:
            assert item in msg[3]

    @pytest.mark.ckan_config("smtp.server", ":")
    def test_invalid_smtp_server_colon_only(self):
        test_email = {
            "recipient_name": "Bob",
            "recipient_email": "b@example.com",
            "subject": "Meeting",
            "body": "Test",
            "headers": {},
        }

        with pytest.raises(mailer.MailerException) as exc:
            mailer.mail_recipient(**test_email)

        assert "SMTP server hostname is not configured" in str(exc.value)

    @pytest.mark.ckan_config("smtp.server", "localhost:1025")
    def test_smtp_server_with_port(self, mail_server):
        test_email = {
            "recipient_name": "Bob",
            "recipient_email": "b@example.com",
            "subject": "Meeting",
            "body": "Test",
            "headers": {},
        }

        mailer.mail_recipient(**test_email)

        msgs = mail_server.get_smtp_messages()
        assert len(msgs) == 1

    @pytest.mark.ckan_config("smtp.server", "[::1]:1025")
    def test_smtp_server_ipv6_with_port(self, mail_server):
        test_email = {
            "recipient_name": "Bob",
            "recipient_email": "b@example.com",
            "subject": "Meeting",
            "body": "Test",
            "headers": {},
        }

        mailer.mail_recipient(**test_email)

        msgs = mail_server.get_smtp_messages()
        assert len(msgs) == 1

    @pytest.mark.ckan_config("smtp.starttls", True)
    def test_starttls_verify_default_context(self, mail_server, monkeypatch):
        mock_context = mock.MagicMock()
        mock_create = mock.Mock(return_value=mock_context)
        monkeypatch.setattr(ssl, "create_default_context", mock_create)

        mailer.mail_recipient(
            "Bob", "b@example.com", "Meeting", "Test", {}
        )

        mock_create.assert_called_once_with()   # No arguments, default context
        mail_server.starttls.assert_called_once_with(context=mock_context)
        mail_server.starttls.reset_mock()


    @pytest.mark.ckan_config("smtp.starttls", True)
    @pytest.mark.ckan_config("smtp.starttls_verify", False)
    def test_starttls_no_verify(self, mail_server):
        mailer.mail_recipient(
            "Bob", "b@example.com", "Meeting", "Test", {}
        )

        mail_server.starttls.assert_called_once_with()
        mail_server.starttls.reset_mock()


    @pytest.mark.ckan_config("smtp.starttls", True)
    @pytest.mark.ckan_config("smtp.starttls_ca_bundle", "/some/ca-bundle.crt")
    def test_starttls_verify_with_ca_bundle_file(self, mail_server, monkeypatch):
        mock_context = mock.MagicMock()
        mock_create = mock.Mock(return_value=mock_context)
        monkeypatch.setattr(ssl, "create_default_context", mock_create)
        monkeypatch.setattr(
            os.path, "exists", lambda p: p == "/some/ca-bundle.crt"
        )
        monkeypatch.setattr(
            os.path, "isfile", lambda p: p == "/some/ca-bundle.crt"
        )

        mailer.mail_recipient(
            "Bob", "b@example.com", "Meeting", "Test", {}
        )

        mock_create.assert_called_once_with(cafile="/some/ca-bundle.crt")
        mail_server.starttls.assert_called_once_with(context=mock_context)
        mail_server.starttls.reset_mock()

    @pytest.mark.ckan_config("smtp.starttls", True)
    @pytest.mark.ckan_config("smtp.starttls_ca_bundle", "/some/ca-bundle")
    def test_starttls_verify_with_ca_bundle_path(self, mail_server, monkeypatch):
        mock_context = mock.MagicMock()
        mock_create = mock.Mock(return_value=mock_context)
        monkeypatch.setattr(ssl, "create_default_context", mock_create)
        monkeypatch.setattr(
            os.path, "exists", lambda p: p == "/some/ca-bundle"
        )
        monkeypatch.setattr(
            os.path, "isdir", lambda p: p == "/some/ca-bundle"
        )

        mailer.mail_recipient(
            "Bob", "b@example.com", "Meeting", "Test", {}
        )

        mock_create.assert_called_once_with(capath="/some/ca-bundle")
        mail_server.starttls.assert_called_once_with(context=mock_context)
        mail_server.starttls.reset_mock()

    @pytest.mark.ckan_config("smtp.starttls", True)
    @pytest.mark.ckan_config("smtp.starttls_ca_bundle", "/nonexistent/ca-bundle.crt")
    def test_starttls_ca_bundle_not_found(self, mail_server):
        with pytest.raises(mailer.MailerException) as exc:
            mailer.mail_recipient(
                "Bob", "b@example.com", "Meeting", "Test", {}
            )
        assert "SMTP CA bundle path (smtp.starttls_ca_bundle) does not exist" in str(exc.value)


@pytest.mark.usefixtures("non_clean_db")
class TestResetKey:
    def test_valid_key(self):
        user_obj = model.User.get(factories.User()["id"])
        mailer.create_reset_key(user_obj)
        assert mailer.verify_reset_link(user_obj, user_obj.reset_key)
        assert not mailer.verify_reset_link(user_obj, "wrong")

    def test_blank_key_rejected(self):
        user_obj = model.User.get(factories.User()["id"])
        user_obj.reset_key = ""
        assert not mailer.verify_reset_link(user_obj, "")
        assert not mailer.verify_reset_link(user_obj, None)

    def test_key_without_timestamp_rejected(self):
        user_obj = model.User.get(factories.User()["id"])
        user_obj.reset_key = mailer.make_key()
        assert not mailer.verify_reset_link(user_obj, user_obj.reset_key)

    @pytest.mark.ckan_config("ckan.user.reset_key_lifetime", 60)
    def test_expired_key_rejected(self):
        user_obj = model.User.get(factories.User()["id"])
        mailer.create_reset_key(user_obj)
        with mock.patch("ckan.lib.mailer.time", return_value=time.time() + 61):
            assert not mailer.verify_reset_link(user_obj, user_obj.reset_key)

    def test_password_change_clears_key(self):
        user_obj = model.User.get(factories.User()["id"])
        mailer.create_reset_key(user_obj)
        user_obj = model.User.get(user_obj.id)
        user_obj.password = "NewPassword123"
        assert user_obj.reset_key == ""
