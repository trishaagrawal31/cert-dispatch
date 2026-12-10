import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from cert_dispatch.google_services import (
    _initialize_header,
    append_sent_log_row,
    collect_existing_certificates,
    initialize_sheet,
    load_settings,
    load_students,
    update_sent_log_status,
)
from cert_dispatch.models import SENT_LOG_SHEET, Services, Student, STUDENTS_HEADERS


class GoogleServiceTests(unittest.TestCase):
    def test_init_creates_sent_log_tab_with_student_headers(self) -> None:
        spreadsheet = Mock()
        spreadsheet.id = "sheet-id"
        students_sheet = Mock()
        students_sheet.get_all_values.return_value = [list(STUDENTS_HEADERS)]
        sent_log_sheet = Mock()
        sent_log_sheet.get_all_values.return_value = []
        settings_sheet = Mock()
        settings_sheet.get_all_values.return_value = [["Setting", "Value"]]
        unmatched_sheet = Mock()
        unmatched_sheet.get_all_values.return_value = []
        worksheets = {
            "Students": students_sheet,
            SENT_LOG_SHEET: sent_log_sheet,
            "Settings": settings_sheet,
            "Unmatched_Files": unmatched_sheet,
        }
        client = Mock()
        client.open_by_key.return_value = spreadsheet

        with (
            patch("cert_dispatch.google_services.env_value", return_value="sheet-id"),
            patch(
                "cert_dispatch.google_services._get_or_add_worksheet",
                side_effect=lambda _spreadsheet, title, **_kwargs: worksheets[title],
            ),
        ):
            initialize_sheet(client)

        sent_log_sheet.update.assert_called_once_with(
            [list(STUDENTS_HEADERS)],
            "A1",
            value_input_option="RAW",
        )

    def test_credential_headers_are_added_after_notes_without_reordering_columns(self) -> None:
        worksheet = Mock()
        existing_headers = [
            "Student Name",
            "Email",
            "Course",
            "Status",
            "Matched File",
            "Match Score",
            "Timestamp",
            "Notes",
            "Custom Column",
        ]
        updated_headers = existing_headers[:8] + [
            "Credential ID",
            "Verify URL",
            "Record ID",
            "Custom Column",
        ]
        worksheet.get_all_values.side_effect = [
            [existing_headers],
            [updated_headers],
        ]
        worksheet.col_count = 26

        _initialize_header(worksheet, STUDENTS_HEADERS)
        _initialize_header(worksheet, STUDENTS_HEADERS)

        worksheet.insert_cols.assert_called_once_with(
            [[""], [""], [""]],
            col=9,
            inherit_from_before=False,
        )
        worksheet.update.assert_called_once_with(
            [updated_headers],
            "A1",
            value_input_option="RAW",
        )

    def test_record_id_is_added_after_credentials_before_custom_columns(self) -> None:
        existing_headers = [
            "Student Name",
            "Email",
            "Course",
            "Status",
            "Matched File",
            "Match Score",
            "Timestamp",
            "Notes",
            "Credential ID",
            "Verify URL",
            "Custom Column",
        ]
        worksheet = Mock()
        worksheet.get_all_values.return_value = [existing_headers]
        worksheet.col_count = 26
        expected_headers = existing_headers[:-1] + ["Record ID", "Custom Column"]

        _initialize_header(worksheet, STUDENTS_HEADERS)

        worksheet.insert_cols.assert_called_once_with(
            [[""]],
            col=11,
            inherit_from_before=False,
        )
        worksheet.update.assert_called_once_with(
            [expected_headers],
            "A1",
            value_input_option="RAW",
        )

    def test_student_model_and_local_certificate_collection(self) -> None:
        student = Student(2, {"student name": "Example Student", "email": "student@example.com"})
        self.assertEqual(student.name, "Example Student")

        services = Services(spreadsheet=object(), drive=object())
        with tempfile.TemporaryDirectory() as temporary_directory:
            certificate_path = Path(temporary_directory) / "existing.pdf"
            certificate_path.write_bytes(b"test")
            with patch.dict(
                os.environ,
                {"LOCAL_EXISTING_CERTS_FOLDER": temporary_directory},
            ):
                with collect_existing_certificates(
                    {"SOURCE_LOCATION": "LOCAL"},
                    services.drive,
                ) as certificates:
                    self.assertEqual(len(certificates), 1)
                    self.assertEqual(certificates[0].display_name, "existing.pdf")

    def test_qr_color_setting_defaults_to_white_and_accepts_black(self) -> None:
        spreadsheet = Mock()
        worksheet = Mock()
        worksheet.get_all_values.return_value = [
            ["Setting", "Value"],
            ["QR_COLOR", "black"],
        ]
        spreadsheet.worksheet.return_value = worksheet

        settings = load_settings(spreadsheet)

        self.assertEqual(settings["QR_COLOR"], "BLACK")

        worksheet.get_all_values.return_value = [["Setting", "Value"]]
        settings = load_settings(spreadsheet)
        self.assertEqual(settings["QR_COLOR"], "WHITE")

    def test_qr_color_setting_rejects_unsupported_values(self) -> None:
        spreadsheet = Mock()
        spreadsheet.worksheet.return_value.get_all_values.return_value = [
            ["Setting", "Value"],
            ["QR_COLOR", "auto"],
        ]

        with self.assertRaisesRegex(ValueError, "Settings.QR_COLOR must be WHITE or BLACK"):
            load_settings(spreadsheet)

    def test_revoked_rows_are_not_returned_for_staging(self) -> None:
        indexes = {
            header.casefold(): index
            for index, header in enumerate(STUDENTS_HEADERS)
        }

        def row(name: str, status: str, record_id: str) -> list[str]:
            values = [""] * len(STUDENTS_HEADERS)
            values[indexes["student name"]] = name
            values[indexes["email"]] = f"{name.lower().replace(' ', '.')}@example.com"
            values[indexes["status"]] = status
            values[indexes["record id"]] = record_id
            return values

        students_sheet = Mock()
        students_sheet.get_all_values.return_value = [
            list(STUDENTS_HEADERS),
            row("Pending Student", "Pending", "pending-record"),
            row("Revoked Student", "Revoked", "revoked-record"),
            row("Blank Status Student", "", "blank-record"),
            row("Earlier Sent Student", "Sent", "earlier-sent-record"),
        ]
        sent_log_sheet = Mock()
        sent_log_sheet.get_all_values.return_value = [list(STUDENTS_HEADERS)]
        spreadsheet = Mock()
        spreadsheet.worksheet.side_effect = lambda title: (
            students_sheet if title == "Students" else sent_log_sheet
        )

        with patch(
            "cert_dispatch.google_services.sync_student_rows",
            side_effect=lambda _ws, rows, _i, _sent_log_ids: rows,
        ), patch("cert_dispatch.google_services.append_sent_log_row"), patch(
            "cert_dispatch.google_services.update_sent_log_status"
        ):
            _, remaining_rows, students, _ = load_students(spreadsheet)

        self.assertEqual(
            [student.name for student in students],
            ["Pending Student", "Blank Status Student"],
        )
        students_sheet.delete_rows.assert_called_once_with(3)
        self.assertEqual(len(remaining_rows), 4)
        self.assertEqual(
            remaining_rows[-1][indexes["status"]],
            "Sent",
        )

    def test_sent_log_is_idempotent_and_supports_revocation(self) -> None:
        log_rows = [list(STUDENTS_HEADERS)]
        worksheet = Mock()

        def append_row(row: list[str], **_kwargs: str) -> None:
            log_rows.append(row)

        def update_cell(row: int, column: int, value: str) -> None:
            log_rows[row - 1][column - 1] = value

        worksheet.get_all_values.side_effect = lambda: [list(row) for row in log_rows]
        worksheet.append_row.side_effect = append_row
        worksheet.update_cell.side_effect = update_cell
        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet
        source_row = [""] * len(STUDENTS_HEADERS)
        indexes = {
            header.casefold(): index
            for index, header in enumerate(STUDENTS_HEADERS)
        }
        source_row[indexes["student name"]] = "Sent Student"
        source_row[indexes["status"]] = "Sent"
        source_row[indexes["record id"]] = "sent-record"

        append_sent_log_row(spreadsheet, STUDENTS_HEADERS, source_row)
        append_sent_log_row(spreadsheet, STUDENTS_HEADERS, source_row)
        update_sent_log_status(spreadsheet, "sent-record", "Revoked")

        self.assertEqual(len(log_rows), 2)
        self.assertEqual(log_rows[1][indexes["status"]], "Revoked")
        worksheet.append_row.assert_called_once()
        worksheet.update_cell.assert_called_once_with(
            2,
            indexes["status"] + 1,
            "Revoked",
        )


if __name__ == "__main__":
    unittest.main()
