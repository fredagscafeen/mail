import datetime
import email.header
import email.parser
import importlib
import os
import sys
import types
import unittest
from unittest.mock import Mock, patch


REPO_ROOT = "/Users/mmos/Github/fredagscafeen/mail/.worktrees/mail-monitoring-mail"

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def load_server_module():
    import datmail

    emailtunnel = types.ModuleType("emailtunnel")

    class SMTPForwarder:
        def __init__(self, *args, **kwargs):
            pass

        def handle_envelope(self, envelope, peer):
            self._super_handled = True
            if getattr(self, "_forward_recipients", None) is not None:
                self.forward(
                    envelope,
                    envelope.message,
                    self._forward_recipients,
                    envelope.mailfrom,
                )
            return "handled-by-super"

        def forward(self, original_envelope, message, recipients, sender):
            return None

    class InvalidRecipient(Exception):
        pass

    class Envelope:
        def __init__(self, message, mailfrom, rcpttos):
            self.message = message
            self.mailfrom = mailfrom
            self.rcpttos = rcpttos

    class Message:
        def __init__(self, message):
            self.message = message

        def add_header(self, name, value):
            self.message[name] = value

        def set_unique_header(self, name, value):
            self.message[name] = value

    emailtunnel.SMTPForwarder = SMTPForwarder
    emailtunnel.InvalidRecipient = InvalidRecipient
    emailtunnel.Envelope = Envelope
    emailtunnel.Message = Message
    emailtunnel.logger = Mock()
    sys.modules["emailtunnel"] = emailtunnel

    config = types.ModuleType("datmail.config")
    config.SRS_SECRET = "secret"
    config.CC_MAILLISTS = False
    config.ADMINS = []
    config.S3_ENDPOINT_URL = "http://localhost"
    config.S3_ACCESS_KEY_ID = "access"
    config.S3_SECRET_ACCESS_KEY = "secret"
    sys.modules["datmail.config"] = config
    datmail.config = config

    address = types.ModuleType("datmail.address")

    class GroupAlias:
        def __init__(self, name):
            self.name = name

        def __str__(self):
            return self.name

    address.GroupAlias = GroupAlias
    address.translate_recipient = lambda name, list_group_origins=True: ([], {})
    sys.modules["datmail.address"] = address
    datmail.address = address

    headers = types.ModuleType("datmail.headers")
    headers.get_extra_headers = lambda sender, list_name, is_group: []
    sys.modules["datmail.headers"] = headers
    datmail.headers = headers

    delivery_reports = types.ModuleType("datmail.delivery_reports")
    delivery_reports.parse_delivery_report = lambda message: None
    sys.modules["datmail.delivery_reports"] = delivery_reports

    dmarc = types.ModuleType("datmail.dmarc")
    dmarc.has_strict_dmarc_policy = lambda domain: False
    sys.modules["datmail.dmarc"] = dmarc

    storage = types.ModuleType("datmail.storage")

    class Storage:
        def __init__(self, *args, **kwargs):
            pass

        def upload_object(self, body, object_name):
            return None

        def get_object(self, object_name):
            return b""

    storage.Storage = Storage
    sys.modules["datmail.storage"] = storage

    django_client = types.ModuleType("datmail.django_client")

    class DjangoAPIClient:
        def __init__(self, *args, **kwargs):
            pass

        def upsert_incoming_mail(self, payload):
            return None

    django_client.DjangoAPIClient = DjangoAPIClient
    sys.modules["datmail.django_client"] = django_client

    if "datmail.server" in sys.modules:
        return importlib.reload(sys.modules["datmail.server"])
    return importlib.import_module("datmail.server")


class FakeMessage:
    def __init__(self):
        self.headers = {}
        self.subject = "Subject"
        self.message = {"DKIM-Signature": "signature"}

    def add_header(self, name, value):
        self.headers[name] = value

    def get_header(self, name, default=None):
        return self.headers.get(name, default)

    def get_unique_header(self, name):
        if name not in self.headers:
            raise KeyError(name)
        return self.headers[name]

    def header_items(self):
        return []

    def get_all_headers(self, name):
        return []

    def set_unique_header(self, name, value):
        self.headers[name] = value


class FakeEnvelope:
    def __init__(self, rcpttos=None, mailfrom="sender@example.com"):
        self.mailfrom = mailfrom
        self.rcpttos = ["best@fredagscafeen.dk"] if rcpttos is None else rcpttos
        self.message = FakeMessage()
        self.from_domain = "example.com"
        self.received_at = datetime.datetime(
            2026, 4, 11, 15, 0, tzinfo=datetime.timezone.utc
        )

    def recipients(self):
        return [(self.rcpttos[0], self.rcpttos[0], "To")]


