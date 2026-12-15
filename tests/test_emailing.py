import json
import unittest
from email.message import EmailMessage
from types import SimpleNamespace
from unittest.mock import Mock, patch

from googleapiclient.errors import HttpError

from cert_dispatch.emailing import (
    _build_email_message,
    _certificate_bytes,
    _render_email_template,
    _update_gmail_draft,
    create_staged_drafts,
    delete_staged_drafts,
    send_staged,
)
from cert_dispatch.models import SENT_LOG_SHEET, STUDENTS_HEADERS, Services, Student


class EmailTemplateTests(unittest.TestCase):
    def test_first_name_is_used_only_in_the_body_salutation(self) -> None:
        student = Student(
            row_number=2,
            values={
                "student name": "Trisha Agrawal",
                "email": "trisha@example.com",
                "course": "Robotics",
                "status": "Approved",
            },
        )

        body = _render_email_template(
            "Hi {{Student Name}},\n\nCongratulations {{Student Name}} on {{Course}}!",
            student,
            first_name_salutation=True,
        )

        self.assertEqual(
            body,
            "Hi Trisha,\n\nCongratulations Trisha Agrawal on Robotics!",
        )
        self.assertEqual(
            _render_email_template("Certificate for {{Student Name}}", student),
            "Certificate for Trisha Agrawal",
        )

    def test_empty_name_uses_neutral_salutation(self) -> None:
        student = Student(
            row_number=2,
            values={
                "student name": "",
                "email": "student@example.com",
                "course": "Robotics",
                "status": "Approved",
            },
        )

        self.assertEqual(
            _render_email_template(
                "Hi {{Student Name}},",
                student,
                first_name_salutation=True,
            ),
            "Hi there,",
        )


class InlineLogoTests(unittest.TestCase):
    def test_logo_cid_matches_an_inline_image_part_with_filename(self) -> None:
        student = Student(
            row_number=2,
            values={
                "student name": "Trisha Agrawal",
                "email": "trisha@example.com",
                "course": "Robotics",
                "status": "Approved",
            },
        )
        logo_bytes = b"png logo data"
        message = _build_email_message(
            "sender@example.com",
            student,
            "Certificate",
            "Hi {{Student Name}}",
            b"%PDF-1.7",
            logo=(logo_bytes, "png"),
        )

        html_part = next(
            part for part in message.walk() if part.get_content_type() == "text/html"
        )
        image_parts = [
            part for part in message.walk() if part.get_content_maintype() == "image"
        ]

        self.assertEqual(len(image_parts), 1)
        image_part = image_parts[0]
        content_id = image_part["Content-ID"].strip("<>")
        self.assertTrue(content_id.endswith("@example.com"))
        self.assertIn(f'src="cid:{content_id}"', html_part.get_content())
        self.assertEqual(image_part.get_content_disposition(), "inline")
        self.assertEqual(image_part.get_filename(), "airc-logo.png")
        self.assertEqual(image_part.get_content(), logo_bytes)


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


class DeleteStagedDraftTests(unittest.TestCase):
    def test_deletes_only_sheet_tracked_drafts_and_clears_their_references(self) -> None:
        indexes = {
            header.casefold(): index
            for index, header in enumerate(STUDENTS_HEADERS)
        }

        def row(name: str, email: str, draft_id: str) -> list[str]:
            values = [""] * len(STUDENTS_HEADERS)
            values[indexes["student name"]] = name
            values[indexes["email"]] = email
            values[indexes["notes"]] = json.dumps(
                {"kind": "local", "reference": "cert.pdf", "gmail_draft_id": draft_id}
            )
            return values

        student_rows = [
            list(STUDENTS_HEADERS),
            row("Current Student", "current@example.com", "draft-1"),
        ]
        sent_rows = [
            list(STUDENTS_HEADERS),
            row("Past Student", "past@example.com", "draft-2"),
        ]
        students_worksheet = Mock()
        sent_log_worksheet = Mock()
        sent_log_worksheet.get_all_values.return_value = sent_rows
        services = Services(spreadsheet=Mock(), drive=Mock())
        services.spreadsheet.worksheet.return_value = sent_log_worksheet
        gmail_service = Mock()

        with (
            patch(
                "cert_dispatch.emailing.load_students",
                return_value=(students_worksheet, student_rows, [], indexes),
            ),
            patch("cert_dispatch.emailing.authenticate_gmail", return_value=gmail_service),
            patch("builtins.input", return_value="DELETE DRAFTS"),
        ):
            delete_staged_drafts(services)

        drafts = gmail_service.users.return_value.drafts.return_value
        self.assertEqual(
            drafts.delete.call_args_list,
            [
                unittest.mock.call(userId="me", id="draft-1"),
                unittest.mock.call(userId="me", id="draft-2"),
            ],
        )
        self.assertNotIn(
            "gmail_draft_id",
            json.loads(
                students_worksheet.update_cell.call_args.args[2]
            ),
        )
        self.assertNotIn(
            "gmail_draft_id",
            json.loads(sent_log_worksheet.update_cell.call_args.args[2]),
        )

    def test_clears_reference_when_gmail_draft_is_already_missing(self) -> None:
        indexes = {
            header.casefold(): index
            for index, header in enumerate(STUDENTS_HEADERS)
        }
        row = [""] * len(STUDENTS_HEADERS)
        row[indexes["notes"]] = '{"kind":"local","gmail_draft_id":"missing-id"}'
        students_worksheet = Mock()
        sent_log_worksheet = Mock()
        sent_log_worksheet.get_all_values.return_value = [list(STUDENTS_HEADERS)]
        services = Services(spreadsheet=Mock(), drive=Mock())
        services.spreadsheet.worksheet.return_value = sent_log_worksheet
        gmail_service = Mock()
        delete_request = (
            gmail_service.users.return_value.drafts.return_value.delete.return_value
        )
        delete_request.execute.side_effect = HttpError(
            SimpleNamespace(status=404, reason="Not Found"),
            b'{"error":{"code":404,"message":"Not found"}}',
        )

        with (
            patch(
                "cert_dispatch.emailing.load_students",
                return_value=(students_worksheet, [list(STUDENTS_HEADERS), row], [], indexes),
            ),
            patch("cert_dispatch.emailing.authenticate_gmail", return_value=gmail_service),
            patch("builtins.input", return_value="DELETE DRAFTS"),
        ):
            delete_staged_drafts(services)

        saved_notes = json.loads(students_worksheet.update_cell.call_args.args[2])
        self.assertNotIn("gmail_draft_id", saved_notes)

    def test_cancellation_keeps_drafts_and_does_not_authenticate_gmail(self) -> None:
        indexes = {
            header.casefold(): index
            for index, header in enumerate(STUDENTS_HEADERS)
        }
        row = [""] * len(STUDENTS_HEADERS)
        row[indexes["notes"]] = '{"gmail_draft_id":"draft-1"}'
        students_worksheet = Mock()
        sent_log_worksheet = Mock()
        sent_log_worksheet.get_all_values.return_value = [list(STUDENTS_HEADERS)]
        services = Services(spreadsheet=Mock(), drive=Mock())
        services.spreadsheet.worksheet.return_value = sent_log_worksheet

        with (
            patch(
                "cert_dispatch.emailing.load_students",
                return_value=(students_worksheet, [list(STUDENTS_HEADERS), row], [], indexes),
            ),
            patch("cert_dispatch.emailing.authenticate_gmail") as authenticate_gmail,
            patch("builtins.input", return_value="NO"),
        ):
            delete_staged_drafts(services)

        authenticate_gmail.assert_not_called()
        students_worksheet.update_cell.assert_not_called()


