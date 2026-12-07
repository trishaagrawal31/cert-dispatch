import unittest
from email.message import EmailMessage
from types import SimpleNamespace
from unittest.mock import Mock, patch

from googleapiclient.errors import HttpError

from cert_dispatch.emailing import _update_gmail_draft, create_staged_drafts
from cert_dispatch.models import STUDENTS_HEADERS, Services


class UpdateGmailDraftTests(unittest.TestCase):
    def test_recreates_draft_when_saved_draft_id_is_missing(self) -> None:
        gmail_service = Mock()
        not_found = HttpError(
            SimpleNamespace(status=404, reason="Not Found"),
            b'{"error":{"code":404,"message":"Requested entity was not found.",'
            b'"errors":[{"reason":"notFound"}]}}',
        )
        drafts = gmail_service.users.return_value.drafts.return_value
        drafts.update.return_value.execute.side_effect = not_found
        drafts.create.return_value.execute.return_value = {"id": "replacement-id"}

        draft_id, recreated = _update_gmail_draft(
            gmail_service,
            "missing-id",
            EmailMessage(),
        )

        self.assertEqual(draft_id, "replacement-id")
        self.assertTrue(recreated)
        drafts.create.assert_called_once()


class CreateStagedDraftTests(unittest.TestCase):
    def test_draft_command_creates_without_a_second_confirmation_prompt(self) -> None:
        worksheet = Mock()
        values = [
            "Example Student",
            "student@example.com",
            "Robotics",
            "Approved",
            "",
            "",
            "",
            '{"kind":"local","reference":"certificate.pdf","filename":"certificate.pdf"}',
        ]
        worksheet.get_all_values.return_value = [list(STUDENTS_HEADERS), values]
        indexes = {
            header.casefold(): index
            for index, header in enumerate(STUDENTS_HEADERS)
        }
        services = Services(spreadsheet=Mock(), drive=Mock())
        settings = {
            "EMAIL_CC": "",
            "EMAIL_SUBJECT": "Certificate for {{Student Name}}",
            "EMAIL_BODY": "Congratulations, {{Student Name}}!",
            "EMAIL_SIGNATURE_NAME": "",
            "EMAIL_SIGNATURE_TITLE": "",
        }

        with (
            patch("cert_dispatch.emailing.load_settings", return_value=settings),
            patch(
                "cert_dispatch.emailing.load_students",
                return_value=(worksheet, [list(STUDENTS_HEADERS), values], [], indexes),
            ),
            patch("cert_dispatch.emailing.env_value", return_value="sender@example.com"),
            patch("cert_dispatch.emailing._parse_cc_recipients", return_value=[]),
            patch("cert_dispatch.emailing._load_email_logo", return_value=None),
            patch("cert_dispatch.emailing.authenticate_gmail"),
            patch(
                "cert_dispatch.emailing._certificate_bytes",
                return_value=(b"%PDF-1.7", "certificate.pdf"),
            ),
            patch(
                "cert_dispatch.emailing._build_email_message",
                return_value=EmailMessage(),
            ),
            patch(
                "cert_dispatch.emailing._create_gmail_draft",
                return_value="draft-id",
            ) as create_draft,
            patch("cert_dispatch.emailing.write_student_row"),
            patch("builtins.input", side_effect=AssertionError("unexpected prompt")),
        ):
            create_staged_drafts(services)

        create_draft.assert_called_once()


if __name__ == "__main__":
    unittest.main()
