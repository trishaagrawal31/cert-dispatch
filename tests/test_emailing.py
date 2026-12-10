import unittest
from email.message import EmailMessage
from types import SimpleNamespace
from unittest.mock import Mock, patch

from googleapiclient.errors import HttpError

from cert_dispatch.emailing import (
    _certificate_bytes,
    _update_gmail_draft,
    create_staged_drafts,
    send_staged,
)
from cert_dispatch.models import STUDENTS_HEADERS, Services


class DriveCertificateFetchTests(unittest.TestCase):
    def test_drive_refetch_reads_the_archived_stamped_pdf(self) -> None:
        pdf_bytes = b"%PDF-1.7 staged-with-qr"
        drive = Mock()
        request = drive.files.return_value.get_media.return_value

        class Downloader:
            def __init__(self, buffer, _request) -> None:
                self.buffer = buffer
                self.finished = False

            def next_chunk(self):
                if not self.finished:
                    self.buffer.write(pdf_bytes)
                    self.finished = True
                return None, self.finished

        with patch("cert_dispatch.emailing.MediaIoBaseDownload", Downloader):
            attachment, filename = _certificate_bytes(
                drive,
                {
                    "kind": "drive",
                    "reference": "archived-stamped-file-id",
                    "filename": "certificate.pdf",
                },
            )

        self.assertEqual(attachment, pdf_bytes)
        self.assertEqual(filename, "certificate.pdf")
        drive.files.return_value.get_media.assert_called_once_with(
            fileId="archived-stamped-file-id",
            supportsAllDrives=True,
        )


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


class RevokedStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        self.indexes = {
            header.casefold(): index
            for index, header in enumerate(STUDENTS_HEADERS)
        }
        values = [""] * len(STUDENTS_HEADERS)
        values[self.indexes["student name"]] = "Revoked Student"
        values[self.indexes["email"]] = "revoked@example.com"
        values[self.indexes["course"]] = "Robotics"
        values[self.indexes["status"]] = "Revoked"
        values[self.indexes["notes"]] = (
            '{"kind":"local","reference":"certificate.pdf","filename":"certificate.pdf"}'
        )
        self.rows = [list(STUDENTS_HEADERS), values]
        self.worksheet = Mock()
        self.worksheet.get_all_values.return_value = self.rows
        self.services = Services(spreadsheet=Mock(), drive=Mock())

    def test_revoked_rows_are_never_drafted(self) -> None:
        with (
            patch("cert_dispatch.emailing.load_settings", return_value={}),
            patch(
                "cert_dispatch.emailing.load_students",
                return_value=(self.worksheet, self.rows, [], self.indexes),
            ),
            patch("cert_dispatch.emailing.authenticate_gmail") as authenticate,
        ):
            create_staged_drafts(self.services)

        authenticate.assert_not_called()

    def test_revoked_rows_are_never_sent_with_hitl_on_or_off(self) -> None:
        for hitl in ("TRUE", "FALSE"):
            with self.subTest(hitl=hitl):
                settings = {"HUMAN_IN_THE_LOOP": hitl}
                with (
                    patch("cert_dispatch.emailing.load_settings", return_value=settings),
                    patch(
                        "cert_dispatch.emailing.load_students",
                        return_value=(self.worksheet, self.rows, [], self.indexes),
                    ),
                    patch("cert_dispatch.emailing.authenticate_gmail") as authenticate,
                    patch("builtins.input") as confirmation,
                ):
                    send_staged(self.services)

                authenticate.assert_not_called()
                confirmation.assert_not_called()


if __name__ == "__main__":
    unittest.main()
