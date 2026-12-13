import base64
import copy
import json
import tempfile
import time
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from cert_dispatch.canva import CANVA_SCOPES, CanvaClient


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

    def test_asset_upload_and_poll_scopes_are_requested(self) -> None:
        self.assertIn("asset:read", CANVA_SCOPES)
        self.assertIn("asset:write", CANVA_SCOPES)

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

    def test_validate_returns_supported_native_fields(self) -> None:
        with patch.object(
            self.client,
            "_api_request",
            return_value={
                "dataset": {
                    "STUDENT_NAME": {"type": "text"},
                    "CREDENTIAL_ID": {"type": "text"},
                    "QR_CODE": {"type": "image"},
                }
            },
        ):
            fields = self.client.validate_design_template("template-design")

        self.assertEqual(fields, {"STUDENT_NAME", "CREDENTIAL_ID", "QR_CODE"})

    def test_autofill_submits_the_uploaded_asset_to_the_qr_code_field(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary_directory,
            patch.object(
                self.client,
                "_api_request",
                side_effect=[
                    {"job": {"id": "autofill-job"}},
                    {"job": {"id": "export-job"}},
                ],
            ) as api_request,
            patch.object(
                self.client,
                "_poll_job",
                side_effect=[
                    {"result": {"design": {"id": "generated-design"}}},
                    {"urls": ["https://download.example/certificate.pdf"]},
                ],
            ),
            patch(
                "cert_dispatch.canva.urlopen",
                return_value=BytesIO(b"%PDF-1.7 test"),
            ),
        ):
            output = Path(temporary_directory) / "certificate.pdf"
            native_qr_used = self.client.export_design_to_pdf(
                "template-design",
                "Student Example",
                output,
                credential_id="ARC-2026-7K3QX9",
                qr_asset_id="uploaded-qr-asset",
            )

        self.assertTrue(native_qr_used)
        self.assertEqual(
            api_request.call_args_list[0].args[1:],
            (
                "POST",
                "autofills",
                {
                    "type": "create_from_design",
                    "design_id": "template-design",
                    "data": {
                        "STUDENT_NAME": {
                            "type": "text",
                            "text": "Student Example",
                        },
                        "CREDENTIAL_ID": {
                            "type": "text",
                            "text": "ARC-2026-7K3QX9",
                        },
                        "QR_CODE": {
                            "type": "image",
                            "asset_id": "uploaded-qr-asset",
                        },
                    },
                },
            ),
        )

    def test_does_not_fall_back_when_canva_rejects_qr_code_field(self) -> None:
        rejected_field = RuntimeError(
            "Canva request POST /autofills failed with HTTP 400: Unknown field QR_CODE"
        )
        with patch.object(self.client, "_api_request", side_effect=rejected_field):
            with self.assertRaisesRegex(RuntimeError, "Connect the QR image frame"):
                self.client.export_design_to_pdf(
                    "template-design",
                    "Student Example",
                    Path("certificate.pdf"),
                    qr_asset_id="uploaded-qr-asset",
                )

    def test_upload_image_asset_sends_bytes_and_polls_until_success(self) -> None:
        with (
            patch(
                "cert_dispatch.canva.urlopen",
                return_value=BytesIO(b'{"job":{"id":"upload-job"}}'),
            ) as upload,
            patch.object(
                self.client,
                "_api_request",
                side_effect=[
                    {"job": {"id": "upload-job", "status": "in_progress"}},
                    {
                        "job": {
                            "id": "upload-job",
                            "status": "success",
                            "asset": {"id": "asset-id"},
                        }
                    },
                ],
            ) as api_request,
            patch("cert_dispatch.canva.time.sleep"),
        ):
            asset_id = self.client.upload_image_asset(b"\x89PNG\r\n", "credential.png")

        request = upload.call_args.args[0]
        self.assertEqual(asset_id, "asset-id")
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.data, b"\x89PNG\r\n")
        self.assertEqual(request.get_header("Content-type"), "application/octet-stream")
        self.assertEqual(
            json.loads(request.get_header("Asset-upload-metadata")),
            {"name_base64": base64.b64encode(b"credential.png").decode("ascii")},
        )
        self.assertEqual(api_request.call_args_list[0].args[1:3], ("GET", "asset-uploads/upload-job"))
        self.assertEqual(api_request.call_count, 2)

    def test_retries_without_credential_id_when_canva_rejects_the_field(self) -> None:
        rejected_field = RuntimeError(
            "Canva request POST /autofills failed with HTTP 400: Unknown field CREDENTIAL_ID"
        )
        attempted_bodies = []

        def request(*args):
            attempted_bodies.append(copy.deepcopy(args[3]))
            if len(attempted_bodies) == 1:
                raise rejected_field
            if args[2] == "autofills":
                return {"job": {"id": "autofill-job"}}
            return {"job": {"id": "export-job"}}

        with (
            tempfile.TemporaryDirectory() as temporary_directory,
            patch.object(
                self.client,
                "_api_request",
                side_effect=request,
            ) as api_request,
            patch.object(
                self.client,
                "_poll_job",
                side_effect=[
                    {"result": {"design": {"id": "generated-design"}}},
                    {"urls": ["https://download.example/certificate.pdf"]},
                ],
            ),
            patch(
                "cert_dispatch.canva.urlopen",
                return_value=BytesIO(b"%PDF-1.7 test"),
            ),
        ):
            output = Path(temporary_directory) / "certificate.pdf"
            self.client.export_design_to_pdf(
                "template-design",
                "Student Example",
                output,
                credential_id="ARC-2026-7K3QX9",
            )
            self.assertTrue(output.is_file())

        attempted_data = attempted_bodies[0]["data"]
        retried_data = attempted_bodies[1]["data"]
        self.assertIn("CREDENTIAL_ID", attempted_data)
        self.assertNotIn("CREDENTIAL_ID", retried_data)


if __name__ == "__main__":
    unittest.main()