class SentLogTests(unittest.TestCase):
    def test_successful_send_is_logged_before_removing_students_row(self) -> None:
        indexes = {
            header.casefold(): index
            for index, header in enumerate(STUDENTS_HEADERS)
        }
        def approved_row(name: str, email: str, record_id: str) -> list[str]:
            row = [""] * len(STUDENTS_HEADERS)
            row[indexes["student name"]] = name
            row[indexes["email"]] = email
            row[indexes["status"]] = "Approved"
            row[indexes["notes"]] = (
                '{"kind":"local","reference":"certificate.pdf","filename":"certificate.pdf"}'
            )
            row[indexes["record id"]] = record_id
            return row

        rows = [
            list(STUDENTS_HEADERS),
            approved_row("First Student", "first@example.com", "record-1"),
            approved_row("Second Student", "second@example.com", "record-2"),
        ]
        worksheet = Mock()
        worksheet.get_all_values.side_effect = lambda: [list(row) for row in rows]
        events: list[str] = []
        worksheet.delete_rows.side_effect = lambda row_number: (
            events.append(f"remove:{row_number}"),
            rows.pop(row_number - 1),
        )
        services = Services(spreadsheet=Mock(), drive=Mock())
        settings = {
            "HUMAN_IN_THE_LOOP": "TRUE",
            "EMAIL_CC": "",
            "EMAIL_SUBJECT": "Certificate for {{Student Name}}",
            "EMAIL_BODY": "Congratulations, {{Student Name}}!",
            "EMAIL_SIGNATURE_NAME": "",
            "EMAIL_SIGNATURE_TITLE": "",
        }

        def write_student_row(
            _worksheet: Mock,
            row_number: int,
            original_rows: list[list[str]],
            _indexes: dict[str, int],
            updates: dict[str, str],
        ) -> None:
            updated = list(original_rows[row_number - 1])
            for header, value in updates.items():
                updated[indexes[header.casefold()]] = value
            original_rows[row_number - 1] = updated
            rows[row_number - 1] = list(updated)
            events.append(f"status:{updated[indexes['student name']]}")

        def append_sent_log(*_args: object) -> None:
            logged_row = _args[2]
            events.append(f"log:{logged_row[indexes['student name']]}")

        with (
            patch("cert_dispatch.emailing.load_settings", return_value=settings),
            patch(
                "cert_dispatch.emailing.load_students",
                return_value=(worksheet, rows, [], indexes),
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
                "cert_dispatch.emailing._send_email",
                side_effect=lambda *_args: events.append("email"),
            ) as send_email,
            patch(
                "cert_dispatch.emailing.write_student_row",
                side_effect=write_student_row,
            ),
            patch(
                "cert_dispatch.emailing.append_sent_log_row",
                side_effect=append_sent_log,
            ) as append_log,
            patch("builtins.input", return_value="SEND"),
        ):
            send_staged(services)

        self.assertEqual(send_email.call_count, 2)
        self.assertEqual(append_log.call_count, 2)
        logged_rows = [call.args[2] for call in append_log.call_args_list]
        self.assertEqual(
            [row[indexes["student name"]] for row in logged_rows],
            ["Second Student", "First Student"],
        )
        for logged_row in logged_rows:
            self.assertEqual(logged_row[indexes["status"]], "Sent")
            self.assertTrue(
                json.loads(logged_row[indexes["notes"]])["sent_log_recorded"]
            )
        self.assertEqual(
            events,
            [
                "email",
                "status:Second Student",
                "log:Second Student",
                "remove:3",
                "email",
                "status:First Student",
                "log:First Student",
                "remove:2",
            ],
        )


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
