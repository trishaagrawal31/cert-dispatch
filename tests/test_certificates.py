import io
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from cert_dispatch.certificates import stage_generated, stage_matching
from cert_dispatch.models import CertificateFile, Services, Student, STUDENTS_HEADERS


def _indexes() -> dict[str, int]:
    return {header.casefold(): index for index, header in enumerate(STUDENTS_HEADERS)}


def _student_values(
    *,
    status: str = "Pending",
    credential_id: str = "",
) -> list[str]:
    values = [""] * len(STUDENTS_HEADERS)
    values[0] = "Example Student"
    values[1] = "student@example.com"
    values[2] = "Robotics"
    values[3] = status
    values[_indexes()["credential id"]] = credential_id
    return values


def _student(row_values: list[str]) -> Student:
    return Student(
        2,
        {
            header.casefold(): row_values[index]
            for index, header in enumerate(STUDENTS_HEADERS)
        },
    )


class CredentialStagingTests(unittest.TestCase):
    def setUp(self) -> None:
        archive_patcher = patch("cert_dispatch.google_services.archive_student_row")
        archive_patcher.start()
        self.addCleanup(archive_patcher.stop)

    def test_generated_pdf_is_stamped_before_archive_and_reuses_existing_id(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            template = root / "template.docx"
            template.write_bytes(b"template")
            staging = root / "staging"
            row_values = _student_values(credential_id="ARC-2025-7K3QX9")
            rows = [list(STUDENTS_HEADERS), row_values]
            worksheet = Mock()
            events: list[str] = []

            def convert(_source: Path, target: Path) -> None:
                target.write_bytes(b"%PDF-1.7 test")
                events.append("convert")

            def stamp(*_args: object, **_kwargs: object) -> None:
                events.append("stamp")

            def archive(_drive: object, pdf_path: Path) -> str:
                self.assertTrue(pdf_path.is_file())
                events.append("archive")
                return "archived-file-id"

            settings = {
                "SOURCE_LOCATION": "LOCAL",
                "HUMAN_IN_THE_LOOP": "TRUE",
                "CREDENTIALS_ENABLED": "TRUE",
                "CREDENTIAL_PREFIX": "ARC",
                "VERIFY_BASE_URL": "https://verify.example/airc",
                "QR_X_MM": "221.5",
                "QR_Y_MM": "20.5",
                "QR_SIZE_MM": "17",
            }
            services = Services(spreadsheet=Mock(), drive=Mock())
            with (
                patch("cert_dispatch.certificates.env_value", return_value=str(template)),
                patch("cert_dispatch.certificates.STAGING_FOLDER", staging),
                patch("cert_dispatch.certificates._replace_docx_placeholders") as replace,
                patch("cert_dispatch.certificates._convert_office_to_pdf", side_effect=convert),
                patch("cert_dispatch.certificates.stamp_pdf", side_effect=stamp),
                patch("cert_dispatch.certificates.archive_pdf", side_effect=archive),
                patch("cert_dispatch.certificates.new_credential_id") as generate_id,
            ):
                stage_generated(
                    services,
                    settings,
                    worksheet,
                    rows,
                    [_student(row_values)],
                    _indexes(),
                )

            self.assertEqual(events, ["convert", "stamp", "archive"])
            generate_id.assert_not_called()
            replace.assert_called_once_with(
                staging / "2_Example Student.docx",
                _student(row_values),
                "ARC-2025-7K3QX9",
            )
            updated_row = worksheet.update.call_args.args[0][0]
            self.assertEqual(updated_row[_indexes()["credential id"]], "ARC-2025-7K3QX9")
            self.assertEqual(
                updated_row[_indexes()["verify url"]],
                "https://verify.example/airc/#ARC-2025-7K3QX9",
            )
            self.assertEqual(updated_row[_indexes()["status"]], "Pending Approval")
            self.assertEqual(
                json.loads(updated_row[_indexes()["notes"]])["reference"],
                "archived-file-id",
            )

    def test_restage_reuses_id_saved_by_previous_staging_run(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            template = root / "template.docx"
            template.write_bytes(b"template")
            staging = root / "staging"
            row_values = _student_values()
            rows = [list(STUDENTS_HEADERS), row_values]
            worksheet = Mock()
            settings = {
                "SOURCE_LOCATION": "LOCAL",
                "HUMAN_IN_THE_LOOP": "TRUE",
                "CREDENTIALS_ENABLED": "TRUE",
                "CREDENTIAL_PREFIX": "ARC",
                "VERIFY_BASE_URL": "https://verify.example/airc",
                "QR_X_MM": "221.5",
                "QR_Y_MM": "20.5",
                "QR_SIZE_MM": "17",
            }
            services = Services(spreadsheet=Mock(), drive=Mock())

            def convert(_source: Path, target: Path) -> None:
                target.write_bytes(b"%PDF-1.7 test")

            with (
                patch("cert_dispatch.certificates.env_value", return_value=str(template)),
                patch("cert_dispatch.certificates.STAGING_FOLDER", staging),
                patch("cert_dispatch.certificates._replace_docx_placeholders"),
                patch("cert_dispatch.certificates._convert_office_to_pdf", side_effect=convert),
                patch("cert_dispatch.certificates.stamp_pdf"),
                patch("cert_dispatch.certificates.archive_pdf", return_value=""),
                patch(
                    "cert_dispatch.certificates.new_credential_id",
                    return_value="ARC-2026-7K3QX9",
                ) as generate_id,
            ):
                stage_generated(
                    services,
                    settings,
                    worksheet,
                    rows,
                    [_student(row_values)],
                    _indexes(),
                )
                rows[1][_indexes()["status"]] = "Pending"
                stage_generated(
                    services,
                    settings,
                    worksheet,
                    rows,
                    [_student(rows[1])],
                    _indexes(),
                )

            generate_id.assert_called_once()
            self.assertEqual(
                rows[1][_indexes()["credential id"]],
                "ARC-2026-7K3QX9",
            )

    def test_credentials_disabled_keeps_matching_reference_and_skips_staging_copy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            source = Path(temporary_directory) / "existing.pdf"
            source.write_bytes(b"%PDF-1.7 source")
            staging = Path(temporary_directory) / "staging"
            row_values = _student_values()
            rows = [list(STUDENTS_HEADERS), row_values]
            worksheet = Mock()
            student = _student(row_values)
            settings = {
                "SOURCE_LOCATION": "LOCAL",
                "HUMAN_IN_THE_LOOP": "TRUE",
                "CREDENTIALS_ENABLED": "FALSE",
            }
            services = Services(spreadsheet=Mock(), drive=Mock())

            @contextmanager
            def certificates_context():
                yield [CertificateFile(source, source.name)]

            with (
                patch(
                    "cert_dispatch.certificates.collect_existing_certificates",
                    return_value=certificates_context(),
                ),
                patch("cert_dispatch.certificates.extract_text", return_value=student.name),
                patch("cert_dispatch.certificates.STAGING_FOLDER", staging),
                patch("cert_dispatch.certificates.stamp_pdf") as stamp,
            ):
                stage_matching(
                    services,
                    settings,
                    worksheet,
                    rows,
                    [student],
                    _indexes(),
                )

            stamp.assert_not_called()
            self.assertFalse(staging.exists())
            updated_row = worksheet.update.call_args.args[0][0]
            note_data = json.loads(updated_row[_indexes()["notes"]])
            self.assertEqual(note_data["reference"], str(source.resolve()))
            self.assertEqual(updated_row[_indexes()["credential id"]], "")
            self.assertEqual(updated_row[_indexes()["verify url"]], "")

    def test_matched_image_is_converted_to_a_stamped_pdf_for_sending(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            source = Path(temporary_directory) / "certificate.png"
            Image.new("RGB", (120, 80), "white").save(source)
            staging = Path(temporary_directory) / "staging"
            row_values = _student_values()
            rows = [list(STUDENTS_HEADERS), row_values]
            worksheet = Mock()
            student = _student(row_values)
            certificate = CertificateFile(source, source.name)
            settings = {
                "SOURCE_LOCATION": "LOCAL",
                "HUMAN_IN_THE_LOOP": "TRUE",
                "CREDENTIALS_ENABLED": "TRUE",
                "CREDENTIAL_PREFIX": "ARC",
                "VERIFY_BASE_URL": "https://verify.example/airc",
                "QR_X_MM": "221.5",
                "QR_Y_MM": "20.5",
                "QR_SIZE_MM": "17",
            }
            services = Services(spreadsheet=Mock(), drive=Mock())

            @contextmanager
            def certificates_context():
                yield [certificate]

            with (
                patch(
                    "cert_dispatch.certificates.collect_existing_certificates",
                    return_value=certificates_context(),
                ),
                patch("cert_dispatch.certificates.extract_text", return_value=student.name),
                patch("cert_dispatch.certificates.STAGING_FOLDER", staging),
                patch("cert_dispatch.certificates.stamp_pdf") as stamp,
            ):
                stage_matching(
                    services,
                    settings,
                    worksheet,
                    rows,
                    [student],
                    _indexes(),
                )

            staged_pdf = staging / "2_Example Student_Certificate.pdf"
            self.assertTrue(staged_pdf.is_file())
            self.assertTrue(staged_pdf.read_bytes().startswith(b"%PDF"))
            stamp.assert_called_once()
            self.assertEqual(stamp.call_args.kwargs["qr_color"], "WHITE")
            note_data = json.loads(worksheet.update.call_args.args[0][0][_indexes()["notes"]])
            self.assertEqual(note_data["kind"], "local")
            self.assertEqual(Path(note_data["reference"]), staged_pdf.resolve())
            updated_row = worksheet.update.call_args.args[0][0]
            self.assertTrue(updated_row[_indexes()["credential id"]].startswith("ARC-"))
            self.assertTrue(updated_row[_indexes()["verify url"]].endswith(
                updated_row[_indexes()["credential id"]]
            ))

    def test_canva_uses_native_qr_without_pdf_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            staging = root / "staging"
            row_values = _student_values()
            rows = [list(STUDENTS_HEADERS), row_values]
            worksheet = Mock()
            services = Services(spreadsheet=Mock(), drive=Mock())
            events: list[str] = []
            canva_client = Mock()
            canva_client.validate_design_template.return_value = {
                "STUDENT_NAME",
                "CREDENTIAL_ID",
                "QR_CODE",
            }
            canva_client.upload_image_asset.return_value = "qr-asset-id"

            def export(_design: str, _name: str, output: Path, **kwargs: str) -> bool:
                output.write_bytes(b"%PDF-1.7 test")
                self.assertEqual(kwargs["qr_asset_id"], "qr-asset-id")
                self.assertTrue(kwargs["credential_id"].startswith("ARC-"))
                return True

            canva_client.export_design_to_pdf.side_effect = export
            settings = {
                "SOURCE_LOCATION": "DRIVE",
                "HUMAN_IN_THE_LOOP": "TRUE",
                "CREDENTIALS_ENABLED": "TRUE",
                "CREDENTIAL_PREFIX": "ARC",
                "VERIFY_BASE_URL": "https://verify.example/airc",
                "QR_X_MM": "221.5",
                "QR_Y_MM": "20.5",
                "QR_SIZE_MM": "17",
                "QR_COLOR": "BLACK",
            }
            env_values = {
                "CANVA_DESIGN_ID": "design-id",
                "DRIVE_ARCHIVE_FOLDER_ID": "archive-folder-id",
            }

            def archive(_drive: object, _pdf_path: Path) -> str:
                events.append("archive")
                return "archived-file-id"

            def add_pdf_link(*_args: object, **kwargs: object) -> None:
                self.assertFalse(kwargs["draw_qr"])
                self.assertTrue(kwargs["y_from_top"])
                events.append("link")

            with (
                patch(
                    "cert_dispatch.certificates.env_value",
                    side_effect=lambda key: env_values.get(key, ""),
                ),
                patch("cert_dispatch.certificates.STAGING_FOLDER", staging),
                patch(
                    "cert_dispatch.certificates.CanvaClient.from_environment",
                    return_value=canva_client,
                ),
                patch("cert_dispatch.certificates.stamp_pdf", side_effect=add_pdf_link) as stamp,
                patch("cert_dispatch.certificates.archive_pdf", side_effect=archive),
            ):
                stage_generated(
                    services,
                    settings,
                    worksheet,
                    rows,
                    [_student(row_values)],
                    _indexes(),
                )

            canva_client.upload_image_asset.assert_called_once()
            qr_png = canva_client.upload_image_asset.call_args.args[0]
            qr_image = Image.open(io.BytesIO(qr_png)).convert("RGBA")
            qr_colors = {
                pixel[:3]
                for _, pixel in qr_image.getcolors(qr_image.width * qr_image.height)
                if pixel[3] > 0
            }
            self.assertEqual(qr_image.getpixel((0, 0))[3], 0)
            self.assertEqual(qr_colors, {(0, 0, 0)})
            self.assertEqual(events, ["link", "archive"])
            stamp.assert_called_once()

    def test_canva_requires_qr_code_field_when_credentials_are_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            row_values = _student_values()
            rows = [list(STUDENTS_HEADERS), row_values]
            worksheet = Mock()
            services = Services(spreadsheet=Mock(), drive=Mock())
            canva_client = Mock()
            canva_client.validate_design_template.return_value = {
                "STUDENT_NAME",
                "CREDENTIAL_ID",
            }
            settings = {
                "SOURCE_LOCATION": "DRIVE",
                "HUMAN_IN_THE_LOOP": "TRUE",
                "CREDENTIALS_ENABLED": "TRUE",
                "CREDENTIAL_PREFIX": "ARC",
            }
            env_values = {
                "CANVA_DESIGN_ID": "design-id",
                "DRIVE_ARCHIVE_FOLDER_ID": "archive-folder-id",
            }

            with (
                patch(
                    "cert_dispatch.certificates.env_value",
                    side_effect=lambda key: env_values.get(key, ""),
                ),
                patch(
                    "cert_dispatch.certificates.STAGING_FOLDER",
                    Path(directory) / "staging",
                ),
                patch(
                    "cert_dispatch.certificates.CanvaClient.from_environment",
                    return_value=canva_client,
                ),
                self.assertRaisesRegex(ValueError, "QR_CODE"),
            ):
                stage_generated(
                    services,
                    settings,
                    worksheet,
                    rows,
                    [_student(row_values)],
                    _indexes(),
                )

            canva_client.export_design_to_pdf.assert_not_called()


if __name__ == "__main__":
    unittest.main()
