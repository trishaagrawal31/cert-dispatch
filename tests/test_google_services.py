import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from cert_dispatch.google_services import (
    _initialize_header,
    collect_existing_certificates,
    load_settings,
    load_students,
)
from cert_dispatch.models import Services, Student, STUDENTS_HEADERS


class GoogleServiceTests(unittest.TestCase):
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

        def row(name: str, status: str) -> list[str]:
            values = [""] * len(STUDENTS_HEADERS)
            values[indexes["student name"]] = name
            values[indexes["email"]] = f"{name.lower().replace(' ', '.')}@example.com"
            values[indexes["status"]] = status
            return values

        worksheet = Mock()
        worksheet.get_all_values.return_value = [
            list(STUDENTS_HEADERS),
            row("Pending Student", "Pending"),
            row("Revoked Student", "Revoked"),
            row("Blank Status Student", ""),
        ]
        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet

        with patch(
            "cert_dispatch.google_services.sync_student_rows",
            side_effect=lambda _ws, rows, _i: rows,
        ):
            _, _, students, _ = load_students(spreadsheet)

        self.assertEqual(
            [student.name for student in students],
            ["Pending Student", "Blank Status Student"],
        )


if __name__ == "__main__":
    unittest.main()