class ServerMonitoringTests(unittest.TestCase):
    def setUp(self):
        self.server_module = load_server_module()
        self.forwarder = object.__new__(self.server_module.DatForwarder)
        self.forwarder.DOMAIN = "fredagscafeen.dk"
        self.forwarder.REWRITE_FROM = True
        self.forwarder.STRIP_HTML = False
        self.forwarder.api_client = Mock()
        self.forwarder.api_client.get_spamfilter = Mock(
            return_value=[
                ("fredagscafeen.dk", ".com"),
                ("hundichyan.com", "cheapwatches.com"),
            ]
        )
        self.forwarder.store_failed_envelope = Mock()
        self.forwarder.fix_headers = Mock()
        self.forwarder.handle_delivery_report = Mock(return_value=False)
        self.forwarder.is_sender_authorized_for_list = Mock(return_value=True)
        self.forwarder.get_from_domain = Mock(return_value="example.com")
        self.forwarder.reject = Mock(return_value=None)
        self.forwarder.storage = Mock()
        self.forwarder.deliver_recipients = {}
        self.forwarder.delivered = 0
        self.forwarder.year = 2026
        self.forwarder._super_handled = False
        self.forwarder._forward_recipients = None

    def test_log_receipt_stores_message_without_reporting_outcome(self):
        envelope = FakeEnvelope()

        self.forwarder.generate_uuid = Mock(return_value="request-123")
        self.forwarder.store_envelope = Mock()

        self.forwarder.log_receipt(peer=("127.0.0.1", 12345), envelope=envelope)

        self.forwarder.store_envelope.assert_called_once_with(envelope)
        self.forwarder.api_client.upsert_incoming_mail.assert_not_called()

    def test_report_processed_mail_posts_expected_payload(self):
        envelope = FakeEnvelope()
        envelope.message.add_header("X-Fredagscafeen-Envelope-ID", "request-123")
        envelope.message.subject = email.header.Header("Subject")

        self.forwarder.report_processed_mail(
            envelope,
            expanded_recipients={"bob@example.com", "alice@example.com"},
            mailing_list_name="best",
        )

        self.forwarder.api_client.upsert_incoming_mail.assert_called_once_with(
            {
                "request_uuid": "request-123",
                "received_at": "2026-04-11T15:00:00Z",
                "sender": "sender@example.com",
                "subject": "Subject",
                "target": "best@fredagscafeen.dk",
                "mailing_list": "best",
                "status": "PROCESSED",
                "reason": "",
                "s3_object_key": "archive/request-123.eml",
                "expanded_recipients": ["alice@example.com", "bob@example.com"],
            }
        )

    def test_report_dropped_mail_posts_reason_without_expanded_recipients(self):
        envelope = FakeEnvelope()
        envelope.message.add_header("X-Fredagscafeen-Envelope-ID", "request-123")
        envelope.message.subject = email.header.Header("Subject")

        self.forwarder.report_dropped_mail(envelope, "spam filter triggered")

        self.forwarder.api_client.upsert_incoming_mail.assert_called_once_with(
            {
                "request_uuid": "request-123",
                "received_at": "2026-04-11T15:00:00Z",
                "sender": "sender@example.com",
                "subject": "Subject",
                "target": "best@fredagscafeen.dk",
                "mailing_list": "best",
                "status": "DROPPED",
                "reason": "spam filter triggered",
                "s3_object_key": "archive/request-123.eml",
                "expanded_recipients": [],
            }
        )

    def test_report_dropped_mail_handles_missing_target(self):
        envelope = FakeEnvelope(rcpttos=[])
        envelope.message.add_header("X-Fredagscafeen-Envelope-ID", "request-123")

        self.forwarder.report_dropped_mail(envelope, "spam filter triggered")

        self.forwarder.api_client.upsert_incoming_mail.assert_called_once_with(
            {
                "request_uuid": "request-123",
                "received_at": "2026-04-11T15:00:00Z",
                "sender": "sender@example.com",
                "subject": "Subject",
                "target": "",
                "mailing_list": None,
                "status": "DROPPED",
                "reason": "spam filter triggered",
                "s3_object_key": "archive/request-123.eml",
                "expanded_recipients": [],
            }
        )

    def test_handle_envelope_reports_dropped_mail_after_reject(self):
        envelope = FakeEnvelope()

        self.forwarder.reject.return_value = "invalid header encoding"
        self.forwarder.report_dropped_mail = Mock()

        self.forwarder.handle_envelope(envelope, peer=("127.0.0.1", 12345))

        self.forwarder.store_failed_envelope.assert_called_once()
        self.forwarder.report_dropped_mail.assert_called_once_with(
            envelope,
            "Rejected by DatForwarder.reject (invalid header encoding)",
        )

    def envelope_with_raw_subject(self, subject_bytes):
        envelope = FakeEnvelope(mailfrom="finance@drinx.dk")
        header = email.parser.BytesParser().parsebytes(
            b"Subject: " + subject_bytes + b"\n\n"
        )["Subject"]
        envelope.message.subject = header
        envelope.message.header_items = Mock(return_value=[("Subject", header)])
        envelope.message.get_all_headers = Mock(
            side_effect=lambda name: {
                "Subject": [header],
                "From": ['"DRINX" <finance@drinx.dk>'],
            }.get(name, [])
        )
        return envelope

    def test_reject_repairs_raw_utf8_subject_header(self):
        envelope = self.envelope_with_raw_subject(
            b"Drinxsj\xc3\xb8beck - Leverand\xc3\xb8rservice Advisering"
        )
        self.forwarder.reject = self.server_module.DatForwarder.reject.__get__(
            self.forwarder
        )
        self.forwarder.get_from_domain.return_value = "drinx.dk"
        self.forwarder.api_client.get_spamfilter.return_value = (["drinx.dk"], [])

        result = self.forwarder.handle_envelope(envelope, peer=("127.0.0.1", 12345))

        self.assertEqual(result, "handled-by-super")
        self.forwarder.store_failed_envelope.assert_not_called()
        normalized_subject = envelope.message.headers["Subject"]
        self.assertEqual(
            str(
                email.header.make_header(email.header.decode_header(normalized_subject))
            ),
            "Drinxsjøbeck - Leverandørservice Advisering",
        )

    def test_rejects_header_bytes_that_are_not_valid_utf8(self):
        envelope = self.envelope_with_raw_subject(b"invalid \xff subject")
        self.forwarder.reject = self.server_module.DatForwarder.reject.__get__(
            self.forwarder
        )

        self.assertEqual(
            self.forwarder.reject(envelope),
            "invalid header encoding",
        )

    def test_handle_envelope_reports_processed_mail_after_super_handles_it(self):
        envelope = FakeEnvelope()
        envelope.message.add_header("X-Fredagscafeen-Envelope-ID", "request-123")
        envelope.received_at = datetime.datetime(
            2026, 4, 11, 15, 0, tzinfo=datetime.timezone.utc
        )

        self.forwarder._forward_recipients = ["alice@example.com", "bob@example.com"]
        self.forwarder.translate_recipient = Mock(
            side_effect=AssertionError(
                "handle_envelope should not re-translate recipients for monitoring"
            )
        )
        self.forwarder.report_processed_mail = Mock()

        result = self.forwarder.handle_envelope(envelope, peer=("127.0.0.1", 12345))

        self.assertEqual(result, "handled-by-super")
        self.forwarder.report_processed_mail.assert_called_once_with(
            envelope,
            {"alice@example.com", "bob@example.com"},
            "best",
        )

    def test_handle_envelope_reports_processed_mail_without_monitoring_translation(
        self,
    ):
        envelope = FakeEnvelope()
        envelope.message.add_header("X-Fredagscafeen-Envelope-ID", "request-123")
        self.forwarder._forward_recipients = ["alice@example.com"]
        self.forwarder.translate_recipient = Mock(
            side_effect=AssertionError(
                "monitoring should use actual forwarded recipients"
            )
        )
        self.forwarder.report_processed_mail = Mock()

        result = self.forwarder.handle_envelope(envelope, peer=("127.0.0.1", 12345))

        self.assertEqual(result, "handled-by-super")
        self.forwarder.report_processed_mail.assert_called_once_with(
            envelope,
            {"alice@example.com"},
            "best",
        )

    def test_resend_archived_mail_forwards_single_target_with_list_headers(self):
        self.forwarder.storage.get_object.return_value = b"Subject: Test\n\nBody"
        self.forwarder.forward = Mock()
        self.forwarder.get_extra_headers = Mock(
            return_value=[("X-Resent-For", "best@fredagscafeen.dk")]
        )

        self.forwarder.resend_archived_mail(
            request_uuid="request-123",
            target="alice@example.com",
            sender="sender@example.com",
            original_target="best@fredagscafeen.dk",
        )

        self.forwarder.storage.get_object.assert_called_once_with(
            "archive/request-123.eml"
        )
        envelope, message, recipients, sender = self.forwarder.forward.call_args[0]
        self.assertEqual(envelope.mailfrom, "sender@example.com")
        self.assertEqual(envelope.rcpttos, ["best@fredagscafeen.dk"])
        self.assertEqual(message.message["X-Resent-For"], "best@fredagscafeen.dk")
        self.assertEqual(recipients, ["alice@example.com"])
        self.assertEqual(sender, "sender@example.com")


if __name__ == "__main__":
    unittest.main()
