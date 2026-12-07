import tempfile
import time
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from cert_dispatch.canva import CanvaClient


class CanvaExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = CanvaClient(
            "client-id",
            "client-secret",
            Path("canva-token.json"),
        )
        self.client._token = {
            "access_token": "access-token",
            "expires_at": time.time() + 3600,
        }

    def test_autofills_design_downloads_pdf_and_uses_expected_fields(self) -> None:
        api_responses = [
            {
                "dataset": {
                    "STUDENT_NAME": {"type": "text"},
                }
            },
            {"job": {"id": "autofill-job"}},
            {
                "job": {
                    "id": "autofill-job",
                    "status": "success",
                    "result": {"design": {"id": "generated-design"}},
                }
            },
            {"job": {"id": "export-job"}},
            {
                "job": {
                    "id": "export-job",
                    "status": "success",
                    "urls": ["https://download.example/certificate.pdf"],
                }
            },
        ]
        with (
            tempfile.TemporaryDirectory() as temporary_directory,
            patch.object(self.client, "_api_request", side_effect=api_responses) as api_request,
            patch(
                "cert_dispatch.canva.urlopen",
                return_value=BytesIO(b"%PDF-1.7 test"),
            ) as download,
        ):
            output = Path(temporary_directory) / "certificate.pdf"
            self.client.validate_design_template("template-design")
            self.client.export_design_to_pdf(
                "template-design",
                "Student Example",
                output,
            )

            self.assertEqual(
                api_request.call_args_list[1].args[1:],
                (
                    "POST",
                    "autofills",
                    {
                        "type": "create_from_design",
                        "design_id": "template-design",
                        "data": {
                            "STUDENT_NAME": {"type": "text", "text": "Student Example"},
                        },
                    },
                ),
            )
            self.assertEqual(
                api_request.call_args_list[3].args[1:],
                (
                    "POST",
                    "exports",
                    {
                        "design_id": "generated-design",
                        "format": {"type": "pdf", "pages": [1]},
                    },
                ),
            )
            self.assertTrue(output.is_file())
            self.assertTrue(output.read_bytes().startswith(b"%PDF-"))
            download.assert_called_once()

    def test_rejects_design_without_student_name_field(self) -> None:
        with patch.object(
            self.client,
            "_api_request",
            return_value={"dataset": {}},
        ):
            with self.assertRaisesRegex(ValueError, "STUDENT_NAME"):
                self.client.validate_design_template("template-design")


if __name__ == "__main__":
    unittest.main()
