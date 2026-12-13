import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from cert_dispatch.cli import publish_registry
from cert_dispatch.config import parse_args
from cert_dispatch.models import Services, STUDENTS_HEADERS


class CommandLineTests(unittest.TestCase):
    def test_accepts_simple_draft_command(self) -> None:
        with patch("sys.argv", ["cert-dispatch", "draft"]):
            self.assertEqual(parse_args().action, "draft")

    def test_accepts_delete_drafts_command_and_legacy_flag(self) -> None:
        with patch("sys.argv", ["cert-dispatch", "delete-drafts"]):
            self.assertEqual(parse_args().action, "delete-drafts")
        with patch("sys.argv", ["cert-dispatch", "--delete-drafts"]):
            self.assertEqual(parse_args().action, "delete-drafts")

    def test_keeps_legacy_draft_flag(self) -> None:
        with patch("sys.argv", ["cert-dispatch", "--draft"]):
            self.assertEqual(parse_args().action, "draft")

    def test_accepts_publish_registry_command_and_legacy_flag(self) -> None:
        with patch("sys.argv", ["cert-dispatch", "publish-registry"]):
            self.assertEqual(parse_args().action, "publish-registry")
        with patch("sys.argv", ["cert-dispatch", "--publish-registry"]):
            self.assertEqual(parse_args().action, "publish-registry")

    def test_rejects_command_combined_with_legacy_flag(self) -> None:
        with patch("sys.argv", ["cert-dispatch", "draft", "--stage"]):
            with self.assertRaises(SystemExit):
                parse_args()


class PublishRegistryTests(unittest.TestCase):
    def test_maps_sheet_rows_and_writes_to_configured_site_directory(self) -> None:
        indexes = {
            header.casefold(): index
            for index, header in enumerate(STUDENTS_HEADERS)
        }
        sent_row = [""] * len(STUDENTS_HEADERS)
        sent_row[indexes["student name"]] = "Sent Student"
        sent_row[indexes["course"]] = "Robotics"
        sent_row[indexes["status"]] = "Sent"
        sent_row[indexes["timestamp"]] = "2026-12-10T10:00:00+00:00"
        sent_row[indexes["credential id"]] = "ARC-2026-7K3QX9"
        worksheet_rows = [list(STUDENTS_HEADERS), sent_row]
        revoked_row = [""] * len(STUDENTS_HEADERS)
        revoked_row[indexes["status"]] = "Revoked"
        revoked_row[indexes["credential id"]] = "ARC-2026-REVOKED"
        sent_log_rows = [list(STUDENTS_HEADERS), revoked_row]
        services = Services(spreadsheet=Mock(), drive=Mock())

        with tempfile.TemporaryDirectory() as temporary_directory:
            output = io.StringIO()
            with (
                patch(
                    "cert_dispatch.cli.load_students",
                    return_value=(Mock(), worksheet_rows, [], indexes),
                ),
                patch(
                    "cert_dispatch.cli.load_sent_log_rows",
                    return_value=sent_log_rows,
                ),
                patch("cert_dispatch.cli.env_value", return_value=temporary_directory),
                patch("cert_dispatch.cli.build_registry", return_value=2) as build,
                redirect_stdout(output),
            ):
                publish_registry(services)

            build.assert_called_once_with(
                [
                    {
                        "Status": "Sent",
                        "Credential ID": "ARC-2026-7K3QX9",
                    },
                    {
                        "Status": "Revoked",
                        "Credential ID": "ARC-2026-REVOKED",
                    },
                ],
                Path(temporary_directory) / "registry.json",
            )
            self.assertIn("Wrote 2 issued credentials", output.getvalue())

    def test_defaults_registry_output_to_repository_root(self) -> None:
        rows = [list(STUDENTS_HEADERS)]
        services = Services(spreadsheet=Mock(), drive=Mock())
        with (
            patch(
                "cert_dispatch.cli.load_students",
                return_value=(Mock(), rows, [], {}),
            ),
            patch(
                "cert_dispatch.cli.load_sent_log_rows",
                return_value=rows,
            ),
            patch("cert_dispatch.cli.env_value", return_value=""),
            patch("cert_dispatch.cli.build_registry", return_value=0) as build,
            redirect_stdout(io.StringIO()),
        ):
            publish_registry(services)

        build.assert_called_once_with([], Path(".") / "registry.json")


if __name__ == "__main__":
    unittest.main()
